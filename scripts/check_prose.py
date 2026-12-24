#!/usr/bin/env python3
"""Prose gate.

Two modes, and they look at different things.

With no flag it scans every tracked text file for the em dash, which the
packet style forbids. Hits are reported by file and line, never by content.
The repo root is resolved from this file's own path, so the tree scan reads
the same files whatever directory it was run from. Leaks of private values are
Spillproof's job, in CI, and not this script's.

``--packet FILE`` scans that one file and nothing else, so it works wherever
the skill happens to be installed and needs no git repository around it. It
adds the checks that only make sense on a built packet: the standalone banned
word, the data-rid attribute, and a link to a fragment of the packet itself. A
packet is printed and mailed, so an attribute carrying a message id and a link
that goes nowhere on paper are both noise a reviewer should never have to see.

A file that opens with a UTF-16 byte order mark is decoded as UTF-16 before
anything else looks at it. Such a file is full of NUL bytes, so the binary
test used to wave it through unread, which is a hole in a gate whose job is
to find an em dash nobody meant to ship.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# Resolved from this file rather than from the working directory, so a run
# from anywhere reads the same tree.
REPO_ROOT = Path(__file__).resolve().parents[1]

# The two prose rules, defined once for the whole repo. build.py imports them
# so a packet and the gate can never disagree about what they forbid.
EM_DASH = "\u2014"  # the character itself never appears in this repo
SKIP_NAMES = {"uv.lock"}
SKIP_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2"}
BANNED_WORD_RE = re.compile(r"\bdue\b", re.IGNORECASE)

# Markup that has no business in a finished packet.
DATA_RID_RE = re.compile(r"data-rid=")
FRAGMENT_LINK = 'href="#'

# Both UTF-16 orders. A UTF-32 file opens with the first of these too, and
# reads as mojibake rather than as nothing at all, which is the safer failure.
UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def git_files(root: Path | None = None) -> list[Path]:
    """Every tracked file, as paths relative to the repo root."""
    # "git" is a fixed, trusted binary name; resolving it through PATH is
    # what every git user already expects, not untrusted input reaching argv.
    out = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=str(root) if root else None,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [Path(name) for name in out.split("\0") if name]


def is_scannable(path: Path) -> bool:
    """True for text files the gate should read.

    A UTF-16 file is scannable even though it is mostly NUL bytes, because
    ``read_text`` knows how to decode it.
    """
    if path.name in SKIP_NAMES or path.suffix.lower() in SKIP_SUFFIXES:
        return False
    try:
        with path.open("rb") as handle:
            head = handle.read(8192)
    except OSError:
        return False
    if head.startswith(UTF16_BOMS):
        return True
    return b"\0" not in head


def read_text(path: Path) -> str:
    """The file's text, decoded as UTF-16 when it opens with a UTF-16 mark."""
    raw = path.read_bytes()
    if raw.startswith(UTF16_BOMS):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8", errors="replace")


def scan_text(name: str, text: str, packet: bool = False) -> list[str]:
    """Every rule that applies, line by line. Returns error strings.

    ``packet`` turns on the three rules that only mean something on a built
    packet. They were two flags, taken apart for a caller that wanted the
    banned word without the markup rules; no caller ever wanted that, and one
    flag that means "this text is a packet" is the thing both callers do want.
    """
    errors: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if EM_DASH in line:
            errors.append(f"{name}:{number}: em dash")
        if packet:
            if BANNED_WORD_RE.search(line):
                errors.append(f"{name}:{number}: banned word")
            if DATA_RID_RE.search(line):
                errors.append(f"{name}:{number}: data-rid attribute")
            if FRAGMENT_LINK in line:
                errors.append(f"{name}:{number}: fragment link")
    return errors


def scan(files: list[Path], root: Path | None = None) -> list[str]:
    """Check every readable text file in files. Returns error strings.

    ``root`` is where a relative path in ``files`` is read from, so a tree scan
    reads the repo's own files whatever directory the gate was run from, while
    the name in an error stays the repo relative one a reader can act on.
    """
    errors: list[str] = []
    for path in files:
        target = path if root is None else root / path
        if not target.is_file() or not is_scannable(target):
            continue
        errors.extend(scan_text(path.as_posix(), read_text(target)))
    return errors


def main(argv: list[str] | None = None) -> int:
    """Prose gate."""
    parser = argparse.ArgumentParser(description="Prose gate.")
    parser.add_argument("--packet", type=Path, help="check this built packet, and nothing else")
    args = parser.parse_args(argv)

    if args.packet:
        errors = scan_text(args.packet.as_posix(), read_text(args.packet), packet=True)
    else:
        errors = scan(git_files(REPO_ROOT), root=REPO_ROOT)

    for error in errors:
        print(error)
    print(f"check_prose: {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
