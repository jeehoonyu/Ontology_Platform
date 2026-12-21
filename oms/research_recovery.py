"""Verified offline recovery of a financial research directory."""
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from app.market_backup import counts, digest


def verify(folder):
    manifest = json.loads((folder/"manifest.json").read_bytes())
    for name, expected in manifest["files"].items():
        file = (folder/name).resolve()
        if not file.is_relative_to(folder.resolve()) or digest(file)!=expected:
            raise ValueError("Invalid backup member")
    return manifest


def snapshot(db, destination):
    destination.mkdir(parents=True,exist_ok=False)
    with closing(sqlite3.connect(str(db)+".lock",timeout=0)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as source, \
                closing(sqlite3.connect(destination/db.name)) as target:
            source.backup(target)
            rows = counts(target)
        for suffix in ("actions","eps","forecast","quality","relative","summary","vintages","inputs","five"):
            file = db.with_suffix("."+suffix+".json")
            if file.is_file():
                shutil.copyfile(file,destination/file.name)
        for name in ("research-v1","forecast-models"):
            folder = db.parent/name
            if folder.is_dir():
                for file in folder.rglob("*"):
                    if file.is_file() and not file.is_symlink() and file.suffix!=".tmp":
                        dst = destination/file.relative_to(db.parent)
                        dst.parent.mkdir(exist_ok=True,parents=True)
                        shutil.copyfile(file,dst)
    files = {p.relative_to(destination).as_posix():digest(p) for p in destination.rglob("*") if p.is_file()}
    (destination/"manifest.json").write_text(json.dumps(dict(files=files,rows=rows,db=db.name)))
    return verify(destination)


def recover(folder, destination):
    manifest = verify(folder)
    destination.mkdir(parents=True,exist_ok=False)
    if manifest["db"] not in manifest["files"]:
        raise ValueError("Missing database")
    for name in manifest["files"]:
        target = destination/name
        if not target.resolve().is_relative_to(destination.resolve()):
            raise ValueError("Invalid restore target")
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(folder/name,target)
        if digest(target)!=manifest["files"][name]:
            raise ValueError("Restore checksum mismatch")
    db = destination/manifest["db"]
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        if counts(conn)!=manifest["rows"]:
            raise ValueError("Restored database differs")
    return db


def readiness(db):
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        for h in (1,5,20):
            n,dates = conn.execute("SELECT count(*),count(distinct day) FROM phase4_results WHERE horizon=?",(h,)).fetchone()
            yield dict(horizon=h,settled=n,dates=dates,volume_met=n>=1000 and dates>=60)


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=["snapshot","recover","readiness"])
    parser.add_argument("source",type=Path)
    parser.add_argument("destination",type=Path,nargs="?")
    args = parser.parse_args()
    if args.action=="readiness":
        print(json.dumps(list(readiness(args.source))))
    elif not args.destination:
        parser.error("Provide an unused destination")
    elif args.action=="snapshot":
        print(len(snapshot(args.source,args.destination)["files"]),"files verified")
    else:
        print(recover(args.source,args.destination))
