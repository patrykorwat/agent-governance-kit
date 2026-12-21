#!/usr/bin/env python3
"""Runtime observability: run outcomes + overlap detection from executions.db.

Read-only. Classifies every execution of a job over the last N days:

  SUCCESS                  completed and did real work (duration >= NOOP_SECONDS)
  NOOP_SILENT              completed in < NOOP_SECONDS (gate said wakeAgent:false / silent skip)
  STALE_RESULT_DISCARDED   failed with "Fire claim ownership lost" (a second instance overlapped)
  TIMEOUT                  failed with a timeout-like error
  FAILED                   any other failed run
  RUNNING                  no finished_at yet
  OTHER                    any other status

Also reports OVERLAPS: pairs of runs of the same job whose intervals overlap — the
empirical single-flight check. High NOOP share while directives are open is a gate
signal, not a reason to cut task supply.

Usage:
  python3 cron_run_metrics.py --db ~/.hermes/cron/executions.db --days 7
  python3 cron_run_metrics.py --db executions.db --jobs jobs.json --json out.json --text out.txt
"""
import argparse
import datetime
import json
import pathlib
import sqlite3
import sys
from collections import defaultdict

NOOP_SECONDS = 5.0


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def classify(status, started, finished, error):
    if status == "running" or (status not in ("completed", "failed") and started and not finished):
        return "RUNNING"
    dur = (finished - started).total_seconds() if (started and finished) else None
    if status == "completed":
        if dur is not None and dur < NOOP_SECONDS:
            return "NOOP_SILENT"
        return "SUCCESS"
    if status == "failed":
        e = (error or "").lower()
        if "fire claim" in e:
            return "STALE_RESULT_DISCARDED"
        if "timeout" in e or "timed out" in e:
            return "TIMEOUT"
        return "FAILED"
    return "OTHER"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cron runtime metrics: outcomes, durations, overlaps")
    ap.add_argument("--db", required=True)
    ap.add_argument("--jobs", help="jobs.json map to resolve names (optional)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", dest="json_out")
    ap.add_argument("--text", dest="text_out")
    args = ap.parse_args(argv)

    db = pathlib.Path(args.db)
    if not db.exists():
        print(f"ERROR: executions db not found: {db}")
        return 2
    names = {}
    if args.jobs:
        try:
            data = json.loads(pathlib.Path(args.jobs).read_text(encoding="utf-8"))
            arr = data.get("jobs", []) if isinstance(data, dict) else data
            names = {j.get("id"): j.get("name") for j in arr}
        except Exception:
            names = {}
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%S")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        "select job_id, status, started_at, finished_at, error from executions "
        "where started_at >= ? order by started_at", (since,)).fetchall()
    con.close()

    stats = defaultdict(lambda: {"runs": 0, "outcomes": defaultdict(int), "durations": []})
    intervals = defaultdict(list)
    for jid, status, sa, fa, err in rows:
        st = parse_ts(sa)
        fi = parse_ts(fa)
        outcome = classify(status, st, fi, err)
        s = stats[jid]
        s["runs"] += 1
        s["outcomes"][outcome] += 1
        if st and fi:
            s["durations"].append((fi - st).total_seconds())
        if st:
            intervals[jid].append((st, fi))

    report = {"days": args.days, "db": str(db), "jobs": {}}
    lines = [f"CRON RUN METRICS — last {args.days} days (read-only)", f"db: {db}", ""]
    lines.append(f"{'job':34} {'runs':>5} {'succ':>5} {'noop':>5} {'fail':>5} {'stale':>5} {'p90 s':>7} {'max s':>7} {'ovlp':>5}")
    for jid, s in sorted(stats.items(), key=lambda kv: -kv[1]["runs"]):
        oc = s["outcomes"]
        durs = sorted(s["durations"])
        p90 = durs[min(len(durs) - 1, int(len(durs) * 0.9))] if durs else None
        mx = max(durs) if durs else None
        ivs = sorted([(a, b or datetime.datetime.now(datetime.timezone.utc)) for a, b in intervals[jid] if a])
        overlaps = 0
        for i, (a1, b1) in enumerate(ivs):
            for a2, _b2 in ivs[i + 1:]:
                if a2 < b1:
                    overlaps += 1
                else:
                    break
        name = (names.get(jid) or jid)
        lines.append(f"{name[:34]:34} {s['runs']:5} {oc.get('SUCCESS', 0):5} {oc.get('NOOP_SILENT', 0):5} "
                     f"{oc.get('FAILED', 0):5} {oc.get('STALE_RESULT_DISCARDED', 0):5} "
                     f"{(f'{p90:.0f}' if p90 is not None else '-'):>7} {(f'{mx:.0f}' if mx is not None else '-'):>7} {overlaps:5}")
        report["jobs"][jid] = {
            "name": name, "runs": s["runs"], "outcomes": dict(oc),
            "p50_seconds": (durs[len(durs) // 2] if durs else None), "p90_seconds": p90, "max_seconds": mx,
            "overlaps": overlaps,
        }
    if not stats:
        lines.append("(no executions in the window)")
    lines.append("")
    tot_ov = sum(v["overlaps"] for v in report["jobs"].values())
    lines.append(f"OVERLAPS (same job, two instances at once): {tot_ov}")
    text = "\n".join(lines)
    print(text)
    if args.text_out:
        pathlib.Path(args.text_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.text_out).write_text(text + "\n")
    if args.json_out:
        pathlib.Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
