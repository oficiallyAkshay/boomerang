"""Small readers for the repo-checks workflow.

Two commands, both plain Python with no dependency:

    report.py new-vulns BASE.json HEAD.json
        Print each known hole the head carries and the base does not. Exit 1
        when there is one, 2 when a scan file cannot be read.

    report.py clones JSCPD_REPORT.json CHANGED_FILES.txt
        Print the copies jscpd found, the ones that touch a changed file
        first. It only reports; it exits 0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

LIMIT = 40


def holes(scan: dict) -> set[tuple[str, str, str]]:
    """Every (package, version, advisory id) an osv-scanner JSON scan holds."""
    found = set()
    for result in scan.get("results", []):
        for entry in result.get("packages", []):
            package = entry["package"]
            for vuln in entry.get("vulnerabilities", []):
                found.add((package["name"], package["version"], vuln["id"]))
    return found


def new_vulns(base: dict, head: dict) -> list[tuple[str, str, str]]:
    """The holes the head adds. A hole already in the base never counts."""
    return sorted(holes(head) - holes(base))


def split_clones(clones: list[dict], changed: set[str]) -> tuple[list[dict], list[dict]]:
    """Copies that touch a changed file, then the rest."""
    new, old = [], []
    for clone in clones:
        files = {clone["firstFile"]["name"], clone["secondFile"]["name"]}
        (new if files & changed else old).append(clone)
    return new, old


def describe(clone: dict) -> str:
    """One bullet for one copy."""
    first, second = clone["firstFile"]["name"], clone["secondFile"]["name"]
    return f"- {clone['lines']} lines: `{first}` and `{second}`"


def main(argv: list[str]) -> int:
    """Run one command; the return value is the exit code."""
    if len(argv) == 3 and argv[0] == "new-vulns":
        try:
            base, head = (json.loads(Path(p).read_text(encoding="utf-8")) for p in argv[1:])
        except (OSError, ValueError) as error:
            print(f"cannot read a scan: {error}", file=sys.stderr)
            return 2
        added = new_vulns(base, head)
        for name, version, ident in added:
            print(f"new hole: {name} {version} {ident}")
        return 1 if added else 0
    if len(argv) == 3 and argv[0] == "clones":
        clones = json.loads(Path(argv[1]).read_text(encoding="utf-8")).get("duplicates", [])
        changed = set(Path(argv[2]).read_text(encoding="utf-8").split())
        new, old = split_clones(clones, changed)
        print(f"### jscpd: {len(clones)} copies, {len(new)} in files this change touches")
        for title, group in (("In changed files", new), ("Elsewhere", old)):
            print(f"\n**{title}**")
            lines = [describe(c) for c in group[:LIMIT]]
            print("\n".join(lines) if lines else "none")
            if len(group) > LIMIT:
                print(f"- and {len(group) - LIMIT} more")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
