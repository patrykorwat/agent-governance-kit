# 08 — Runtime observability (outcomes, overlaps, NOOP share)

A prompt contract checks what the agent *says*; the execution database shows what it *did*.
Hermes keeps one row per run in `cron/executions.db` (`job_id, status, started_at, finished_at,
error`). `scripts/cron_run_metrics.py` reads it **read-only** and normalises the results.

## Outcome vocabulary

| Outcome | Rule in `cron_run_metrics.py` | Meaning |
|---|---|---|
| `SUCCESS` | `completed`, duration ≥ `NOOP_SECONDS` (5 s) | did real work |
| `NOOP_SILENT` | `completed`, duration < 5 s | gate said `wakeAgent:false` / silent skip |
| `STALE_RESULT_DISCARDED` | `failed`, error contains "Fire claim" | a second instance overlapped and lost ownership |
| `TIMEOUT` | `failed`, error contains "timeout"/"timed out" | exceeded the run budget |
| `FAILED` | any other `failed` | execution error |
| `RUNNING` | still running | in flight |
| `OTHER` | anything else | review |

The same vocabulary is what a worker should print in its final line, so text outputs and the DB
can be reconciled.

## Overlaps

For every job the script sorts the intervals and counts pairs where the next run started before the
previous one finished — the empirical single-flight check. A non-zero count is the signal that
prompt-level "do not run twice" rules are not enough (that is why the gate carries a lease).

## NOOP share — how to read it

A high `NOOP_SILENT` share is not automatically a problem: with an empty queue, a sleeping worker
is the *desired* state. Read it together with the queue:

- **queue empty + high NOOP** → normal (the supply is genuinely zero);
- **open directives/queue rows + high NOOP** → inspect the gate (lease stuck? `--dry-run` shows the
  would-be task) before touching task supply. Do not "fix" it by increasing the number of
  directives per run.

## Usage

```
python3 scripts/cron_run_metrics.py --db ~/.hermes/cron/executions.db --days 7 \
    --jobs ~/.hermes/cron/jobs.json --json out.json --text out.txt
```

Output columns: runs, success, noop, failed, stale, p90/max duration (seconds), overlaps.

## Known gaps

- Classification thresholds (5 s noop) are heuristics — adjust to your runtime or pass a different
  value in your own copy.
- The DB schema is read as `job_id, status, started_at, finished_at, error`; other columns are
  ignored, missing table → script exits 2 with a clear error.
- Metrics tell you *that* work happened, not *whether it was valuable* — pair with outcome counters
  in the audit ledger (conversions, publications, releases), not with closed ticks.
