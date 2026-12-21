# 05 — Atomic claim and leases (why a read-only gate is not enough)

A gate that only *prints* a task and asks the worker to cut the line is fine for a single worker.
It does not stop a second instance from starting while the first one is still working: the
scheduler may overlap two runs of the same job, both instances read the same queue, both emit the
same task.

That is not hypothetical. On a production fleet a 30-minute executor job had two instances running
at once (09:30–10:45 and 10:21–10:45); the second one was later discarded with
"Fire claim ownership lost". One wasted run is cheap; a duplicated external write is not.

## What v2 changes

`examples/ops_task_gate.py` (reference implementation) is now the **only writer of the hand-off**:

1. It takes an exclusive `flock` on `.gate.lock`.
2. It selects the task in the unchanged priority order: INBOX → directives → queue → pool.
3. It **moves** the selected INBOX/directive line to the top of `TASKS.md` itself
   (cut-and-paste, never a copy; idempotent by title).
4. It records a **lease** in `.gate_lease.json`:

   ```json
   {
     "title_key": "…first part before ' :: '…",
     "row": "- [ ] …",
     "source": "INBOX | DIRECTIVE | TASKS | POOL",
     "claimed_at": "2026-12-21T21:55:00Z",
     "heartbeat_at": "2026-12-21T21:55:00Z",
     "lease_until": "2026-12-21T23:25:00Z",
     "resumes": 0
   }
   ```

5. While the lease is active, every other instance gets
   `{"wakeAgent": false, "reason": "NOOP_ACTIVE_LEASE"}` — a cheap silent tick, no model call.

### Lease lifecycle

| Situation | What the gate does |
|---|---|
| lease active, leased row still `- [ ]` | `NOOP_ACTIVE_LEASE` (single-flight) |
| lease expired, row still `- [ ]` | re-emits the **same** row, `resumes += 1`, prints `RESUME` — work continues from the checkpoint, no duplicate row |
| leased row flipped to `[x]` | lease cleared, next task selected in the same run |
| lease file corrupt / torn | ignored and rebuilt on the next claim |
| `--dry-run` | preview only: no writes, no lease (safe for auditors/diagnostics) |
| `--heartbeat` | extends `lease_until` (call after every finished stage) |
| `--release` | drops the lease explicitly (optional: `[x]` clears it too) |

TTL is `OPS_LEASE_TTL_MIN` (default 90 minutes). A worker that runs longer must call `--heartbeat`
between stages; a crashed worker leaves an expired lease, and the next tick resumes instead of
duplicating.

### Crash ordering

Writes happen in this order: `TASKS.md` → lease → remove the source row. Each step is
crash-tolerant:

- crash after the TASKS write, before the lease → next run re-claims the still-present source
  directive, the queue insert is deduplicated by title, the task runs once;
- crash after the lease, before source cleanup → next run sees an active lease and silently
  removes the stale source row (`reconcile_source`), still `NOOP_ACTIVE_LEASE`.

Atomic file writes use a temp file + `os.replace`.

## Modes

```
python3 ops_task_gate.py                  # claim (or NOOP / wakeAgent:false)
python3 ops_task_gate.py --dry-run        # preview, zero writes
python3 ops_task_gate.py --heartbeat      # extend the lease
python3 ops_task_gate.py --release        # drop the lease
```

## What is enforced vs known gaps

**Enforced (code + tests):** single-flight on the gate; move-not-copy; crash idempotency; lease
expiry resume; silent no-op with a valid `wakeAgent:false` payload.

**Gaps:**
- The gate is advisory to the scheduler: a worker that ignores the lease or runs without the gate
  is not blocked by the OS. Pair it with a worker prompt rule ("`NOOP_ACTIVE_LEASE` → stop") and,
  if the platform allows, a scheduler-level single-flight.
- `--heartbeat` is cooperative. Without heartbeats a long task is resumed after TTL even if the
  first instance is still alive; the resume path checks the checkpoint/artifact first.
- TTL is a parameter, not a universal constant — pick it from measured p99 run duration (×2).

## Tests

`scripts/test_ops_task_gate.py` (12 cases: selection, move, lease, noop, dry-run, resume, corrupt
lease, stale source) and `scripts/test_ops_task_gate_concurrency.py` (8 simultaneous gates → exactly
one claim; crash windows; strict FIFO). Run:

```
python3 -m pytest scripts/test_ops_task_gate.py scripts/test_ops_task_gate_concurrency.py -v -p no:cacheprovider
```
