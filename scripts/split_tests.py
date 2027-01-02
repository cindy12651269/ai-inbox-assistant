"""Share the API's test files among the parallel CI jobs, so that they take about as long as each other.

    python scripts/split_tests.py 0 3            the files of the first of three jobs, relative to api/
    python scripts/split_tests.py record *.xml   new times, from the reports of `pytest --junitxml`

The files are found on disk, so a new one always runs; until its time is recorded it counts as an
average one. Only the balance depends on api/tests/durations.json.
"""

from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

API = Path(__file__).resolve().parent.parent / "api"
TIMES = API / "tests" / "durations.json"


def test_files(api: Path = API) -> list[str]:
    """What pytest finds by itself: its two default name patterns, in every folder below tests/."""
    found = {p for pattern in ("test_*.py", "*_test.py") for p in (api / "tests").rglob(pattern)}
    return sorted(p.relative_to(api).as_posix() for p in found)


def split(files: list[str], times: dict[str, float], parts: int) -> list[list[str]]:
    """The slowest file first, each to the part that has the least to do so far."""
    known = [times[f] for f in files if f in times]
    average = sum(known) / len(known) if known else 1.0
    shares: list[list[str]] = [[] for _ in range(parts)]
    load = [0.0] * parts
    for file in sorted(files, key=lambda f: (-times.get(f, average), f)):
        part = load.index(min(load))
        shares[part].append(file)
        load[part] += times.get(file, average)
    return [sorted(share) for share in shares]


def record(reports: list[str]) -> dict[str, float]:
    """Seconds per test file. Every report counts, so pass those of one whole run."""
    times: Counter[str] = Counter()
    for report in reports:
        for case in ET.parse(report).iter("testcase"):
            # "tests.test_x", or "tests.test_x.TestClass"
            module = re.match(r"(?:\w+\.)*?(?:test_\w+|\w+_test)(?=\.|$)", case.get("classname", ""))
            if module:
                times[module[0].replace(".", "/") + ".py"] += float(case.get("time", 0))
    return {file: round(seconds, 1) for file, seconds in sorted(times.items())}


def main(args: list[str]) -> None:
    if args[:1] == ["record"] and args[1:]:
        TIMES.write_text(json.dumps(record(args[1:]), indent=2) + "\n")
        return
    part, parts = map(int, args)
    if not 0 <= part < parts:
        sys.exit(f"no part {part} of {parts}")
    share = split(test_files(), json.loads(TIMES.read_text()), parts)[part]
    if not share:  # pytest with no file would run them all
        sys.exit(f"part {part} of {parts} has no test file")
    print("\n".join(share))


if __name__ == "__main__":
    main(sys.argv[1:])
