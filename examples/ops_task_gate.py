#!/usr/bin/env python3
"""Reference task gate v2: atomic claim + lease (fail-closed, single-flight).

Priority (first match wins):
  0. INBOX.md                       -> first "- [ ]" line (owner inbox)
  1. PRIORITIES.md ## DIRECTIVES    -> first "- [ ]" in the section (also PRIORYTETY.md ## DYREKTYWY)
  2. TASKS.md                       -> first "- [ ]" before "## Last tick" / "## Ostatni tick"
  3. TASKS-BACKLOG.md ## POOL       -> first "- [ ]" in the section
  -  nothing                        -> {"wakeAgent": false}

Unlike v1 (read-only), v2 is the only writer of the hand-off: under an exclusive
flock it MOVES the selected INBOX/directive line to the top of TASKS.md (never a
copy) and records a lease in `.gate_lease.json` (TTL: OPS_LEASE_TTL_MIN, default 90).

Lease semantics:
  - active lease            -> {"wakeAgent": false, "reason": "NOOP_ACTIVE_LEASE"}
  - expired lease, row open -> resume the same row (no duplicate; counter `resumes`)
  - row is [x] / gone       -> lease cleared, next task selected

Modes:
  (no args)     claim + print the task
  --dry-run     preview only (no writes, no lease) — safe for diagnostics
  --heartbeat   extend the active lease (call after every finished stage)
  --release     drop the lease (optional: gate clears it automatically on [x])

Crash safety: TASKS.md is written first, then the lease, then the source row is
removed; queue insert is idempotent by title (a crash between writes never duplicates
or loses a task, and a stale source row left by a crash is reconciled on the next run).

Root directory: $OPS_DIR (default: ./ops next to the repo root).
Queue entries: "- [ ] <title> :: <context> :: <DoD> :: <source>".
"""
import datetime
import fcntl
import json
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(os.environ.get("OPS_DIR", str(pathlib.Path(__file__).resolve().parent.parent / "ops")))
INBOX = ROOT / "INBOX.md"
TASKS = ROOT / "TASKS.md"
BACKLOG = ROOT / "TASKS-BACKLOG.md"
if not BACKLOG.exists() and (ROOT / "BACKLOG.md").exists():
    BACKLOG = ROOT / "BACKLOG.md"
LOCK = ROOT / ".gate.lock"
LEASE = ROOT / ".gate_lease.json"
TTL_MIN = int(os.environ.get("OPS_LEASE_TTL_MIN", "90"))

PRIORITY_NAMES = ("PRIORITIES.md", "PRIORYTETY.md")
DIRECTIVE_SECTIONS = ("## DIRECTIVES", "## DYREKTYWY")


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except Exception:
        return None


def read(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except Exception:
        return ""


def write(path, text):
    path = pathlib.Path(path)
    tmp = path.with_name(path.name + ".gate.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def title_key(line):
    body = line[5:] if line.startswith("- [") and len(line) > 5 else line
    return re.sub(r"\s+", " ", body.split(" :: ")[0].strip())


def queue_rows(tasks_text):
    rows = []
    for ln in tasks_text.splitlines():
        low = ln.strip().lower()
        if low.startswith("## last tick") or low.startswith("## ostatni tick"):
            break
        if ln.startswith("## "):
            continue
        if ln.startswith("- [ ]"):
            rows.append(ln)
    return rows


def section_open_rows(text, names):
    rows, in_sec = [], False
    for ln in text.splitlines():
        if ln.startswith("## "):
            in_sec = ln.strip().upper() in {n.upper() for n in names}
            continue
        if in_sec and ln.startswith("- [ ]"):
            rows.append(ln)
    return rows


def section_done_rows(text, names=None):
    rows, in_sec = [], names is None
    for ln in text.splitlines():
        if ln.startswith("## "):
            in_sec = (names is None) or (ln.strip().upper() in {n.upper() for n in names})
            continue
        if in_sec and ln.startswith("- [x]"):
            rows.append(ln)
    return rows


def priority_file():
    for name in PRIORITY_NAMES:
        if (ROOT / name).exists():
            return ROOT / name
    return ROOT / PRIORITY_NAMES[0]


def all_open_rows(tasks_text, backlog_text):
    return queue_rows(tasks_text) + section_open_rows(backlog_text, ("## POOL",))


def load_lease():
    try:
        obj = json.loads(read(LEASE) or "null")
        return obj if isinstance(obj, dict) and obj.get("title_key") else None
    except Exception:
        return None


def save_lease(obj):
    write(LEASE, json.dumps(obj, ensure_ascii=False, indent=1))


def remove_row(text, row, section=None):
    lines = text.splitlines()
    in_sec = section is None
    for i, ln in enumerate(lines):
        if section is not None and ln.startswith("## "):
            in_sec = ln.strip().upper() == section.upper()
            continue
        if in_sec and ln == row:
            del lines[i]
            out = "\n".join(lines)
            if not out.endswith("\n"):
                out += "\n"
            return out, True
    return text, False


def insert_task_top(tasks_text, new_row):
    """Insert new_row at the top of the queue; idempotent by title (crash safety)."""
    tk = title_key(new_row)
    if any(title_key(r) == tk for r in queue_rows(tasks_text)):
        return tasks_text
    lines = tasks_text.splitlines()
    idx = None
    for i, ln in enumerate(lines):
        low = ln.strip().lower()
        if low.startswith("## last tick") or low.startswith("## ostatni tick"):
            break
        if ln.startswith("- ["):
            idx = i
            break
    if idx is None:
        for i, ln in enumerate(lines):
            if ln.startswith("## "):
                idx = i
                break
    if idx is None:
        idx = len(lines)
    out = lines[:idx] + [new_row, ""] + lines[idx:]
    text = "\n".join(out)
    if not text.endswith("\n"):
        text += "\n"
    return text


def lease_status(lease, tasks_text, backlog_text):
    tk = lease.get("title_key")
    for r in all_open_rows(tasks_text, backlog_text):
        if title_key(r) == tk:
            until = parse_iso(lease.get("lease_until", ""))
            if until is not None and now_utc() < until:
                return "active", r
            return "expired", r
    for r in section_done_rows(tasks_text) + section_done_rows(backlog_text, ("## POOL",)):
        if title_key(r) == tk:
            return "done", None
    return "gone", None


def reconcile_source(lease, inbox_text, pri_text):
    """Drop a stale source row left by a crash after the queue insert (title already in TASKS)."""
    src = lease.get("source")
    tk = lease.get("title_key")
    if src == "INBOX":
        for ln in inbox_text.splitlines():
            if ln.startswith("- [ ]") and title_key(ln) == tk:
                inbox_text, ok = remove_row(inbox_text, ln)
                if ok:
                    write(INBOX, inbox_text)
        return
    if src in ("DIRECTIVE", "DYREKTYWA"):
        for ln in pri_text.splitlines():
            if ln.startswith("- [ ]") and title_key(ln) == tk:
                for sec in DIRECTIVE_SECTIONS:
                    pri_text, ok = remove_row(pri_text, ln, section=sec)
                    if ok:
                        write(priority_file(), pri_text)
                        break


def emit_lease_tail(lease):
    print(f"LEASE: active until {lease['lease_until']} (TTL {TTL_MIN}m). "
          f"Heartbeat after each finished stage: OPS_DIR={ROOT} python3 {pathlib.Path(__file__).name} --heartbeat ; "
          f"after completing flip the row to [x] (lease clears automatically) or run --release")


def claim(row, source, dry, tasks_text, inbox_text, pri_text, backlog_text):
    date = now_utc().strftime("%Y-%m-%d")
    new_row = row
    source_label = "INBOX.md" if source == "INBOX" else ("PRIORITIES.md/directive" if source in ("DIRECTIVE", "DYREKTYWA") else "TASKS.md")
    if source == "INBOX":
        if "source:" not in row and "źródło:" not in row:
            new_row = f"{row} :: source: OWNER {date}"
        if not dry:
            tasks_text = insert_task_top(tasks_text, new_row)
            write(TASKS, tasks_text)
    elif source in ("DIRECTIVE", "DYREKTYWA"):
        if "source:" not in row and "źródło:" not in row:
            new_row = f"{row} :: source: STAFF {date}"
        if not dry:
            tasks_text = insert_task_top(tasks_text, new_row)
            write(TASKS, tasks_text)

    lease = {
        "title_key": title_key(row),
        "title": title_key(row)[:160],
        "row": new_row[:600],
        "source": source,
        "claimed_at": iso(now_utc()),
        "heartbeat_at": iso(now_utc()),
        "lease_until": iso(now_utc() + datetime.timedelta(minutes=TTL_MIN)),
        "resumes": 0,
    }
    if not dry:
        save_lease(lease)
        if source == "INBOX":
            inbox_text, ok_in = remove_row(inbox_text, row)
            if ok_in:
                write(INBOX, inbox_text)
        elif source in ("DIRECTIVE", "DYREKTYWA"):
            for sec in DIRECTIVE_SECTIONS:
                pri_text, ok_pri = remove_row(pri_text, row, section=sec)
                if ok_pri:
                    write(priority_file(), pri_text)
                    break

    prefix = "[DRY-RUN] " if dry else ""
    if source == "POOL":
        print(f"{prefix}TASK: {new_row}")
        print(f"Source: {pathlib.Path(BACKLOG).name} ## POOL — execute the top POOL item; "
              f"flip the row there to [x] with date + artifact when done.")
    else:
        print(f"{prefix}TASK: {new_row}")
        print(f"Source: {source_label} — execute this one task.")
    if source == "INBOX":
        print("GATE: row moved from INBOX.md to TASKS.md by the gate (do not edit INBOX.md).")
    elif source in ("DIRECTIVE", "DYREKTYWA"):
        print("GATE: directive moved from the priorities file to TASKS.md by the gate (do not edit the priorities file).")
    elif source == "TASKS":
        print("GATE: row from TASKS.md queue (no move).")
    emit_lease_tail(lease)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a+") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)

        if mode == "--heartbeat":
            lease = load_lease()
            if not lease:
                print('{"lease": "none"}')
                return 0
            lease["heartbeat_at"] = iso(now_utc())
            lease["lease_until"] = iso(now_utc() + datetime.timedelta(minutes=TTL_MIN))
            save_lease(lease)
            print(json.dumps({"lease": "renewed", "title": lease.get("title", "")[:120],
                              "lease_until": lease["lease_until"]}, ensure_ascii=False))
            return 0

        if mode == "--release":
            if LEASE.exists():
                LEASE.unlink()
                print('{"lease": "released"}')
            else:
                print('{"lease": "none"}')
            return 0

        dry = mode == "--dry-run"
        tasks_text = read(TASKS)
        inbox_text = read(INBOX)
        pri_text = read(priority_file())
        backlog_text = read(BACKLOG)

        lease = load_lease()
        if lease:
            st, row = lease_status(lease, tasks_text, backlog_text)
            if st == "active":
                if not dry:
                    reconcile_source(lease, inbox_text, pri_text)
                print(json.dumps({"wakeAgent": False, "reason": "NOOP_ACTIVE_LEASE",
                                  "lease_until": lease.get("lease_until"),
                                  "title": lease.get("title", "")[:120]}, ensure_ascii=False))
                return 0
            if st == "expired" and row:
                lease["heartbeat_at"] = iso(now_utc())
                lease["lease_until"] = iso(now_utc() + datetime.timedelta(minutes=TTL_MIN))
                lease["resumes"] = int(lease.get("resumes", 0)) + 1
                if not dry:
                    save_lease(lease)
                prefix = "[DRY-RUN] " if dry else ""
                print(f"{prefix}TASK: {row}")
                print("RESUME after lease expiry — check the checkpoint / last tick, do not repeat finished steps.")
                print(f"LEASE: resumed (resume #{lease['resumes']}), active until {lease['lease_until']} (TTL {TTL_MIN}m).")
                return 0
            if not dry:
                try:
                    LEASE.unlink()
                except FileNotFoundError:
                    pass

        inbox_open = [ln for ln in inbox_text.splitlines() if ln.startswith("- [ ]")]
        if inbox_open:
            claim(inbox_open[0], "INBOX", dry, tasks_text, inbox_text, pri_text, backlog_text)
            return 0

        dir_open = section_open_rows(pri_text, DIRECTIVE_SECTIONS)
        if dir_open:
            claim(dir_open[0], "DIRECTIVE", dry, tasks_text, inbox_text, pri_text, backlog_text)
            return 0

        q_open = queue_rows(tasks_text)
        if q_open:
            claim(q_open[0], "TASKS", dry, tasks_text, inbox_text, pri_text, backlog_text)
            return 0

        pool_open = section_open_rows(backlog_text, ("## POOL",))
        if pool_open:
            claim(pool_open[0], "POOL", dry, tasks_text, inbox_text, pri_text, backlog_text)
            return 0

        print('{"wakeAgent": false}')
        return 0


if __name__ == "__main__":
    sys.exit(main())
