# 01 — Cron guardrails (LOG, CAP, no recursion, protected jobs, backups)

The rules below are the ones we run for scheduled agent jobs. Each rule states how it is checked
today and whether enforcement is mechanical or only procedural. Measured 2026-12-20/21.

## 1. Seven hard guardrails (campaign jobs)

1. **LOG** — every change (create/edit/remove/pause) is appended to the cron registry:
   `date | actor | action | job | why`. No entry = violation.
   Since v2 the machine-checkable part is enforced: changes go through `cron_registry.py log`
   (locked JSONL) and `cron_registry.py verify` fails on any unlogged change — see
   [`09-cron-change-registry.md`](09-cron-change-registry.md).
2. **CAP** — at most **12** active campaign jobs. Above the cap requires an owner decision; never
   create silently.
3. **No recursion** — a new job has no right to create jobs. Chains of "job that creates a job"
   only with explicit owner approval.
4. **Protected jobs** — removing or pausing the core jobs (`staff`, `executor`, `research`) or the
   gate script or scheduler **requires owner approval**. Do not delete yourself or your own
   guardrails.
5. **Do not touch production** — domain jobs are left alone while `failure_streak < 3`.
6. **Backup** — before editing the jobs file outside the CLI, copy it to a scratch directory.
7. **Single-writer** — job management must not break the single-writer rule (each job/ledger has one
   writer).

Scope: the staff lane manages **campaign jobs**. Changes to domain or protected jobs are proposals
only; the owner or the audit lane applies them. CLIs often manage only the default profile —
jobs in other profiles are reachable only by editing their `jobs.json` with a backup first.

## 2. Ephemeral helper jobs

Short-lived jobs created by an executor lane:

- **LOG** — registry entry linking the job to a task in the queue.
- **Explicit death** — the prompt **must** include a termination condition and a self-removal
  instruction ("when [condition] → mark the task done, write a tick entry, remove this job").
- **Max 2** helper jobs at a time.
- **Own jobs only** — never edit or delete someone else's job; deleting your own helper is desired.
- **No recursion** — a helper job never creates jobs.
- **Cap** — helper jobs count toward the cap of 12 active campaign jobs.

## 3. Who enforces it

- **Audit lane** (daily): 5-point checklist — LOG, CAP ≤ 12, recursion, protected jobs (no owner
  approval on record), helper jobs (explicit death, max 2, expired = pause + flag). It may pause a
  job that violates the guardrails and flag it in the alarm section.
- **Owner**: decisions and protected jobs.
- **Registry**: audit writes domain changes and repairs; staff/executor lanes append their own
  campaign changes; the owner writes decisions.

## 4. Two operational lessons

1. **Gate drift** — the canonical gate script was not synchronised with the copies served to the
   scheduler, so directives stopped waking the executor (seed-deadlock). Fix: sync 1:1 all copies.
   Lesson: whenever you replace the gate, update **every** script directory and compare sha256
   (`validate_cron_governance.py` does this).
2. **Seed-deadlock** — a directive written as `- **[13.12] …` (bold) was invisible to a gate that
   parses only `- [`. Workaround: emergency seed by the audit lane. Lesson: queue entries always
   start with `- [` (or whatever your gate parses), never decorated variants.

## 5. Measured state (2026-12-20/21)

- **Active campaign jobs: 6 / 12** across the default profile and one lane profile.
- **Utility job outside the cap:** one hardware-scout job — defined as utility, not counted.
- **Protected jobs** present and enabled: 3/3; gate present in **3 script directories** with the
  same sha256.
- **Backups** exist for the day's edits in the scratch directory (four files), satisfying rule 6 for
  those changes.

## 6. Known gaps

1. **No automatic validator for the change log** — the audit reads it by hand; no script diffs
   `jobs.json` against the registry yet.
2. **CAP counted by hand** — campaign jobs can live in more than one profile; the validator reads
   all configured files, but nothing prevents a profile from being left out of the config.
3. **No recursion and the protected list** are prompt/validator rules; there is no per-job flag in
   the scheduler that enforces them.
4. **Backups** are a rule without retention policy or enforcement.
5. **Helper jobs "max 2"** has no counter in the job data (no separate field/type).
