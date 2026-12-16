"""Versioned public financial evidence. Reads never import or promote facts."""
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .market_archive import COMPANIES, relations
from .production_auth import require_permission

router = APIRouter(dependencies=[Depends(require_permission("view"))])
CATALOG = "https://github.com/datasets/s-and-p-500-companies/blob/main/data/constituents.csv"
DATA = json.loads(Path(__file__).with_name("market_filings.json").read_text())
SCHEMA = """
CREATE TABLE IF NOT EXISTS financial_edges(
 id TEXT, revision INTEGER, source TEXT, target TEXT, kind TEXT,
 label TEXT, url TEXT, effective INTEGER, seen INTEGER, changed INTEGER,
 status TEXT, reviewer TEXT, details TEXT, PRIMARY KEY(id,revision));
CREATE INDEX IF NOT EXISTS financial_source ON financial_edges(source,changed);
CREATE INDEX IF NOT EXISTS financial_target ON financial_edges(target,changed);
"""


def issuer(symbol):
    return "cik:" + COMPANIES[symbol]["cik"]


def key(*fields):
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def sync(db, symbols):
    db.executescript(SCHEMA)
    now = time.time()

    def link(source, target, kind, label, url, status, effective=None, **details):
        uid = key(source, target, kind)
        payload = json.dumps(details, sort_keys=True)
        prev = db.execute("SELECT * FROM financial_edges WHERE id=? ORDER BY revision DESC LIMIT 1",
                          (uid,)).fetchone()
        if (prev and prev["url"] == url and prev["details"] == payload and prev["label"] == label
                and (prev["status"] == status or kind == "mentions")):
            return
        db.execute("INSERT INTO financial_edges VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (uid, prev["revision"]+1 if prev else 1, source, target, kind, label, url,
                    effective or now, prev["seen"] if prev else now, now, status, "catalog import", payload))

    with db:
        for ticker, company in COMPANIES.items():
            root = issuer(ticker)
            link(root, "sector:"+company["sector"], "sector", company["sector"], CATALOG, "classified")
            group = relations(ticker)
            for peer in group["peers"]:
                if ticker < peer:
                    link(root, issuer(peer), "peer", group["industry"], CATALOG, "classified")
            for rival, url in group["competitors"].items():
                if ticker < rival:
                    link(root, issuer(rival), "competitor", "Disclosed competition", url, "verified")
            item = DATA.get(ticker)
            if not item:
                continue
            listing = db.execute("SELECT * FROM listings WHERE symbol=?", (ticker,)).fetchone()
            conflict = company["cik"] != item["cik"] or (listing and (
                listing["cik"] != item["cik"] or listing["exchange"] not in (None, item["exchange"])))
            state = "conflict" if conflict else "verified"
            day = (date.fromisoformat(item["published"])-date(1970,1,1)).days*86400
            security = "common:"+item["cik"]
            filing = "edgar:"+item["index"].split("/")[-2]
            link(root, security, "security", "Common stock", item["filing"], state, day)
            link(security, "listing:"+item["exchange"]+":"+ticker, "listing",
                 ticker+" · "+item["exchange"], item["filing"], state, day)
            if not conflict:
                db.execute("""UPDATE listings SET security='Common stock', exchange=?, filing=?, verified=?
                    WHERE symbol=? AND verified IS NULL""", (item["exchange"], item["filing"], now, ticker))
            link(root, filing, "filing", "Form 8-K · "+item["published"], item["index"], state, day,
                 accepted=item["accepted"], document=item["filing"], published=item["published"])
            link(filing, filing+":99.1", "earnings", item["period"]+" · $"+str(item["sales"])+"B",
                 item["release"], state, day, sales=item["sales"], published=item["published"])
        for ticker in symbols:
            for s in db.execute("SELECT * FROM news WHERE symbol=?", (ticker,)):
                alias = {"MU":r"\bMicron\b", "LOW":r"\bLowe['’]s\b", "DE":r"\bDeere\b"}.get(ticker)
                if not s["clause"] and not (alias and re.search(alias, s["title"], re.I)):
                    continue
                link("news:"+s["digest"], issuer(ticker), "mentions", s["title"], s["url"],
                     "pending", s["published"], observed=s["seen"], score=s["score"], method=s["model"])


def connect(write=False):
    path = os.getenv("MARKET_DB")
    if not path or not Path(path).is_file():
        raise HTTPException(503, "Market archive unavailable")
    db = sqlite3.connect(Path(path).resolve().as_uri()+("?mode=rw" if write else "?mode=ro"), uri=True)
    db.row_factory = sqlite3.Row
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='financial_edges'").fetchone():
        db.close()
        raise HTTPException(503, "Collect market evidence first")
    return db


def encode(row):
    return dict(dict(row), details=json.loads(row["details"]))


def latest(db, cutoff, where, args):
    return [encode(r) for r in db.execute(f"""SELECT * FROM financial_edges e WHERE ({where})
       AND changed<=? AND effective<=? AND NOT EXISTS (
         SELECT 1 FROM financial_edges n WHERE n.id=e.id AND n.revision>e.revision
         AND n.changed<=? AND n.effective<=?) ORDER BY effective DESC,id""",
         (*args, cutoff, cutoff, cutoff, cutoff))]


@router.get("/financial/graph")
def graph(symbol: str, at: float | None = None, principal=Depends(require_permission("view"))):
    if symbol not in COMPANIES:
        raise HTTPException(404, "Outside tracked universe")
    now = time.time()
    cutoff = min(at, now) if at is not None else now
    root = issuer(symbol)
    with closing(connect()) as db:
        db.execute("BEGIN")
        edges = latest(db, cutoff, "source=? OR target=?", (root, root))
        for edge in list(edges):
            if edge["kind"] in ("security", "filing"):
                edges.extend(latest(db, cutoff, "source=?", (edge["target"],)))
        listings = latest(db, cutoff, "kind='security'", ())
        verified = sum(r["status"] == "verified" for r in listings)
        conflicts = sum(r["status"] == "conflict" for r in listings)
        for edge in edges:
            if edge["revision"] > 1:
                edge["history"] = [dict(r) for r in db.execute("""SELECT revision,status,reviewer,changed,url
                    FROM financial_edges WHERE id=? AND revision<=? ORDER BY revision""",
                    (edge["id"],edge["revision"]))]
        names = {issuer(k):dict(symbol=k,name=v["issuer"]) for k,v in COMPANIES.items()}
        return dict(root=root, edges=edges, names=names, cutoff=cutoff, verified=verified, conflicts=conflicts,
                    pending=len(COMPANIES)-verified-conflicts, canReview=principal.allows("approve"))


class Decision(BaseModel):
    id: str = Field(pattern="^[a-f0-9]{64}$")
    revision: int = Field(ge=1)
    status: str = Field(pattern="^(approved|rejected|propose)$")
    evidence: str | None = Field(default=None, max_length=500)


@router.post("/financial/graph/review")
def review(choice: Decision, principal=Depends(require_permission("approve"))):
    with closing(connect(True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM financial_edges WHERE id=? ORDER BY revision DESC LIMIT 1",
                         (choice.id,)).fetchone()
        if not row or row["kind"] not in ("mentions", "competitor", "peer"):
            raise HTTPException(400, "Not a reviewable relationship")
        if row["status"] == "verified" or (row["kind"] == "peer") != (choice.status == "propose"):
            raise HTTPException(400, "Invalid review transition")
        if row["revision"] != choice.revision or row["status"] == choice.status:
            raise HTTPException(409, "Revision changed or already applied")
        new = dict(row)
        if row["kind"] == "peer":
            if not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d+/[\w.-]+\.htm", choice.evidence or ""):
                raise HTTPException(422, "Provide an SEC filing for the proposed competitor")
            uid = key(row["source"],row["target"],"competitor")
            if db.execute("SELECT 1 FROM financial_edges WHERE id=?", (uid,)).fetchone():
                raise HTTPException(409, "Proposal already exists")
            now = time.time()
            new.update(id=uid,revision=1,kind="competitor",label="Proposed competition",url=choice.evidence,
                       status="pending",changed=now,effective=now,seen=now,reviewer=principal.id)
        else:
            new.update(status=choice.status,revision=row["revision"]+1,reviewer=principal.id,changed=time.time())
        db.execute("INSERT INTO financial_edges VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",tuple(new.values()))
        return encode(new)
