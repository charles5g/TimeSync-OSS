"""Export an existing TimeSync Build XML to Premiere, Resolve and Final Cut."""
import argparse
from collections import Counter
from dataclasses import replace
import json
import os
from engine.diagnostics import write_exception
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata
from xml.etree import ElementTree as ET
from xml.parsers import expat
from xml.sax.saxutils import escape

from export.app_formats import (
    edit_list, fcp_xml, file_definitions, lexical_xml, local_path, read_sources,
    resolve_xml, safe_name, validate_fcp,
)

from export.app_sections import load_ranges, slice_sequence


class ExportCancelled(RuntimeError):
    pass


def absent(path):
    if path.exists() or path.is_symlink():
        raise FileExistsError("Export sidecar already exists")


def empty_directory(path):
    if path.is_symlink() or not path.is_dir() or any(path.iterdir()):
        raise ValueError("Output directory must be an existing empty directory")


def write_xml(path, root):
    with path.open("xb") as output:
        output.write(lexical_xml(root))
    return ET.parse(path).getroot()


def unique_section_names(names, main):
    reserved = {unicodedata.normalize("NFC", main).casefold()}
    for title in names:
        base = safe_name(title)
        name = base
        number = 2
        while unicodedata.normalize("NFC", name).casefold() in reserved:
            name = f"{base} ({number})"
            number += 1
        reserved.add(unicodedata.normalize("NFC", name).casefold())
        yield name


def premiere_xml(data, root, timelines, *, remove=(), sections=()):
    """Patch name text by byte offset to preserve Build's XML spelling."""
    targets = {}
    names_by_id = {}
    for title, sequence, _ in timelines:
        name = sequence.find("name")
        if name is None:
            raise ValueError("Build sequence is missing its name element")
        targets[name] = title
        if identifier := sequence.get("id"):
            names_by_id[identifier] = title

    removed_nodes = {node for sequence in remove for node in sequence.iter()}
    for clip in root.iter("clipitem"):
        reference = clip.find("sequence")
        name = clip.find("name")
        if (clip not in removed_nodes and reference is not None and name is not None
                and reference.get("id") in names_by_id):
            targets[name] = names_by_id[reference.get("id")]

    parser = expat.ParserCreate()
    name_opening = re.compile(rb"""<name\b(?:[^>'"]|"[^"]*"|'[^']*')*>""")
    nodes = iter(root.iter())
    stack = []
    patches = []
    remove = set(remove)
    parent = root.find("project/children")
    parent = root if parent is None else parent
    insertion = None

    def start_element(_tag, _attrs):
        node = next(nodes)
        offset = None
        if node in targets and node.text != targets[node]:
            opening = name_opening.match(data, parser.CurrentByteIndex)
            if opening is None or opening[0].endswith(b"/>") or len(node):
                raise ValueError("Expected a Build name with text content")
            offset = opening.end()
        stack.append((node, offset, parser.CurrentByteIndex))

    def end_element(_tag):
        nonlocal insertion
        node, offset, opening = stack.pop()
        if node is parent:
            insertion = parser.CurrentByteIndex
        if node in remove:
            closing = parser.CurrentByteIndex
            if data.startswith(b"</sequence", closing):
                closing = data.index(b">", closing) + 1
            patches.append((opening, closing, b""))
        elif offset is not None:
            patches.append((offset, parser.CurrentByteIndex, escape(targets[node]).encode("utf-8")))

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.Parse(data, True)
    chunks = []
    previous = 0
    if sections:
        fragments = b"".join(ET.tostring(section, encoding="utf-8") for section in sections)
        patches.append((insertion, insertion, fragments))
    for start, end, replacement in sorted(patches):
        chunks.extend((data[previous:start], replacement))
        previous = end
    chunks.append(data[previous:])
    return b"".join(chunks)


def validate_resolve(root, expected, sources):
    if len(root) != 1 or root[0].tag != "sequence":
        raise ValueError("Resolve requires one top-level sequence")
    files = file_definitions(root)
    if Counter(edit_list(root[0], files)) != Counter(replace(edit, stereo=False) for edit in expected):
        raise ValueError("Resolve clip readback mismatch")
    for ref in files.values():
        source = sources[str(local_path(ref.findtext("pathurl")))]
        tc = ref.find("timecode")
        if (tc.findtext("string") != source.code or int(tc.findtext("frame")) != source.frames
                or tc.findtext("displayformat") != ("DF" if source.drop else "NDF")
                or ET.tostring(tc.find("rate")) != ET.tostring(ref.find("rate"))):
            raise ValueError("Resolve source timecode mismatch")


def export(build, output, name, report, progress=None, cancel=None, sections=None):
    premiere_title = name
    name = safe_name(name)
    if output.is_symlink():
        raise ValueError("Output directory cannot be a symlink")
    output = output.resolve()
    report = report.absolute()
    report = report.parent.resolve() / report.name
    if progress is not None:
        progress = progress.absolute()
        progress = progress.parent.resolve() / progress.name
    if cancel is not None:
        cancel = cancel.resolve()
    empty_directory(output)
    if report == output or output in report.parents:
        raise ValueError("Report must be outside the output directory")
    if progress is not None and (output in progress.parents or progress in (output, report, cancel)):
        raise ValueError("Progress needs a separate path outside the output directory")
    if cancel is not None and (output in cancel.parents or cancel in (output, report)):
        raise ValueError("Cancellation flag needs a separate path outside the output directory")
    absent(report)
    start = time.monotonic()
    progress_file = None
    finished = False

    def check_cancel():
        if cancel is not None and cancel.exists():
            raise ExportCancelled("Export cancelled")

    def update(stage, done, total):
        if stage != "end":
            check_cancel()
        if progress_file is not None:
            stages = ("prepare", "probe", "xml", "end")
            progress_file.write(json.dumps(dict(stage=stage, stage_index=stages.index(stage) + 1,
                                                stage_count=len(stages), done=done, total=total,
                                                current="", elapsed=round(time.monotonic() - start, 3),
                                                job_remaining_seconds=None, remaining_seconds=None,
                                                heartbeat=False)) + "\n")
            progress_file.flush()

    try:
        check_cancel()
        if progress is not None:
            progress_file = progress.open("x", encoding="utf-8")
        update("prepare", 0, 1)
        if not build.is_file():
            raise ValueError("Build XML must be a file")
        data = build.read_bytes()
        root = ET.fromstring(data)
        if root.tag != "xmeml" or root.get("version") not in ("4", "5"):
            raise ValueError("Expected a TimeSync Build xmeml document")
        sequences = root.findall("project/children/sequence") or root.findall("sequence")
        if not sequences:
            raise ValueError("Build contains no timelines")
        files = file_definitions(root)
        main = sequences[0]
        main_edits = list(edit_list(main, files))
        if not main_edits:
            raise ValueError("Build contains an empty main timeline")
        ranges = load_ranges(sections, int(main.findtext("duration")))
        titles = unique_section_names((row["name"] for row in ranges), name)
        timelines = [(name, main, main_edits)]
        origins = {}
        reserved = {node.get("id") for node in root.iter() if node.get("id")}
        for index, (title, row) in enumerate(zip(titles, ranges), 1):
            check_cancel()
            identifier = f"timesync-export-section-{index}"
            while any(key == identifier or key.startswith(f"{identifier}-") for key in reserved):
                identifier += "_"
            part, edits, original_by_edit = slice_sequence(
                main, files, main_edits, title, row["start"], row["end"], identifier)
            timelines.append((title, part, edits))
            origins[title] = original_by_edit
        premiere_timelines = [(premiere_title, main, main_edits), *timelines[1:]]
        warnings = []
        sources = read_sources(file_definitions(main), check_cancel, update, warnings)
        filenames = dict(premiere=f"{name}（Premiere）.xml", resolve=f"{name}（达芬奇）.xml",
                         fcp=f"{name}（Final Cut）.fcpxml")
        section_files = [(title, Path("按时段") / f"{title}（达芬奇）.xml") for title, _, _ in timelines[1:]]
        result = dict(ok=True, files={key: str(output / value) for key, value in filenames.items()},
                      sections=[dict(name=title, resolve=str(output / value)) for title, value in section_files],
                      clips=len(main_edits), warnings=warnings)
        with tempfile.TemporaryDirectory(prefix=".timesync-export-", dir=output.parent) as temporary:
            staging = Path(temporary) / "output"
            staging.mkdir()
            premiere = staging / filenames["premiere"]
            if section_files:
                (staging / "按时段").mkdir()
            premiere.write_bytes(premiere_xml(data, root, premiere_timelines[:1], remove=sequences[1:],
                                              sections=[part for _, part, _ in timelines[1:]]))
            premiere_root = ET.parse(premiere).getroot()
            premiere_sequences = (premiere_root.findall("project/children/sequence")
                                  or premiere_root.findall("sequence"))
            premiere_files = file_definitions(premiere_root)
            if (len(premiere_sequences) != len(timelines) or
                    [seq.findtext("name") for seq in premiere_sequences] != [title for title, _, _ in premiere_timelines] or
                    any(Counter(edit_list(seq, premiere_files)) != Counter(rows)
                        for seq, (_, _, rows) in zip(premiere_sequences, timelines))):
                raise ValueError("Premiere clip readback mismatch")
            total = len(timelines) + 2
            update("xml", 1, total)
            for index, ((title, seq, rows), filename) in enumerate(
                    zip(timelines, [filenames["resolve"], *(value for _, value in section_files)]), 2):
                resolve = write_xml(staging / filename, resolve_xml(root.get("version"), seq, title, files, sources))
                validate_resolve(resolve, rows, sources)
                update("xml", index, total)
            fcp, adjusted = fcp_xml(name, timelines, sources, check_cancel, origins)
            validate_fcp(write_xml(staging / filenames["fcp"], fcp), timelines, sources, origins)
            result["technical"] = {"fcp_source_in_adjusted": adjusted}
            update("xml", total, total)
            # Publish the report only after the complete set of timelines is visible.
            # Its temporary file lives on the destination filesystem for an exclusive link.
            with tempfile.TemporaryDirectory(prefix=".timesync-receipt-", dir=report.parent) as receipt_dir:
                staged_report = Path(receipt_dir) / "report.json"
                with staged_report.open("x", encoding="utf-8") as stream:
                    json.dump(result, stream, ensure_ascii=False)
                    stream.write("\n")
                json.loads(staged_report.read_text(encoding="utf-8"))
                publish(staging, output, staged_report, report, check_cancel, update)
        finished = True
        return result
    finally:
        if progress_file is not None:
            try:
                progress_file.close()
            finally:
                if not finished:
                    progress.unlink(missing_ok=True)


def publish(staging, output, staged_report, report, check_cancel, update):
    check_cancel()
    empty_directory(output)
    stat = output.stat()
    original_mode = stat.st_mode & 0o777
    staging.chmod(original_mode)
    check_cancel()
    if os.name == "nt":
        # Windows cannot replace an empty directory with another directory.
        # Its rename refuses a destination created after the rmdir.
        output.rmdir()
    try:
        staging.rename(output)
    except OSError:
        if os.name == "nt":
            output.mkdir(exist_ok=True)
        raise
    receipt_published = False
    try:
        if os.name == "nt":
            staged_report.rename(report)
        else:
            os.link(staged_report, report)
        receipt_published = True
        update("end", 1, 1)
    except BaseException:
        if receipt_published:
            report.unlink()
        output.rename(staging)
        output.mkdir(mode=original_mode, exist_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(prog="timesync export", description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--name", required=True)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--progress", type=Path)
    parser.add_argument("--cancel", type=Path)
    parser.add_argument("--sections", type=Path)
    args = parser.parse_args(argv)
    try:
        export(args.build, args.output_dir, args.name, args.report, args.progress, args.cancel, args.sections)
    except (OSError, ValueError, ExportCancelled, ArithmeticError, TypeError, KeyError, AttributeError,
            ET.ParseError, expat.ExpatError) as exc:
        destination = os.environ.get("TIMESYNC_DIAGNOSTIC")
        if destination:
            write_exception(destination, exc)
        else:
            print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
