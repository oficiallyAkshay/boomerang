"""The repo-checks workflow keeps its promises, and its report helper works."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "repo-checks.yml"
HELPER = REPO_ROOT / ".github" / "repo-checks" / "report.py"

STEP_NAMES = [
    "zizmor",
    "actionlint",
    "spillproof",
    "osv-scanner",
    "lychee",
    "lychee-outside",
    "jscpd",
]
WARN_ONLY = {"lychee-outside", "jscpd"}


@pytest.fixture(scope="module")
def workflow() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def report():
    spec = importlib.util.spec_from_file_location("repo_checks_report", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_one_job_runs_on_every_pull_request(workflow: dict) -> None:
    triggers = workflow.get("on", workflow.get(True))
    assert "pull_request" in triggers
    assert not triggers["pull_request"], "a path filter would skip the check"
    assert list(workflow["jobs"]) == ["repo-checks"]


def test_the_job_has_a_read_only_token_and_no_secret(workflow: dict) -> None:
    assert workflow["permissions"] == {}
    assert workflow["jobs"]["repo-checks"]["permissions"] == {"contents": "read"}
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")


def test_each_tool_is_one_step_named_for_it(workflow: dict) -> None:
    steps = workflow["jobs"]["repo-checks"]["steps"]
    named = {step["name"]: step for step in steps if step.get("name") in STEP_NAMES}
    assert sorted(named) == sorted(STEP_NAMES)
    for name, step in named.items():
        assert "!cancelled()" in step["if"], f"{name} must run after an earlier failure"
        assert bool(step.get("continue-on-error")) == (name in WARN_ONLY), name


def test_every_action_is_pinned_to_a_commit(workflow: dict) -> None:
    for step in workflow["jobs"]["repo-checks"]["steps"]:
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"]), step["uses"]


def test_the_tool_pins_are_exact() -> None:
    folder = REPO_ROOT / ".github" / "repo-checks"
    for line in (folder / "requirements.txt").read_text().splitlines():
        assert line.startswith("#") or "==" in line, line
    package = json.loads((folder / "package.json").read_text())
    assert re.fullmatch(r"\d+\.\d+\.\d+", package["devDependencies"]["jscpd"])
    assert "@sha256:" in (folder / "Dockerfile").read_text()


def test_the_dependency_review_workflow_is_gone() -> None:
    assert not (WORKFLOW.parent / "dependency-review.yml").exists()


def scan(*vulns: tuple[str, str, str]) -> dict:
    packages = [
        {"package": {"name": n, "version": v}, "vulnerabilities": [{"id": i}]} for n, v, i in vulns
    ]
    return {"results": [{"source": {"path": "r.txt"}, "packages": packages}]}


def test_only_a_hole_the_head_adds_is_new(report) -> None:
    base = scan(("a", "1", "OSV-1"))
    head = scan(("a", "1", "OSV-1"), ("b", "2", "OSV-2"))
    assert report.new_vulns(base, head) == [("b", "2", "OSV-2")]
    assert report.new_vulns(head, head) == []
    assert report.new_vulns({}, {}) == []


def test_a_clone_in_a_changed_file_comes_first(report) -> None:
    clones = [
        {"firstFile": {"name": "old/a.py"}, "secondFile": {"name": "old/b.py"}, "lines": 9},
        {"firstFile": {"name": "old/a.py"}, "secondFile": {"name": "new/c.py"}, "lines": 5},
    ]
    new, old = report.split_clones(clones, {"new/c.py"})
    assert [c["lines"] for c in new] == [5]
    assert [c["lines"] for c in old] == [9]


def test_main_prints_new_holes_and_fails(report, tmp_path, capsys) -> None:
    base, head = tmp_path / "base.json", tmp_path / "head.json"
    base.write_text(json.dumps(scan()))
    head.write_text(json.dumps(scan(("b", "2", "OSV-2"))))
    assert report.main(["new-vulns", str(base), str(head)]) == 1
    assert "OSV-2" in capsys.readouterr().out
    assert report.main(["new-vulns", str(base), str(base)]) == 0


def test_main_fails_on_an_unreadable_scan(report, tmp_path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    assert report.main(["new-vulns", str(bad), str(bad)]) == 2
    assert report.main(["new-vulns", str(tmp_path / "missing.json"), str(bad)]) == 2


def test_main_lists_clones_with_the_new_ones_first(report, tmp_path, capsys) -> None:
    jscpd = tmp_path / "jscpd-report.json"
    jscpd.write_text(
        json.dumps(
            {
                "duplicates": [
                    {"firstFile": {"name": "x.py"}, "secondFile": {"name": "y.py"}, "lines": 7},
                    {"firstFile": {"name": "n.py"}, "secondFile": {"name": "y.py"}, "lines": 3},
                ]
            }
        )
    )
    changed = tmp_path / "changed.txt"
    changed.write_text("n.py\n")
    assert report.main(["clones", str(jscpd), str(changed)]) == 0
    out = capsys.readouterr().out
    assert out.index("n.py") < out.index("x.py")
    assert "2 copies" in out


def test_main_names_a_bad_command(report) -> None:
    assert report.main(["nothing"]) == 2
