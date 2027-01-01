"""Build time-range exports from the main XMEML sequence."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
import json
from xml.etree.ElementTree import SubElement

from export.app_formats import edit_list, media_tracks, rate


def load_ranges(path, duration):
    rows = json.loads(path.read_text(encoding="utf-8")) if path is not None else []
    if not isinstance(rows, list):
        raise ValueError("Sections must be a JSON array")
    previous_end = 0
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip()
                or type(row.get("start")) is not int or type(row.get("end")) is not int
                or not previous_end <= row["start"] < row["end"] <= duration):
            raise ValueError("Each section needs a name and a valid main-sequence frame interval")
        previous_end = row["end"]
    return rows if len(rows) > 1 else []


def clip_nodes(sequence):
    for kind, lane, track in media_tracks(sequence):
        for index, clip in enumerate(track.findall("clipitem"), 1):
            yield kind, lane, index, clip


def slice_sequence(main, files, main_edits, title, start, end, identifier):
    sequence = deepcopy(main)
    sequence.set("id", identifier)
    sequence.find("name").text = title
    sequence.find("duration").text = str(end - start)
    fps = rate(main)
    for _, _, track in media_tracks(sequence):
        for clip in track.findall("clipitem"):
            old_start = int(clip.findtext("start"))
            first = max(start, old_start)
            last = min(end, int(clip.findtext("end")))
            if last <= first:
                track.remove(clip)
                continue
            source_rate = rate(clip, fps)
            source_in = int(clip.findtext("in"))
            source_first = source_in + Fraction(first - old_start, fps) * source_rate
            source_last = source_in + Fraction(last - old_start, fps) * source_rate
            if source_first.denominator != 1 or source_last.denominator != 1:
                raise ValueError("Section boundary is off the Build clip's source frame grid")
            for tag, value in (("start", first - start), ("end", last - start),
                               ("in", int(source_first)), ("out", int(source_last))):
                clip.find(tag).text = str(value)

    positions = {}
    for kind, lane, index, clip in clip_nodes(sequence):
        old_id = clip.get("id")
        if not old_id or old_id in positions:
            raise ValueError("Section needs unique Build clip IDs")
        new_id = f"{identifier}-{old_id}"
        positions[old_id] = (kind, lane, index, new_id)
        clip.set("id", new_id)
        # The main Premiere timeline contains the canonical file definitions.
        file = clip.find("file")
        file_id = file.get("id")
        file.clear()
        file.set("id", file_id)
    if not positions:
        raise ValueError("Section contains no clips")

    for _, _, _, clip in clip_nodes(sequence):
        for link in clip.findall("link"):
            target = positions.get(link.findtext("linkclipref"))
            if target is None:
                clip.remove(link)
                continue
            kind, lane, index, new_id = target
            for tag, value in (("linkclipref", new_id), ("mediatype", kind),
                               ("trackindex", lane), ("clipindex", index)):
                element = link.find(tag)
                if element is None:
                    element = SubElement(link, tag)
                element.text = str(value)

    lower, upper = Fraction(start, fps), Fraction(end, fps)
    expected = []
    original_by_edit = {}
    for original in main_edits:
        first, last = max(lower, original.start), min(upper, original.end)
        if last <= first:
            continue
        picture = positions.get(original.picture_id)
        cut = replace(original, start=first - lower, end=last - lower,
                      source_in=original.source_in + first - original.start,
                      source_out=original.source_in + last - original.start,
                      camera=original.camera if picture else 0, picture_id=picture[3] if picture else None)
        expected.append(cut)
        original_by_edit[cut] = original
    if Counter(edit_list(sequence, files)) != Counter(expected):
        raise ValueError("Section clip readback differs from the main timeline range")
    return sequence, expected, original_by_edit
