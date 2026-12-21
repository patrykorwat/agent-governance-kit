#!/usr/bin/env python3
"""Atomic, versioned writes for single-writer ledgers (agent-governance kit).

A prompt rule ("only agent X writes file Y") does not protect against a torn write:
a killed process or a half-written temp file can corrupt a large markdown ledger.
This tool makes the write itself atomic and auditable:

  1. exclusive flock on `<path>.lock`
  2. validate the new content (non-empty unless --allow-empty, valid UTF-8, size cap)
  3. write temp file in the SAME directory, fsync, os.replace (atomic on POSIX)
  4. back up the previous content to transport dir (name: <file>.<ts>.<sha8>.bak)
  5. append a revision event to a JSONL registry: actor, reason, revision,
     sha256_before, sha256_after, bytes, backup path

Commands:
  write    replace a ledger with the given content (from --content-file or stdin)
  restore  put back a previous state selected by sha256 (or revision id)
  verify   current file sha256 must equal the last recorded after_hash
  history  list revision events for a path
  recover  reconcile file vs registry after a crash (restore last registered state or --adopt current)

Write safety options:
  --expected-sha256 SHA   optimistic concurrency: refuse when the current file hash differs
  LEDGER_WRITE_FAILPOINT=after_tmp_fsync|after_backup|after_replace|before_registry|after_registry
                          fault injection for crash tests (process exits 70 at that point)

Exit 0 on success, 1 on failure.

Usage:
  python3 ledger_write.py write --path notes/PLAN.md --content-file new.md \
      --registry state/ledger-registry.jsonl --backup-dir state/backups \
      --actor watch --reason "weekly update" [--revision v1.3]
  python3 ledger_write.py restore --path notes/PLAN.md --to r1 \
      --registry state/ledger-registry.jsonl --backup-dir state/backups --actor owner --reason rollback
  python3 ledger_write.py verify --path notes/PLAN.md --registry state/ledger-registry.jsonl
  python3 ledger_write.py history --path notes/PLAN.md --registry state/ledger-registry.jsonl
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import sys

REGISTRY_FIELDS = ("timestamp", "actor", "action", "path", "sha256_before", "sha256_after", "revision")


class FileLock:
    def __init__(self, path):
        self.lock_path = pathlib.Path(str(path) + ".lock")

    def __enter__(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.lock_path, "a+")
        fcntl.flock(self._f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self._f, fcntl.LOCK_UN)
        self._f.close()


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(b):
    return "sha256:" + hashlib.sha256(b).hexdigest()


def read_bytes(p):
    try:
        return pathlib.Path(p).read_bytes()
    except FileNotFoundError:
        return None


def read_registry(path):
    p = pathlib.Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:
                out.append({"_parse_error": line[:80]})
    return out


def append_event(registry, event):
    p = pathlib.Path(registry)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


def events_for(registry, path):
    target = str(pathlib.Path(path))
    return [e for e in read_registry(registry) if e.get("path") == target]


def validate_content(data, allow_empty=False, max_bytes=None):
    if data is None:
        return "no content (use --content-file or stdin)"
    if len(data) == 0 and not allow_empty:
        return "refusing to write empty content (use --allow-empty)"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return f"content is not valid UTF-8: {exc}"
    if max_bytes and len(data) > max_bytes:
        return f"content too large: {len(data)} > {max_bytes} bytes"
    return None


def fsync_dir(path):
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def failpoint(name):
    if os.environ.get("LEDGER_WRITE_FAILPOINT") == name:
        sys.stderr.write(f"FAILPOINT {name}\n")
        os._exit(70)


def atomic_write(path, data):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    failpoint("after_tmp_fsync")
    os.replace(tmp, path)
    fsync_dir(path.parent)


def backup_previous(path, backup_dir, old_bytes):
    if old_bytes is None or backup_dir is None:
        return None
    bd = pathlib.Path(backup_dir)
    bd.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    h8 = hashlib.sha256(old_bytes).hexdigest()[:8]
    dst = bd / f"{pathlib.Path(path).name}.{ts}.{h8}.bak"
    dst.write_bytes(old_bytes)
    return str(dst)


def next_revision(registry, path, explicit=None):
    if explicit:
        return explicit
    n = len([e for e in events_for(registry, path) if e.get("action") == "write"])
    return f"r{n + 1}"


def cmd_write(args):
    path = pathlib.Path(args.path)
    if args.content_file:
        data = pathlib.Path(args.content_file).read_bytes()
    else:
        data = sys.stdin.buffer.read()
    with FileLock(path):
        err = validate_content(data, allow_empty=args.allow_empty, max_bytes=args.max_bytes)
        if err:
            print(f"ERROR: {err}")
            return 1
        old = read_bytes(path)
        expected = getattr(args, "expected_sha256", None)
        if expected:
            cur_hash = sha256_bytes(old) if old is not None else ""
            if cur_hash != expected:
                print(f"ERROR: expected sha {expected[:22]} but current file is {cur_hash[:22] or 'missing'}")
                return 1
        backup = backup_previous(path, args.backup_dir, old)
        failpoint("after_backup")
        atomic_write(path, data)
        failpoint("after_replace")
        rev = next_revision(args.registry, path, args.revision)
        failpoint("before_registry")
        append_event(args.registry, {
            "timestamp": now_iso(), "actor": args.actor, "action": "write", "path": str(path),
            "revision": rev, "reason": args.reason,
            "sha256_before": sha256_bytes(old) if old is not None else "",
            "sha256_after": sha256_bytes(data),
            "bytes_before": len(old) if old is not None else 0, "bytes_after": len(data),
            "backup": backup or "",
        })
        failpoint("after_registry")
    print(f"WROTE {path} rev={rev} sha256={sha256_bytes(data)[:22]} bytes={len(data)} backup={backup or '-'}")
    return 0


def cmd_restore(args):
    path = pathlib.Path(args.path)
    with FileLock(path):
        evs = [e for e in events_for(args.registry, path) if e.get("action") in ("write", "restore")]
        want = None
        if args.to.startswith("sha256:"):
            want = args.to
        else:
            matches = [e for e in evs if e.get("revision") == args.to]
            if matches:
                want = matches[-1].get("sha256_after")
        if not want:
            print(f"ERROR: cannot resolve target revision {args.to!r}")
            return 1
        # candidate sources: backups listed in later events + current file (if already equal)
        cur = read_bytes(path)
        if cur is not None and sha256_bytes(cur) == want:
            print("NOOP: file already at requested state")
            return 0
        source = None
        for e in evs:
            b = e.get("backup") or ""
            if b and pathlib.Path(b).exists():
                if sha256_bytes(pathlib.Path(b).read_bytes()) == want:
                    source = pathlib.Path(b)
        if source is None:
            # also scan backup dir for a file of this path name matching hash
            if args.backup_dir:
                for cand in sorted(pathlib.Path(args.backup_dir).glob(f"{path.name}.*.bak")):
                    if sha256_bytes(cand.read_bytes()) == want:
                        source = cand
                        break
        if source is None:
            print(f"ERROR: no backup found with hash {want}; cannot restore")
            return 1
        data = source.read_bytes()
        old = cur
        backup = backup_previous(path, args.backup_dir, old)
        atomic_write(path, data)
        rev = next_revision(args.registry, path, None)
        append_event(args.registry, {
            "timestamp": now_iso(), "actor": args.actor, "action": "restore", "path": str(path),
            "revision": f"{rev}-restore", "reason": args.reason,
            "sha256_before": sha256_bytes(old) if old is not None else "",
            "sha256_after": want, "bytes_before": len(old) if old is not None else 0,
            "bytes_after": len(data), "backup": backup or "", "restored_from": str(source),
        })
    print(f"RESTORED {path} to {want[:22]} bytes={len(data)}")
    return 0


def cmd_verify(args):
    evs = [e for e in events_for(args.registry, args.path) if e.get("action") in ("write", "restore")]
    cur = read_bytes(args.path)
    reg_errors = [e for e in read_registry(args.registry) if "_parse_error" in e]
    if reg_errors:
        print(f"FAIL: registry has {len(reg_errors)} unparsable line(s)")
        return 1
    if not evs:
        print("FAIL: no registry events for this path")
        return 1
    last = evs[-1]
    cur_hash = sha256_bytes(cur) if cur is not None else ""
    ok = cur_hash == last.get("sha256_after")
    print(f"[{'PASS' if ok else 'FAIL'}] {args.path}: current={cur_hash[:22] or 'missing'} last_registered={str(last.get('sha256_after'))[:22]}")
    return 0 if ok else 1


def cmd_recover(args):
    path = pathlib.Path(args.path)
    with FileLock(path):
        evs = [e for e in events_for(args.registry, path)
               if e.get("action") in ("write", "restore", "recover") and e.get("sha256_after")]
        cur = read_bytes(path)
        cur_hash = sha256_bytes(cur) if cur is not None else ""
        if not evs:
            if not args.adopt:
                print("ERROR: no registry events for this path (use --adopt to register the current state)")
                return 1
            append_event(args.registry, {
                "timestamp": now_iso(), "actor": args.actor, "action": "recover", "path": str(path),
                "revision": "r0-adopt", "reason": args.reason,
                "sha256_before": "", "sha256_after": cur_hash,
                "bytes_before": 0, "bytes_after": len(cur or b""), "backup": "",
            })
            print(f"RECOVERED (adopted current state) {path} {cur_hash[:22]}")
            return 0
        last = evs[-1].get("sha256_after")
        if cur_hash == last:
            print("NOOP: file matches the registry")
            return 0
        # try to restore the last registered state from backups
        source = None
        for e in evs:
            b = e.get("backup") or ""
            if b and pathlib.Path(b).exists() and sha256_bytes(pathlib.Path(b).read_bytes()) == last:
                source = pathlib.Path(b)
        if source is None and args.backup_dir:
            for cand in sorted(pathlib.Path(args.backup_dir).glob(f"{path.name}.*.bak")):
                if sha256_bytes(cand.read_bytes()) == last:
                    source = cand
        if source is not None and not args.adopt:
            data = source.read_bytes()
            backup = backup_previous(path, args.backup_dir, cur)
            atomic_write(path, data)
            append_event(args.registry, {
                "timestamp": now_iso(), "actor": args.actor, "action": "recover", "path": str(path),
                "revision": "recover-restore", "reason": args.reason,
                "sha256_before": cur_hash, "sha256_after": last,
                "bytes_before": len(cur or b""), "bytes_after": len(data),
                "backup": backup or "", "restored_from": str(source),
            })
            print(f"RECOVERED (restored last registered state) {path} {last[:22]}")
            return 0
        if args.adopt:
            backup = backup_previous(path, args.backup_dir, cur)
            append_event(args.registry, {
                "timestamp": now_iso(), "actor": args.actor, "action": "recover", "path": str(path),
                "revision": "recover-adopt", "reason": args.reason,
                "sha256_before": cur_hash, "sha256_after": cur_hash,
                "bytes_before": len(cur or b""), "bytes_after": len(cur or b""), "backup": backup or "",
            })
            print(f"RECOVERED (adopted current state) {path} {cur_hash[:22]}")
            return 0
        print(f"ERROR: current {cur_hash[:22]} != last registered {last[:22]} and no backup found (use --adopt)")
        return 1


def cmd_history(args):
    for e in events_for(args.registry, args.path):
        print(f"{e.get('timestamp')} {e.get('action'):>7} {e.get('revision'):>10} by {e.get('actor')} "
              f"{str(e.get('sha256_before'))[:16]} -> {str(e.get('sha256_after'))[:16]} — {str(e.get('reason'))[:80]}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Atomic versioned writes for single-writer ledgers")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--path", required=True); w.add_argument("--registry", required=True)
    w.add_argument("--backup-dir", default=None); w.add_argument("--actor", required=True)
    w.add_argument("--reason", required=True); w.add_argument("--revision", default=None)
    w.add_argument("--content-file", default=None); w.add_argument("--allow-empty", action="store_true")
    w.add_argument("--max-bytes", type=int, default=None)
    w.add_argument("--expected-sha256", dest="expected_sha256", default=None,
                   help="refuse to write when the current file hash differs (optimistic concurrency)")
    r = sub.add_parser("restore")
    r.add_argument("--path", required=True); r.add_argument("--registry", required=True)
    r.add_argument("--backup-dir", default=None); r.add_argument("--actor", required=True)
    r.add_argument("--reason", required=True); r.add_argument("--to", required=True)
    v = sub.add_parser("verify"); v.add_argument("--path", required=True); v.add_argument("--registry", required=True)
    h = sub.add_parser("history"); h.add_argument("--path", required=True); h.add_argument("--registry", required=True)
    rc = sub.add_parser("recover")
    rc.add_argument("--path", required=True); rc.add_argument("--registry", required=True)
    rc.add_argument("--backup-dir", default=None); rc.add_argument("--actor", required=True)
    rc.add_argument("--reason", required=True); rc.add_argument("--adopt", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "write": return cmd_write(args)
    if args.cmd == "restore": return cmd_restore(args)
    if args.cmd == "verify": return cmd_verify(args)
    if args.cmd == "history": return cmd_history(args)
    if args.cmd == "recover": return cmd_recover(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
