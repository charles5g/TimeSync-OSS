"""Translate Build's flat xmeml sequences without running synchronization."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from threading import Event
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from engine.bwf import read_bext
from export.media_timecode import frame_number, local_path, probe


def safe_name(name):
    name = re.sub(r'[：:]', '.', name)
    name = re.sub(r'[<>"/\\|?*\x00-\x1f]', '_', name).strip().rstrip('. ')
    if not name:
        raise ValueError("Export name is empty")
    return name


def rate(node, default=None):
    base = node.findtext("rate/timebase")
    if base is None and default is not None:
        return default
    fps = Fraction(int(base))
    if node.findtext("rate/ntsc", "").upper() == "TRUE":
        fps *= Fraction(1000, 1001)
    if fps <= 0:
        raise ValueError("Invalid frame rate")
    return fps


def seconds(value):
    return f"{value}s"


def read_seconds(value):
    if not value or not value.endswith("s"):
        raise ValueError("Invalid FCPXML time")
    return Fraction(value[:-1])


def tag(parent, name, value):
    ET.SubElement(parent, name).text = str(value)


def lexical_xml(root):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE {root.tag}>\n'.encode()
            + ET.tostring(root, encoding="utf-8"))


def file_definitions(root):
    files = {}
    for node in root.iter("file"):
        url = node.findtext("pathurl")
        if not url:
            continue
        key = node.get("id")
        if key in files and files[key].findtext("pathurl") != url:
            raise ValueError("Conflicting source file references")
        files[key] = node
    return files


def media_tracks(sequence):
    for kind in ("video", "audio"):
        for lane, track in enumerate(sequence.findall(f"media/{kind}/track"), 1):
            yield kind, lane, track


DIFFERENT_SOUND_MARKER = "同时在拍，但声音不同（多半不在一处），已按时间放好"


@dataclass(frozen=True)
class Edit:
    source: str
    kind: str
    lane: int
    start: Fraction
    end: Fraction
    source_in: Fraction
    source_out: Fraction
    channel: int
    enabled: bool
    review: bool
    different_sound: bool
    camera: int
    picture_id: str
    stereo: bool
    name: str


def edit_list(sequence, files):
    fps = rate(sequence)
    camera = {clip.get("id"): lane for kind, lane, track in media_tracks(sequence)
              if kind == "video" for clip in track.findall("clipitem")}
    for kind, lane, track in media_tracks(sequence):
        if any(item.tag not in ("clipitem", "enabled", "locked") for item in track):
            raise ValueError("Unsupported item in Build track")
        for clip in track.findall("clipitem"):
            ref = clip.find("file")
            if ref is None or ref.get("id") not in files:
                raise ValueError("Build clip must reference a media file")
            path = str(local_path(files[ref.get("id")].findtext("pathurl")))
            st, en = (Fraction(int(clip.findtext(key)), fps) for key in ("start", "end"))
            src_rate = rate(clip, fps)
            ip, op = (Fraction(int(clip.findtext(key)), src_rate) for key in ("in", "out"))
            if not (0 <= st < en and 0 <= ip < op and en - st == op - ip):
                raise ValueError("Build contains an unsupported clip range")
            picture_id = clip.get("id") if kind == "video" else next(
                (key for link in clip.findall("link") if (key := link.findtext("linkclipref")) in camera), None)
            cam = camera.get(picture_id, 0)
            enabled = all(node.findtext("enabled", "TRUE").upper() != "FALSE" for node in (clip, track))
            yield Edit(path, kind, lane, st, en, ip, op, int(clip.findtext("sourcetrack/trackindex", "1"))
                       if kind == "audio" else 0, enabled, clip.findtext("labels/label2") == "Mango",
                       clip.findtext("labels/label2") == "Cerulean",
                       cam, picture_id, kind == "audio" and track.get("totalExplodedTrackCount") == "2",
                       clip.findtext("name") or local_path(files[ref.get("id")].findtext("pathurl")).name)


@dataclass(frozen=True)
class Source:
    path: str
    fps: Fraction
    duration: Fraction
    video: tuple
    channels: int
    sample_rate: int
    start: Fraction
    code: str
    frames: int
    drop: bool


def read_source(path, file, check_cancel):
    fps = rate(file)
    v = file.find("media/video/samplecharacteristics")
    video = (int(v.findtext("width")), int(v.findtext("height"))) if v is not None else ()
    channels = int(file.findtext("media/audio/channelcount", "0"))
    sr = int(file.findtext("media/audio/samplecharacteristics/samplerate", "48000"))
    start, code, frames, drop, found = Fraction(0), "00:00:00:00", 0, False, False
    failed = False
    try:
        info = probe(path, check_cancel)
    except (FileNotFoundError, ValueError, OSError):
        info = {}
        failed = True
    streams = sorted(info.get("streams", []), key=lambda s: s.get("codec_tag_string") != "tmcd")
    tags = [s.get("tags", {}) for s in streams] + [info.get("format", {}).get("tags", {})]
    tags = [{key.lower(): value for key, value in row.items()} for row in tags]
    for row in tags:
        if not row.get("timecode"):
            continue
        candidate = row["timecode"].strip()
        try:
            frames, drop = frame_number(candidate, fps)
        except ValueError:
            continue
        code, start, found = candidate, frames / fps, True
        break
    if not found and path.suffix.lower() in (".wav", ".bwf") and channels:
        reference = next((row["time_reference"] for row in tags if "time_reference" in row), None)
        sample_rate = next((int(s["sample_rate"]) for s in streams if s.get("sample_rate")), sr)
        if reference is None:
            bext = read_bext(path)
            if bext is not None:
                reference = bext["time_reference"]
                sample_rate = bext["sample_rate"] or sample_rate
        if reference is not None and str(reference).isascii() and str(reference).isdecimal():
            start = Fraction(int(reference), sample_rate)
            nominal = round(fps)
            frames, found = round(start * fps), True
            second, frame = divmod(frames, nominal)
            minute, second = divmod(second, 60)
            hour, minute = divmod(minute, 60)
            code = f"{hour % 24:02d}:{minute:02d}:{second:02d}:{frame:02d}"
    return Source(str(path), fps, int(file.findtext("duration")) / fps,
                  video, channels, sr, start, code, frames, drop), failed


def read_sources(files, check_cancel, update, warnings):
    definitions = {}
    for file in files.values():
        check_cancel()
        definitions.setdefault(local_path(file.findtext("pathurl")), file)
    paths = iter(definitions)
    stopped = Event()

    def check_worker():
        if stopped.is_set():
            raise RuntimeError("Source probe stopped")
        check_cancel()

    sources = {}
    failures = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = set()

        def submit_next():
            path = next(paths, None)
            if path is not None:
                pending.add(pool.submit(read_source, path, definitions[path], check_worker))

        for _ in range(8):
            submit_next()
        try:
            while pending:
                check_cancel()
                done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in done:
                    source, failed = future.result()
                    sources[source.path] = source
                    failures += failed
                    submit_next()
                if done:
                    update("probe", len(sources), len(definitions))
        finally:
            stopped.set()
            for future in pending:
                future.cancel()
    if failures:
        warnings.append(f"{failures} 个素材读不到时间码信息")
    return {str(path): sources[str(path)] for path in definitions}


def resolve_xml(version, sequence, name, files, sources):
    root = ET.Element("xmeml", version=version)
    timeline = deepcopy(sequence)
    root.append(timeline)
    timeline.find("name").text = name
    # Premiere's exploded-track extensions are not part of interchange XML.
    # Preserve each physical track, source channel and link in their standard fields.
    audio = timeline.find("media/audio")
    channels = audio.find("numOutputChannels")
    if channels is not None:
        audio.remove(channels)
    for _, _, track in media_tracks(timeline):
        for key in ("premiereTrackType", "currentExplodedTrackIndex", "totalExplodedTrackCount"):
            track.attrib.pop(key, None)
        for clip in track.findall("clipitem"):
            clip.attrib.pop("premiereChannelType", None)
            for parameter in clip.findall("filter/effect/parameter"):
                parameter.attrib.pop("authoringApp", None)
    written = set()
    for ref in timeline.iter("file"):
        key = ref.get("id")
        if key in written:
            ref.clear()
            ref.set("id", key)
            continue
        written.add(key)
        definition = deepcopy(files[key])
        source = sources[str(local_path(definition.findtext("pathurl")))]
        ref[:] = definition[:]
        existing = ref.find("timecode")
        if existing is not None:
            ref.remove(existing)
        tc = ET.SubElement(ref, "timecode")
        tc.append(deepcopy(ref.find("rate")))
        tag(tc, "string", source.code)
        tag(tc, "frame", source.frames)
        tag(tc, "displayformat", "DF" if source.drop else "NDF")
    return root


def source_in(edit, source):
    # Picture starts must lie on the source frame grid. Build stores its
    # source in points in clip-rate ticks, which can be a different grid.
    return round(edit.source_in * source.fps) / source.fps if source.video else edit.source_in


def fcp_source_in(edit, source, originals):
    # Preserve the main project's sampling phase instead of rounding again at a section boundary.
    original = originals.get(edit, edit)
    return source_in(original, source) + edit.source_in - original.source_in


def edit_timing(edit):
    return edit.source, edit.start, edit.end, edit.source_in, edit.source_out, edit.enabled


def fcp_groups(edits, originals):
    """Group only coincident edits of the same source and explicit video link."""
    def timing(edit):
        return edit_timing(edit), edit_timing(originals.get(edit, edit))

    sounds = defaultdict(list)
    for edit in edits:
        if edit.kind == "audio":
            sounds[edit.picture_id, timing(edit)].append(edit)
    groups, consumed = [], set()
    for picture in (edit for edit in edits if edit.kind == "video"):
        matches = sounds.get((picture.picture_id, timing(picture)), ())
        # One asset cannot contain two separately placed instances of one channel.
        if len({sound.channel for sound in matches}) != len(matches):
            matches = ()
        groups.append((picture, *matches))
        consumed.update(matches)
    remaining = [edit for edit in edits if edit.kind == "audio" and edit not in consumed]
    stereo = {(timing(edit), edit.lane, edit.picture_id): edit
              for edit in remaining if edit.stereo and edit.channel == 2}
    for sound in remaining:
        if sound in consumed:
            continue
        right = stereo.get((timing(sound), sound.lane + 1, sound.picture_id))
        if sound.stereo and sound.channel == 1 and right is not None and right not in consumed:
            groups.append((sound, right))
            consumed.add(right)
        else:
            groups.append((sound,))
    return sorted(groups, key=lambda group: (group[0].start, group[0].kind, group[0].lane))


def fcp_xml(name, timelines, sources, check_cancel, section_origins=None):
    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    formats, assets = {}, {}

    def fmt(fps, size):
        key = fps, size
        if key not in formats:
            identifier = f"f{len(formats) + 1}"
            attrs = (dict(frameDuration=seconds(1 / fps), width=str(size[0]), height=str(size[1]))
                     if size else dict(name="FFFrameRateUndefined"))
            ET.SubElement(resources, "format", id=identifier, **attrs)
            formats[key] = identifier
        return formats[key]

    for path, source in sources.items():
        check_cancel()
        identifier = f"a{len(assets) + 1}"
        attrs = dict(id=identifier, name=Path(path).name, start=seconds(source.start),
                     duration=seconds(source.duration), format=fmt(source.fps if source.video else None, source.video))
        if source.video:
            attrs.update(hasVideo="1", videoSources="1")
        if source.channels:
            attrs.update(hasAudio="1", audioSources="1", audioChannels=str(source.channels), audioRate=str(source.sample_rate))
        asset = ET.SubElement(resources, "asset", **attrs)
        ET.SubElement(asset, "media-rep", kind="original-media", src=Path(path).as_uri())
        assets[path] = identifier
    event = ET.SubElement(ET.SubElement(root, "library"), "event", name=name)
    adjusted = 0
    for title, sequence, edits in timelines:
        originals = (section_origins or {}).get(title, {})
        check_cancel()
        project = ET.SubElement(event, "project", name=title)
        fps = rate(sequence)
        duration = Fraction(int(sequence.findtext("duration")), fps)
        video = sequence.find("media/video/format/samplecharacteristics")
        size = (int(video.findtext("width")), int(video.findtext("height")))
        timeline = ET.SubElement(project, "sequence", format=fmt(fps, size), duration=seconds(duration),
                                 tcStart="0s", tcFormat="NDF", audioLayout="stereo", audioRate="48k")
        gap = ET.SubElement(ET.SubElement(timeline, "spine"), "gap", name="Gap", offset="0s", start="0s",
                            duration=seconds(duration))
        for group in fcp_groups(edits, originals):
            check_cancel()
            edit = group[0]
            source = sources[edit.source]
            placed_in = fcp_source_in(edit, source, originals)
            adjusted += sum(placed_in != member.source_in for member in group)
            start = source.start + placed_in
            is_video = edit.kind == "video"
            audio = group[1:] if is_video else group
            attrs = dict(name=edit.name, ref=assets[edit.source], offset=seconds(edit.start),
                         start=seconds(start), duration=seconds(edit.end - edit.start),
                         lane=str(edit.lane if is_video else -edit.lane), enabled="1" if edit.enabled else "0",
                         tcFormat="DF" if source.drop else "NDF")
            if is_video:
                attrs["videoRole"] = camera_role(originals.get(edit, edit))
            if audio:
                attrs["audioRole"] = camera_role(originals.get(audio[0], audio[0]))
            if not is_video or not audio:
                attrs["srcEnable"] = edit.kind
            clip = ET.SubElement(gap, "asset-clip", **attrs)
            if any(member.review for member in group):
                ET.SubElement(clip, "marker", start=seconds(start), value="待确认", duration=seconds(1 / fps))
            elif any(member.different_sound for member in group):
                ET.SubElement(clip, "marker", start=seconds(start), value=DIFFERENT_SOUND_MARKER, duration=seconds(1 / fps))
            if audio:
                channels = {member.channel: member for member in audio}
                if not all(1 <= channel <= source.channels for channel in channels):
                    raise ValueError("Build refers to an unavailable audio channel")
                for channel in range(1, source.channels + 1):
                    member = channels.get(channel)
                    mapping = dict(srcCh=str(channel), role=attrs["audioRole"],
                                   enabled="1" if member is not None else "0")
                    if member is not None and member.stereo:
                        mapping["outCh"] = ("L", "R")[channel - 1]
                    ET.SubElement(clip, "audio-channel-source", **mapping)
    return root, adjusted


def camera_role(edit):
    if edit.kind == "video":
        return f"video.camera-{edit.camera}"
    if edit.camera:
        return f"dialogue.camera-{edit.camera}"
    return f"dialogue.recorder-{edit.lane}"


def validate_fcp(root, timelines, sources, section_origins=None):
    resources = root.find("resources")
    formats = {node.get("id"): node for node in resources.findall("format")}
    assets = {asset.get("id"): asset for asset in resources.findall("asset")}
    projects = root.findall("library/event/project")
    if root.get("version") != "1.10" or len(projects) != len(timelines):
        raise ValueError("FCPXML project count mismatch")
    for project, (title, original, edits) in zip(projects, timelines):
        originals = (section_origins or {}).get(title, {})
        expected = Counter()
        physical_lanes = {}
        groups = fcp_groups(edits, originals)
        for group in groups:
            first = group[0]
            lane = first.lane if first.kind == "video" else -first.lane
            review = any(edit.review for edit in group)
            different_sound = not review and any(edit.different_sound for edit in group)
            for edit in group:
                role_edit = first if first.kind == "audio" else edit
                role = camera_role(originals.get(role_edit, role_edit))
                route = (edit.source, edit.start, lane, edit.channel)
                if route in physical_lanes:
                    raise ValueError("Ambiguous FCPXML channel route")
                physical_lanes[route] = edit.lane
                expected[(edit.source, lane, edit.lane, edit.kind, edit.start, edit.end,
                          fcp_source_in(edit, sources[edit.source], originals), edit.channel, edit.enabled, review, different_sound, role,
                          ("L", "R")[edit.channel - 1] if edit.stereo else None)] += 1
        if sum(expected.values()) != len(edits):
            raise ValueError("FCPXML grouping lost Build clip items")
        got = Counter()
        sequence = project.find("sequence")
        gap = sequence.find("spine/gap")
        if (project.get("name") != title or read_seconds(sequence.get("duration")) !=
                Fraction(int(original.findtext("duration")), rate(original))
                or read_seconds(formats[sequence.get("format")].get("frameDuration")) != 1 / rate(original)
                or read_seconds(gap.get("duration")) != read_seconds(sequence.get("duration"))
                or read_seconds(gap.get("start")) or read_seconds(gap.get("offset"))):
            raise ValueError("FCPXML project timing mismatch")
        clips = gap.findall("asset-clip")
        if len(clips) != len(groups):
            raise ValueError("FCPXML asset-clip count mismatch")
        for clip in clips:
            asset = assets[clip.get("ref")]
            path = str(local_path(asset.find("media-rep").get("src")))
            source = sources[path]
            asset_start = read_seconds(asset.get("start"))
            fmt = formats[asset.get("format")]
            if (asset_start != source.start or read_seconds(asset.get("duration")) != source.duration
                    or clip.get("tcFormat") != ("DF" if source.drop else "NDF")):
                raise ValueError("FCPXML asset timecode mismatch")
            if source.video:
                if (read_seconds(fmt.get("frameDuration")) != 1 / source.fps
                        or (int(fmt.get("width")), int(fmt.get("height"))) != source.video):
                    raise ValueError("FCPXML source picture format mismatch")
            elif fmt.get("name") != "FFFrameRateUndefined":
                raise ValueError("FCPXML audio-only format mismatch")
            start = read_seconds(clip.get("offset"))
            end = start + read_seconds(clip.get("duration"))
            ip = read_seconds(clip.get("start")) - asset_start
            lane = int(clip.get("lane"))
            mode = clip.get("srcEnable")
            enabled = clip.get("enabled") == "1"
            marker = clip.find("marker")
            review = marker is not None and marker.get("value") == "待确认"
            different_sound = marker is not None and marker.get("value") == DIFFERENT_SOUND_MARKER
            if mode not in (None, "video", "audio") or (lane > 0) != (mode != "audio"):
                raise ValueError("FCPXML lane or source mode mismatch")
            if mode != "audio":
                physical = physical_lanes.get((path, start, lane, 0))
                got[(path, lane, physical, "video", start, end, ip, 0,
                     enabled, review, different_sound, clip.get("videoRole"), None)] += 1
            channels = clip.findall("audio-channel-source[@enabled='1']")
            if bool(channels) != (mode != "video"):
                raise ValueError("FCPXML audio channel mismatch")
            for mapping in channels:
                channel = int(mapping.get("srcCh"))
                role = mapping.get("role")
                if role != clip.get("audioRole"):
                    raise ValueError("FCPXML audio role mismatch")
                physical = physical_lanes.get((path, start, lane, channel))
                got[(path, lane, physical, "audio", start, end, ip, channel,
                     enabled, review, different_sound, role, mapping.get("outCh"))] += 1
        if got != expected:
            raise ValueError("FCPXML clip readback mismatch")
