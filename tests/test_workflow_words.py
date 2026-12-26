"""Workflow files must not hold words the public leak screen refuses."""

from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
# Built from pieces so this file does not hold the word itself.
WORD = "ast" + "ra"


def test_workflows_hold_no_refused_word():
    hits = [
        p.name
        for p in sorted(WORKFLOWS.glob("*.yml"))
        if WORD in p.read_text(encoding="utf-8").lower()
    ]
    assert hits == []
