"""SQLite online snapshots with verified, non-destructive restoration."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def counts(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Archive integrity check failed")
    names = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {name: db.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
            for name, in names}


def backup(path):
    folder = path.parent / (path.name + ".backups")
    folder.mkdir(exist_ok=True)
    target = folder / f"{int(time.time())}-{uuid4().hex}.sqlite"
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(target)) as dest:
        src.backup(dest)
        rows = counts(dest)
    manifest = dict(sha256=digest(target), rows=rows, created=int(time.time()))
    target.with_suffix(".json").write_text(json.dumps(manifest))
    for old in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[30:]:
        if old.stem.split("-")[0].isdigit() and len(old.stem.split("-")[-1]) == 32:
            old.with_suffix(".sqlite").unlink(missing_ok=True)
            old.unlink()
    return target


def restore(source, target):
    manifest = json.loads(source.with_suffix(".json").read_text())
    if digest(source) != manifest["sha256"]:
        raise ValueError("Backup checksum mismatch")
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True)) as src:
        if counts(src) != manifest["rows"]:
            raise ValueError("Backup counts mismatch")
        with target.open("xb"):
            pass
        with closing(sqlite3.connect(target)) as dest:
            src.backup(dest)
            if counts(dest) != manifest["rows"]:
                raise ValueError("Restore verification failed")
    return manifest["rows"]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--restore-to", type=Path)
    args = parser.parse_args()
    print(restore(args.source, args.restore_to) if args.restore_to else backup(args.source))
