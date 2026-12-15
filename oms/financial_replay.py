"""Offline historical replay of reviewed story, issuer, security and listing links."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

SAMPLE = Path(__file__).with_name("financial_sample.json")


def instant(value):
    if not isinstance(value, str):
        raise ValueError("A timestamp with a UTC offset is required")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Time zone missing")
    return parsed.astimezone(timezone.utc)


def active(rows, cutoff, effective, prospective):
    """Resolve versions before testing validity so retractions do not revive older facts."""
    versions = {}
    for row in rows:
        if not all(row.get(k) for k in ("id", "source", "target", "evidence", "license", "start")):
            continue
        if row.get("review") not in ("approved", "retracted"):
            continue
        if row.get("backfilled") is not False and prospective:
            continue
        try:
            known = max(instant(row.get(field)) for field in
                        ("published", "seen", "available", "reviewed"))
        except ValueError:
            continue
        if known > cutoff:
            continue
        if row["id"] in versions and versions[row["id"]] != row:
            raise ValueError("Conflicting revision ID")
        versions[row["id"]] = row
    replaced = set()
    for row in versions.values():
        prior = row.get("supersedes")
        if not prior:
            continue
        old = versions.get(prior)
        if not old or old["kind"] != row["kind"] or old["source"] != row["source"]:
            raise ValueError("Unresolved or unrelated predecessor")
        if instant(old["reviewed"]) >= instant(row["reviewed"]):
            raise ValueError("Correction must follow the previous review")
        replaced.add(prior)
    for key, row in sorted(versions.items()):
        if key in replaced or row["review"] != "approved" or row["license"] != "synthetic":
            continue
        if instant(row["start"]) <= effective and (not row.get("end") or effective < instant(row["end"])):
            yield row


def replay(pack, story, cutoff, effective=None, prospective=True):
    at = instant(cutoff)
    day = instant(effective) if effective else at
    if day > at:
        raise ValueError("Effective time must not exceed the knowledge cutoff")
    facts = list(active(pack["facts"], at, day, prospective))
    links = []
    for mention in facts:
        if mention["kind"] != "story_issuer" or mention["source"] != story:
            continue
        issuer = mention["target"]
        for security in facts:
            if security["kind"] != "issuer_security" or security["source"] != issuer:
                continue
            owners = {r["source"] for r in facts if r["kind"] == "issuer_security"
                      and r["target"] == security["target"]}
            if len(owners) != 1:
                continue
            for listing in facts:
                if listing["kind"] != "security_listing" or listing["source"] != security["target"]:
                    continue
                symbol = listing["target"]
                matches = {r["source"] for r in facts if r["kind"] == "security_listing"
                           and r["target"] == symbol}
                if len(matches) != 1:
                    continue
                links.append(dict(issuer=issuer, security=security["target"], listing=symbol,
                                  evidence=[mention, security, listing]))
    return dict(story=story, cutoff=at.isoformat(), effective=day.isoformat(),
                prospective=prospective, links=links)


def score(pack):
    differences = []
    for case in pack["cases"]:
        result = replay(pack, **case["query"])
        actual = [[r["issuer"], r["security"], r["listing"], *[e["id"] for e in r["evidence"]]]
                  for r in result["links"]]
        if actual != case["expected"]:
            differences.append(dict(case=case["name"], expected=case["expected"], actual=actual))
    return dict(cases=len(pack["cases"]), differences=differences,
                sha256=hashlib.sha256(json.dumps(pack, sort_keys=True).encode()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, default=SAMPLE)
    parser.add_argument("--story", default="story-1")
    parser.add_argument("--cutoff")
    parser.add_argument("--effective")
    parser.add_argument("--score", action="store_true")
    args = parser.parse_args()
    sample = json.loads(args.pack.read_text(encoding="utf-8"))
    if not args.score and not args.cutoff:
        parser.error("Supply --cutoff or --score")
    output = score(sample) if args.score else replay(sample, args.story, args.cutoff, args.effective)
    print(json.dumps(output, indent=2))
    if output.get("differences"):
        raise SystemExit(1)
