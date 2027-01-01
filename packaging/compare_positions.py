"""Compare packaged placements against each other and the shared fixture."""
import argparse
from fractions import Fraction
import json
from pathlib import Path


MODES = ("build", "sync", "chronology", "chapters")
ALIGNED_MODES = ("build", "sync")


def fixture_starts(fixture):
    fps = Fraction(fixture["fps"])
    starts = fixture["starts_seconds"]
    if fps <= 0 or not starts:
        raise ValueError("Missing fixture frame rate or starts")
    return {name: Fraction(seconds) * fps for name, seconds in starts.items()}


def compare(mac, windows, truth):
    summaries = {}
    for mode in MODES:
        left, right = mac[mode], windows[mode]
        if not left or len(left) != len(right):
            raise ValueError(f"{mode}: clip counts differ or are empty ({len(left)} vs {len(right)})")
        files = set()
        max_platform = max_truth = Fraction(0)
        shifted = 0
        for a, b in zip(left, right):
            if len(a) != 8 or len(b) != 8 or a[:4] != b[:4] or a[6:] != b[6:]:
                raise ValueError(f"{mode}: row structure or source range differs: {a!r} vs {b!r}")
            mac_start, mac_end = map(Fraction, a[4:6])
            win_start, win_end = map(Fraction, b[4:6])
            if mac_end - mac_start != win_end - win_start:
                raise ValueError(f"{mode}: row length differs: {a!r} vs {b!r}")
            if mode not in ALIGNED_MODES:
                # These modes include edited sections and nested sequence rows.
                # Their timeline coordinates are not the original scene clock.
                if a != b:
                    raise ValueError(f"{mode}: edited timeline differs: {a!r} vs {b!r}")
                continue
            name = a[3]
            if name not in truth:
                raise ValueError(f"{mode}: missing fixture truth for {name}")
            files.add(name)
            expected = truth[name] + Fraction(a[6])
            platform_delta = abs(mac_start - win_start)
            errors = (abs(mac_start - expected), abs(win_start - expected))
            if platform_delta > 1 or max(errors) > 1:
                raise ValueError(f"{mode}: row {a[0]} {name}: Mac={mac_start}, Windows={win_start}, "
                                 f"truth={expected}, platform delta={platform_delta}, "
                                 f"truth errors={errors[0]}/{errors[1]} frames")
            shifted += platform_delta != 0
            max_platform = max(max_platform, platform_delta)
            max_truth = max(max_truth, *errors)
        if mode in ALIGNED_MODES and files != truth.keys():
            raise ValueError(f"{mode}: missing placements for {', '.join(sorted(truth.keys() - files))}")
        summary = {"rows": len(left), "shifted_rows": shifted, "max_platform_frames": str(max_platform)}
        if mode in ALIGNED_MODES:
            summary["max_truth_error_frames"] = str(max_truth)
        summaries[mode] = summary
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mac", type=Path)
    parser.add_argument("windows", type=Path)
    parser.add_argument("fixture_truth", type=Path)
    args = parser.parse_args()
    try:
        mac, windows, fixture = (
            json.loads(path.read_text(encoding="utf-8"))
            for path in (args.mac, args.windows, args.fixture_truth)
        )
        print(json.dumps(compare(mac["positions"], windows["positions"], fixture_starts(fixture)), indent=2))
    except (OSError, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        parser.exit(1, f"R2: {exc}\n")


if __name__ == "__main__":
    main()
