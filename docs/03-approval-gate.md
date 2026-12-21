# 03 — Approval gate (pattern: `ops_task_gate.py`)

> **Update (v2):** the reference gate in [`examples/ops_task_gate.py`](../examples/ops_task_gate.py) now
> implements **atomic claim + lease** (flock, move-not-copy performed by the gate itself,
> `.gate_lease.json`, `--dry-run` / `--heartbeat` / `--release`) — see
> [`05-atomic-claim-and-leases.md`](05-atomic-claim-and-leases.md). The read-only behaviour described
> below survives as the `--dry-run` preview mode; everything else (priority order, fail-closed,
> provenance, move-not-copy) is unchanged and now enforced in code.

A working approval gate: a **read-only, fail-closed** script that emits at most one task from the
queue, so a scheduled worker only wakes up when there is a mandate. Plus the two gates that depend
on it: external publishing (draft-only) and production changes.

## 1. The gate as a pattern

Reference implementation: [`examples/ops_task_gate.py`](../examples/ops_task_gate.py). It resolves
exactly one open item, in priority order (first match wins):

| Priority | Source | Behaviour |
|---|---|---|
| 0 | owner inbox (`INBOX.md`) | first `- [ ]` → "cut this line from INBOX.md (move, not copy)…" and exit |
| 1 | directives section (`PRIORITIES.md` → `## DIRECTIVES`) | first `- [` in the section → "cut the directive from ## DIRECTIVES (MOVE, not copy)…" and exit |
| 2 | task queue (`TASKS.md`) | first `- [ ]` **before** `## Last tick` → `TASK:` |
| 3 | owner pool (`BACKLOG.md` → `## POOL`) | first `- [ ]` in `## POOL` → `TASK:` + instruction to flip it in POOL |
| — | no mandate | `{"wakeAgent": false}` (fail-closed) |

Properties worth copying:

- **Read-only** — the script only reads files and prints; it never writes.
- **Fail-closed** — no task = `{"wakeAgent": false}`; no model call without a mandate.
- **Single source of truth / top-first** — one queue file, first open item only.
- **Mandate carries provenance** — the message states the source file and the move rule.
- **Move, not copy** — the worker removes the line when it takes the task, so the gate never emits
  the same directive twice (idempotency).
- **Queue format:** `- [ ] <title> :: <context> :: <definition of done> :: <source>`; done items
  become `- [x] … :: artifact: <path>`; plus `## Last tick` and `## BLOCKERS` sections.

`scripts/test_ops_task_gate.py` covers the five decision cases (inbox wins, directive jumps the
queue, queue stops at `## Last tick`, owner pool fallback, empty queue → `wakeAgent: false`).

## 2. Publishing gate (social / mail / wiki)

- "Zero external publications (wiki, social, mail) — drafts and recommendations only; **social posts
  require owner approval**."
- Executor prompt: "Zero external publications and sends (mail/social/Discord) — drafts only."
- The social-drafts job prompt: "You create DRAFTS ONLY — **you never publish** (no `--live`, no
  `post_tweet`, no LinkedIn post). Publishing = the user approves the draft and does it on each
  channel." This was a hard rule: no post on X/LinkedIn without content approval.
- Skill wording: "Mode: draft → user approves/edits → only then `--live`".
- Delivery to the owner's private channel, never to the public timeline.
- In our setup the job lives in a separate domain profile, runs daily, and only produces drafts.

## 3. Production-change gate

- Input: find an existing issue (open and closed); if none, open a new one. Title/body in English,
  **no agent signature**; labels per taxonomy (`bug`/`enhancement` + `priority:P0–P3`,
  `status:in-progress` when starting).
- Output: a comment with the tick result + status label flip; **verify the comment with a GET by
  id** (avoid double-encoded JSON); mark the task `[x]` with the issue number.
- **Production changes** (endpoints, deploys, migrations): the issue proposing the change gets
  `status:blocked` + priority, and **waits for the owner's decision** — no production change from
  the executor lane.
- Coordination: issues labelled for implementation belong to the domain workers, not the campaign
  lanes.

## 4. Owner-decision ledger gate

- A decisions ledger (`DECISIONS.md`) with a single writer lists `## PENDING` items, each with a
  recommendation and a horizon (deadline), plus a dated journal of resolved items.
- Example entry: "RESOLVED: owner approved … on 2026-12-07" — and a note on what was executed and
  verified.

## 5. Pattern checklist for your own fleet

1. **Fail-closed gate** — no queue entry, no model call.
2. **Queue = the only source of mandate**, first entry has priority.
3. **Provenance and move rule in the gate message** — the worker knows what to cut and that it is a
   move, not a copy.
4. **Verify after write** — read the comment/issue back by id.
5. **Draft-only for external channels** — publish only after the owner approves.
6. **Production change = blocked** until the owner decides.

## 6. Known gaps

1. **No mechanical "no publish" enforcement** — no scheduler flag or tool-call guard blocked
   `--live`; protection was prompt + skill + manual publishing by the owner.
2. **No gate tests at first** — the audit found no test file for the gate; this kit adds
   `scripts/test_ops_task_gate.py`.
3. **Drift risk across copies** — the gate lived in three script directories; an unsynchronised
   copy once broke task supply. Today `validate_cron_governance.py` compares sha256.
4. **Owner identity = channel** (inbox file / chat / desktop), without cryptographic signature —
   no mechanism for "who approved" beyond the ledger.
5. **No hard SLA on decisions** — the ledger has horizons and a STALE flag, but the audit enforces
   them in prose, not the gate.
