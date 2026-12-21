#!/usr/bin/env python3
"""Cron change registry: locked JSONL event log + snapshots + drift verification.

Why: a markdown change log maintained by several agents is discipline, not a check.
This registry is written through ONE locked function (`log`) and verified against
per-job hashes (`verify`): any change to a jobs.json that has no matching event is
reported as an unlogged change (FAIL).

Profiles are passed as `profile=path/to/jobs.json` (repeatable) or via --profiles-file.

Commands:
  snapshot  write the baseline snapshot and append an "snapshot" event
  log       record one change (before_id/after hash computed for you) + refresh snapshot
  verify    compare current jobs files with the snapshot; fail on unlogged changes
  events    print the registry (optionally --actor / --job-id filters)

Registry entry (one JSON per line):
  {"timestamp","profile","job_id","actor","action","reason","approval_ref","before_hash","after_hash"}
Actions: create, edit, prompt_update, schedule_update, pause, resume, remove, other.

Exit 0 ok, 1 failure.

Examples:
  python3 cron_registry.py snapshot --registry reg.jsonl --snapshots snap.json --profiles "default=jobs.json"
  python3 cron_registry.py log --registry reg.jsonl --snapshots snap.json --profiles "default=jobs.json" \\
      --profile default --job-id aaa --actor staff --action schedule_update --reason "owner approved" --approval-ref D-12
  python3 cron_registry.py verify --registry reg.jsonl --snapshots snap.json --profiles "default=jobs.json"
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import pathlib
import sys

REQUIRED_EVENT_FIELDS = ("timestamp", "profile", "job_id", "actor", "action", "reason", "after_hash")
ACTIONS = {"create", "edit", "prompt_update", "schedule_update", "pause", "resume", "remove", "snapshot", "other"}


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


STABLE_FIELDS = (
    "id", "name", "prompt", "skills", "skill", "model", "provider", "base_url",
    "script", "no_agent", "monitor_script", "monitor_url", "context_from",
    "schedule", "enabled", "paused_at", "paused_reason", "deliver", "origin",
    "enabled_toolsets", "workdir", "timezone",
)


def stable_job(job):
    """Config identity of a job: excludes scheduler-updated runtime fields
    (next_run_at, last_run_at, last_status, failure_streak, last_dispatch, fire_claim, ...)."""
    out = {k: job.get(k) for k in STABLE_FIELDS if k in job}
    if isinstance(job.get("repeat"), dict):
        out["repeat_times"] = job["repeat"].get("times")
    return out


def job_hash(job):
    return "sha256:" + hashlib.sha256(
        json.dumps(stable_job(job), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def parse_profiles(specs):
    out = {}
    for s in specs or []:
        if "=" not in s:
            raise SystemExit(f"bad --profiles entry (want profile=path): {s}")
        name, path = s.split("=", 1)
        out[name] = path
    return out


def load_jobs_map(profiles):
    """Return {profile: {job_id: hash}} and {profile: {job_id: job}}."""
    hashes, jobs = {}, {}
    for profile, path in profiles.items():
        p = pathlib.Path(path)
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        arr = data.get("jobs", []) if isinstance(data, dict) else data
        hashes[profile] = {j.get("id"): job_hash(j) for j in arr}
        jobs[profile] = {j.get("id"): j for j in arr}
    return hashes, jobs


def load_snapshots(path):
    p = pathlib.Path(path)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"profiles": {}, "updated_at": None}


def save_json(path, obj):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    import os
    os.replace(tmp, p)


class RegistryLock:
    def __init__(self, registry_path):
        self.path = pathlib.Path(registry_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = pathlib.Path(str(self.path) + ".lock")

    def __enter__(self):
        self._f = open(self.lock, "a+")
        fcntl.flock(self._f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self._f, fcntl.LOCK_UN)
        self._f.close()

    def append(self, event):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


def read_events(registry_path):
    p = pathlib.Path(registry_path)
    if not p.exists():
        return []
    events = []
    for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except Exception as exc:
            events.append({"_parse_error": str(exc), "_line": i})
    return events


def cmd_snapshot(args):
    profiles = parse_profiles(args.profiles)
    hashes, _ = load_jobs_map(profiles)
    snap = {"profiles": {p: {"file": str(pathlib.Path(profiles[p]).resolve()), "jobs": hashes.get(p, {})}
                         for p in profiles}, "updated_at": now_iso()}
    reg = RegistryLock(args.registry)
    with reg:
        save_json(args.snapshots, snap)
        reg.append({
            "timestamp": now_iso(), "profile": "all", "job_id": "*", "actor": args.actor, "action": "snapshot",
            "reason": args.reason, "approval_ref": args.approval_ref or "",
            "before_hash": "", "after_hash": "sha256:" + hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
        })
    print(f"SNAPSHOT: {sum(len(v) for v in hashes.values())} jobs across {len(hashes)} profiles -> {args.snapshots}")


def cmd_log(args):
    profiles = parse_profiles(args.profiles)
    if args.profile not in profiles:
        raise SystemExit(f"profile `{args.profile}` not in {list(profiles)}")
    hashes, jobs = load_jobs_map(profiles)
    snap = load_snapshots(args.snapshots)
    before = ((snap.get("profiles", {}).get(args.profile) or {}).get("jobs") or {}).get(args.job_id)
    after = hashes[args.profile].get(args.job_id)
    if args.action == "remove" and after is not None:
        raise SystemExit(f"action=remove but job {args.job_id} is still present in {args.profile}")
    event = {
        "timestamp": now_iso(), "profile": args.profile, "job_id": args.job_id, "actor": args.actor,
        "action": args.action, "reason": args.reason, "approval_ref": args.approval_ref or "",
        "before_hash": before or "", "after_hash": after or "",
    }
    reg = RegistryLock(args.registry)
    with reg:
        reg.append(event)
        snap.setdefault("profiles", {})[args.profile] = {
            "file": str(pathlib.Path(profiles[args.profile]).resolve()),
            "jobs": hashes[args.profile],
        }
        snap["updated_at"] = now_iso()
        save_json(args.snapshots, snap)
    print(f"LOGGED: {args.action} {args.profile}/{args.job_id} by {args.actor} "
          f"(before={str(before)[:22]} after={str(after)[:22]})")


def cmd_verify(args):
    profiles = parse_profiles(args.profiles)
    hashes, _ = load_jobs_map(profiles)
    snap = load_snapshots(args.snapshots)
    events = read_events(args.registry)
    problems = []

    for i, ev in enumerate(events, 1):
        if "_parse_error" in ev:
            problems.append(f"event line {ev.get('_line', i)}: invalid JSON: {ev['_parse_error']}")
            continue
        for f in REQUIRED_EVENT_FIELDS:
            if f not in ev or (f != "after_hash" and not str(ev.get(f, "")).strip()):
                problems.append(f"event line {i}: missing/empty field `{f}`")
        if ev.get("action") not in ACTIONS:
            problems.append(f"event line {i}: unknown action {ev.get('action')!r}")

    def matching(after_hash, profile, jid, action=None):
        for ev in events:
            if "_parse_error" in ev:
                continue
            if ev.get("profile") == profile and ev.get("job_id") == jid:
                if action and ev.get("action") == action:
                    return ev
                if after_hash and ev.get("after_hash") == after_hash:
                    return ev
        return None

    lines = []
    for profile in profiles:
        snap_jobs = (snap.get("profiles", {}).get(profile) or {}).get("jobs") or {}
        cur = hashes.get(profile, {})
        if not snap.get("profiles", {}).get(profile):
            problems.append(f"profile `{profile}`: no snapshot — run `snapshot` first")
            lines.append(f"[FAIL] {profile}: no snapshot")
            continue
        prof_ok = True
        for jid, h in cur.items():
            if snap_jobs.get(jid) == h:
                continue
            if jid not in snap_jobs:
                if not matching(h, profile, jid, action="create") and not matching(h, profile, jid):
                    problems.append(f"{profile}/{jid}: new job with no create event in the registry")
                    prof_ok = False
            else:
                if not matching(h, profile, jid):
                    problems.append(f"{profile}/{jid}: changed without a registry event "
                                    f"(snapshot {snap_jobs[jid][:18]}… -> current {h[:18]}…)")
                    prof_ok = False
        for jid, h in snap_jobs.items():
            if jid in cur:
                continue
            if not matching(None, profile, jid, action="remove"):
                problems.append(f"{profile}/{jid}: removed without a remove event in the registry")
                prof_ok = False
        lines.append(f"[{'PASS' if prof_ok else 'FAIL'}] {profile}: {len(cur)} jobs, "
                     f"{sum(1 for j in cur if snap_jobs.get(j) == cur[j])} unchanged vs snapshot")
    ok = not problems
    out = ["CRON REGISTRY VERIFY — unlogged config changes (agent-governance kit)", ""]
    out += lines
    out.append("")
    out.append(f"registry: {args.registry} ({len(events)} events); snapshots: {args.snapshots} "
               f"(updated {snap.get('updated_at')})")
    for p in problems:
        out.append(f"  FAIL: {p}")
    out.append("")
    out.append("RESULT: " + ("PASS — every current job is covered by the snapshot/registry" if ok else "FAIL — unlogged changes found"))
    report = "\n".join(out)
    print(report)
    if args.text_out:
        pathlib.Path(args.text_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.text_out).write_text(report + "\n")
    if args.json_out:
        pathlib.Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_out).write_text(json.dumps({"ok": ok, "events": len(events), "problems": problems},
                                                         ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_events(args):
    events = read_events(args.registry)
    for ev in events:
        if "_parse_error" in ev:
            print(f"PARSE_ERROR line {ev.get('_line')}: {ev['_parse_error']}")
            continue
        if args.actor and ev.get("actor") != args.actor:
            continue
        if args.job_id and ev.get("job_id") != args.job_id:
            continue
        print(f"{ev.get('timestamp')} {ev.get('action'):>14} {ev.get('profile')}/{ev.get('job_id')} "
              f"by {ev.get('actor')} — {str(ev.get('reason'))[:100]}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cron change registry: snapshot / log / verify")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("snapshot", "log", "verify"):
        sp = sub.add_parser(name)
        sp.add_argument("--registry", required=True)
        sp.add_argument("--snapshots", required=True)
        sp.add_argument("--profiles", action="append", default=[], help="profile=path/to/jobs.json (repeatable)")
        if name == "snapshot":
            sp.add_argument("--actor", default="owner")
            sp.add_argument("--reason", default="baseline snapshot")
            sp.add_argument("--approval-ref", default="")
        if name == "log":
            sp.add_argument("--profile", required=True)
            sp.add_argument("--job-id", required=True)
            sp.add_argument("--actor", required=True)
            sp.add_argument("--action", required=True, choices=sorted(ACTIONS - {"snapshot"}))
            sp.add_argument("--reason", required=True)
            sp.add_argument("--approval-ref", default="")
        if name == "verify":
            sp.add_argument("--text", dest="text_out")
            sp.add_argument("--json", dest="json_out")

    ev = sub.add_parser("events")
    ev.add_argument("--registry", required=True)
    ev.add_argument("--actor")
    ev.add_argument("--job-id")

    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        return cmd_snapshot(args) or 0
    if args.cmd == "log":
        return cmd_log(args) or 0
    if args.cmd == "verify":
        return cmd_verify(args)
    if args.cmd == "events":
        return cmd_events(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
