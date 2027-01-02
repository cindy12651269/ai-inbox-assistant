"""How CI shares the test files among its jobs (scripts/split_tests.py): every file runs exactly once."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "split_tests.py"
spec = importlib.util.spec_from_file_location("split_tests", SCRIPT)
split_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(split_tests)


@pytest.mark.parametrize("parts", range(1, 7))
def test_every_file_is_in_exactly_one_part(parts, capsys):
    shown = []
    for part in range(parts):
        split_tests.main([str(part), str(parts)])
        shown += capsys.readouterr().out.split()
    here = {f"tests/{p.name}" for p in Path(__file__).parent.glob("test_*.py")}
    assert here <= set(shown) and len(shown) == len(set(shown))


def test_a_new_file_is_found_wherever_pytest_would(tmp_path):
    (tmp_path / "tests" / "deep").mkdir(parents=True)
    for name in ("test_new.py", "deep/test_new.py", "other_test.py", "helper.py"):
        (tmp_path / "tests" / name).touch()
    assert split_tests.test_files(tmp_path) == [
        "tests/deep/test_new.py",
        "tests/other_test.py",
        "tests/test_new.py",
    ]


def test_the_slow_files_are_spread_and_an_unknown_one_counts_as_average():
    times = {"a": 9.0, "b": 8.0, "c": 2.0, "gone": 1.0}
    assert split_tests.split(["a", "b", "c", "new"], times, 2) == [["a", "c"], ["b", "new"]]


def test_a_part_that_would_run_nothing_or_does_not_exist_is_an_error(monkeypatch):
    for args in (["3", "3"], ["-1", "3"]):
        with pytest.raises(SystemExit, match="no part"):
            split_tests.main(args)
    monkeypatch.setattr(split_tests, "test_files", lambda: ["tests/test_one.py"])
    with pytest.raises(SystemExit, match="has no test file"):
        split_tests.main(["1", "2"])


def test_the_times_come_from_pytest_s_reports(tmp_path, monkeypatch):
    for n, cases in enumerate(
        (
            '<testcase classname="tests.test_a" time="1.25"/>'
            '<testcase classname="tests.test_b.TestC" time="2"/>',
            '<testcase classname="tests.test_a" time="1"/><testcase classname="" time="5"/>',
        )
    ):
        (tmp_path / f"{n}.xml").write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")
    monkeypatch.setattr(split_tests, "TIMES", tmp_path / "durations.json")
    split_tests.main(["record", str(tmp_path / "0.xml"), str(tmp_path / "1.xml")])
    assert json.loads((tmp_path / "durations.json").read_text()) == {
        "tests/test_a.py": 2.2,
        "tests/test_b.py": 2.0,
    }
