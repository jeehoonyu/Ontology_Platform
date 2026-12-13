"""A bulk Cipher transform reads the token vault in batches.

`POST /cipher/bulk-transform` with mode tokenize or decrypt looked up the vault once per
record, so a column of N values cost N statements with no cap on N. Tokenize also added a
vault row for a repeated value each time it met it, because the session does not flush
between lookups, and the commit then failed on the duplicate token. It now reads the vault
rows it needs in batches of 500, adds each new token once and decides every record as
before. Measured as the number of statements, and checked against the values worked out here.

Run from the repository root:  python oms/test_cipher_bulk_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'cipher_bulk_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402,F401
from app.cipher_ops import CipherToken, _token  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 3_100
STATEMENT_CEILING = 25
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False




def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:400]}")
    return response.json() if response.content else {}


me = os.getenv("LOCAL_AUTH_USER", "local-admin")
ok(client.post("/cipher/channels", json={"id": "ch", "display_name": "PII", "mode": "encrypt", "key_ref": "k0"}), "channel")
ok(client.post("/cipher/channels/ch/licenses", json={"principal": me, "license_type": "data_manager"}), "licence")

# Half the values are in the vault before the run; the repeated ones below are not.
DISTINCT = 2_000
values = [f"value-{i:05d}" for i in range(DISTINCT)]
token_of = {v: _token(v) for v in values}
with SessionLocal() as db:
    db.execute(CipherToken.__table__.insert(),
               [{"token": token_of[v], "channel_id": "ch", "value": v, "created_at": 1} for v in values[DISTINCT // 2:]])
    db.commit()

# CORPUS records: every value at least once, the first thousand (new to the vault) twice,
# and some rows without the field.
records = [{"id": i, "ssn": values[i % DISTINCT]} for i in range(CORPUS)]
records += [{"id": "none", "ssn": None}, {"id": "missing"}]

with StatementCount() as statements, IdentityMapWatch() as watch:
    tok = ok(client.post("/cipher/bulk-transform", json={"channel_id": "ch", "records": records, "field": "ssn",
                                                          "mode": "tokenize"}), "tokenize")
check(statements.count <= STATEMENT_CEILING, "statements for tokenize", statements.count)
check(watch.peak <= CEILING, "identity map peak for tokenize", watch.peak)
check(tok["transformed"] == CORPUS, "rows tokenized", tok["transformed"])
for rec, out in zip(records, tok["records"]):
    want = token_of[rec["ssn"]] if rec.get("ssn") is not None else rec.get("ssn")
    check(out.get("ssn") == want and out["id"] == rec["id"], f"token for record {rec['id']}", out)
with SessionLocal() as db:
    vault = {row.token: row.value for row in db.query(CipherToken).all()}
check(len(vault) == len(set(token_of.values())), "one vault row per distinct value", len(vault))
for v in values:
    check(vault[token_of[v]] == v, f"vault holds {v}")

# Decrypt the tokens back, with encrypted values, an unknown token and plain text mixed in.
mixed = tok["records"] + [{"id": "enc", "ssn": "enc:" + "secret".encode().hex()},
                          {"id": "unknown", "ssn": "tok_00000000" if "tok_00000000" not in vault else "tok_ffffffff"},
                          {"id": "plain", "ssn": "plain text"}]
with StatementCount() as statements, IdentityMapWatch() as watch:
    dec = ok(client.post("/cipher/bulk-transform", json={"channel_id": "ch", "records": mixed, "field": "ssn",
                                                          "mode": "decrypt"}), "decrypt")
check(statements.count <= STATEMENT_CEILING, "statements for decrypt", statements.count)
check(watch.peak <= CEILING, "identity map peak for decrypt", watch.peak)
for rec, out in zip(records, dec["records"]):
    check(out.get("ssn") == rec.get("ssn"), f"decrypted record {rec['id']}", out)
tail = {r["id"]: r["ssn"] for r in dec["records"][-3:]}
check(tail == {"enc": "secret", "unknown": None, "plain": "plain text"}, "mixed values decrypted", tail)
check(dec["transformed"] == CORPUS + 3, "rows decrypted", dec["transformed"])

# Tokenizing again reuses every token and adds no vault row.
again = ok(client.post("/cipher/bulk-transform", json={"channel_id": "ch", "records": records[:10], "field": "ssn",
                                                        "mode": "tokenize"}), "tokenize again")
check([r["ssn"] for r in again["records"]] == [r["ssn"] for r in tok["records"][:10]], "tokens are consistent")
with SessionLocal() as db:
    check(db.query(CipherToken).count() == len(vault), "no vault row added the second time")

print(f"CIPHER BULK BOUNDS verified: {passed} checks, {statements.count} statements to decrypt {len(mixed)} records.")
