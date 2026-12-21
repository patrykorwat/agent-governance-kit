#!/usr/bin/env python3
"""Reference task gate: emit at most one open task, read-only and fail-closed.

Priority (first match wins):
  0. INBOX.md                    -> first "- [ ]" line (owner inbox)
  1. PRIORITIES.md ## DIRECTIVES -> first "- [" inside the section
  2. TASKS.md                    -> first "- [ ]" before "## Last tick"
  3. BACKLOG.md ## POOL          -> first "- [ ]" inside the section
  -  nothing                     -> {"wakeAgent": false}

The gate never writes. Queue entries use: "- [ ] <title> :: <context> :: <DoD> :: <source>".
The caller is expected to MOVE (cut) the entry, not copy it, so it is not emitted twice.
Root directory: $OPS_DIR (default: ./ops next to the repo root).
"""
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(os.environ.get("OPS_DIR", str(pathlib.Path(__file__).resolve().parent.parent / "ops")))


def first_open_line(lines):
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("- [ ]"):
            return i, s[5:].strip()
    return None, None


def section(lines, header):
    """Return (start_idx, end_idx) of a markdown ## section, or (None, None)."""
    start = None
    for i, line in enumerate(lines):
        if line.strip().lower() == header.lower():
            start = i + 1
            continue
        if start is not None and line.startswith("## "):
            return start, i
    if start is not None:
        return start, len(lines)
    return None, None


def main():
    inbox = ROOT / "INBOX.md"
    if inbox.exists():
        lines = inbox.read_text(encoding="utf-8").splitlines()
        idx, text = first_open_line(lines)
        if text:
            print(f"MANDATE from INBOX.md (line {idx + 1}): {text}\n"
                  f"Cut this line from INBOX.md (move, not copy) and execute it.")
            return 0

    priorities = ROOT / "PRIORITIES.md"
    if priorities.exists():
        lines = priorities.read_text(encoding="utf-8").splitlines()
        a, b = section(lines, "## DIRECTIVES")
        if a is not None:
            idx, text = first_open_line(lines[a:b])
            if text:
                print(f"MANDATE from PRIORITIES.md ## DIRECTIVES (line {a + idx + 1}): {text}\n"
                      f"Cut the directive from ## DIRECTIVES (MOVE, not copy) and execute it.")
                return 0

    tasks = ROOT / "TASKS.md"
    if tasks.exists():
        lines = tasks.read_text(encoding="utf-8").splitlines()
        stop = len(lines)
        for i, line in enumerate(lines):
            if line.strip().lower().startswith("## last tick") or line.strip().lower().startswith("## ostatni tick"):
                stop = i
                break
        idx, text = first_open_line(lines[:stop])
        if text:
            print(f"TASK: {text}\nSource: TASKS.md (line {idx + 1}). Mark it [x] with an artifact path when done.")
            return 0

    backlog = ROOT / "TASKS-BACKLOG.md"
    if not backlog.exists():
        backlog = ROOT / "BACKLOG.md"
    if backlog.exists():
        lines = backlog.read_text(encoding="utf-8").splitlines()
        a, b = section(lines, "## POOL")
        if a is not None:
            idx, text = first_open_line(lines[a:b])
            if text:
                print(f"TASK: {text}\nSource: {backlog.name} ## POOL (line {a + idx + 1}). "
                      f"Flip the item in POOL and mark it done with an artifact path.")
                return 0

    print(json.dumps({"wakeAgent": False}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
