# 10 — Atomic, versioned ledger writes (single-writer is not enough)

A single-writer convention says *who* may write a ledger. It says nothing about *how* the write
happens: a process killed mid-write, two editors on the same weekend, or a write to the wrong
substring can leave a large markdown document torn or unrecoverable. The same review that asked
for a strategy curator also asked for a versioned, atomic write process for the strategy file
(lock, temp file, validation, atomic replace, backup, rollback, revision registry).

## Tool

[`scripts/ledger_write.py`](../scripts/ledger_write.py) — stdlib only.

```
python3 scripts/ledger_write.py write --path ledgers/STRATEGY.md --content-file /tmp/new.md \
    --registry state/ledger-registry.jsonl --backup-dir state/backups \
    --actor curator --reason "weekly revision" --revision v1.4

python3 scripts/ledger_write.py verify  --path ledgers/STRATEGY.md --registry state/ledger-registry.jsonl
python3 scripts/ledger_write.py history --path ledgers/STRATEGY.md --registry state/ledger-registry.jsonl
python3 scripts/ledger_write.py restore --path ledgers/STRATEGY.md --to v1.3 \
    --registry state/ledger-registry.jsonl --backup-dir state/backups --actor owner --reason rollback
```

### What `write` guarantees

1. **Exclusive lock** on `<path>.lock` (`flock`) — concurrent writers serialize; no interleaved writes.
2. **Validation before touching the file** — non-empty (unless `--allow-empty`), valid UTF-8,
   optional `--max-bytes` cap; on failure exit 1 and the target file is untouched.
3. **Atomic replace** — content is written to a temp file in the **same directory**, fsynced, then
   `os.replace`d. A crash leaves either the old file or the new file, never a half-written one.
4. **Backup of the previous content** in `--backup-dir` (`<name>.<timestamp>.<sha8>.bak`).
5. **Revision event** appended to a JSONL registry:

   ```json
   {"timestamp":"…Z","actor":"curator","action":"write","path":"ledgers/STRATEGY.md",
    "revision":"v1.4","reason":"weekly revision","sha256_before":"sha256:…","sha256_after":"sha256:…",
    "bytes_before":12345,"bytes_after":12401,"backup":"state/backups/STRATEGY.md.20261221T220000Z.ab12cd34.bak"}
   ```

### Verify / restore / rollback

- `verify` fails when the current file hash differs from the last registered `sha256_after` — i.e.
  somebody edited the ledger outside the tool (tamper or drift).
- `restore --to <sha256|revision>` finds a backup whose content hash matches the target, writes it
  atomically and appends a `restore` event. Unknown hash = exit 1, no changes.

## Reproducibility (idempotent curator runs)

Pair this tool with an input-hash in the curator ledger: hash the inputs (strategy + ledgers) into
the revision note; on the next run, if the inputs hash is unchanged and no new triggers exist, the
curator does **nothing** (no new revision, no new proposals). A rerun on the same inputs must be a
no-op; only new evidence produces a new revision. A trigger queue with `event_id`s that are
recorded as handled (and ignored when they reappear) prevents the curator → staff → curator loop.

## Durability details (rev. 2)

- **Backup before replace** (previous content copied to `--backup-dir` before `os.replace`).
- **Directory fsync** after `os.replace` (`fsync(dir_fd)`) so the rename is durable.
- **Optimistic concurrency**: `--expected-sha256 <sha256:…>` refuses the write when the current file
  hash differs — protects against a write prepared from a stale read (flock only serializes cooperating
  writers; it cannot stop a process that writes the file outside the tool).
- **Crash points (fault injection for tests)**: `LEDGER_WRITE_FAILPOINT=after_tmp_fsync | after_backup |
  after_replace | before_registry | after_registry` (process exits 70 at that point).

| Crash point | File | Registry | `verify` | Recovery |
|---|---|---|---|---|
| `after_tmp_fsync` | old | old | PASS | leftover temp ignored; next write fine |
| `after_backup` | old | old | PASS | orphan backup harmless |
| `after_replace` / `before_registry` | new | old | **FAIL** | `recover` restores the last registered state from backup (or `--adopt` registers the new state) |
| `after_registry` | new | new | PASS | fully consistent |

- **`recover`**: if the current file hash ≠ last registered `sha256_after`, restores the last
  registered state from a matching backup and appends a `recover` event; `--adopt` instead records the
  current file as the new state (with a reason) when the file is the intended one.
- **Torn registry line**: `verify` fails when any JSONL line cannot be parsed.
- **Transaction gap**: file and registry are two resources; the tool cannot make them one atomic
  transaction — the crash table above is the contract (verify detects the gap, recover closes it).

## Enforcement boundary

**Enforced:** atomic writes, validation, locks, backups, directory fsync, revision registry,
hash verify, restore, crash recovery via `recover`.
**Not enforced:** that the agent uses the tool at all. A process with filesystem write access can
still edit the file directly — close that with OS permissions/containers if you need hard
isolation. The same honest boundary is described in `06-agent-capability-contracts.md`.

## Tests

`scripts/test_governance_validation.py` (see `test_ledger_write_*`): write → verify → history,
restore to previous revision and verify, validation failure leaves file untouched, concurrent
writers serialize without corruption.
