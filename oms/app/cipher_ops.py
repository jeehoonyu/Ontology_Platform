"""
Cipher — key rotation, reversible tokenization vault & bulk column transforms
(deep-fidelity pass 8, Security/Cipher).

Deepens Cipher beyond single-value encrypt/tokenize/decrypt with documented
mechanics: **key versions** (rotation), a **tokenization vault** (consistent,
reversible tokens), and **bulk column transforms** over a record set with governed
(license-gated) decryption. Additive; deterministic; local (not real cryptography).
"""
import binascii
import time
import uuid
from typing import Optional, List, Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import String, Integer, Boolean
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, Field

from .database import Base, get_db
from . import cipher as _cipher, models_action, production_auth, semantic_scope

router = APIRouter(tags=["cipher_ops"])


def _now() -> int:
    return int(time.time())


class CipherKeyVersion(Base):
    __tablename__ = "cipher_key_versions"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    channel_id: Mapped[str] = mapped_column(String, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    key_ref: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(Integer)


class CipherToken(Base):
    __tablename__ = "cipher_token_vault"
    token: Mapped[str] = mapped_column(String, primary_key=True)
    channel_id: Mapped[str] = mapped_column(String, index=True)
    value: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)


def _enc(value: str) -> str:
    return "enc:" + value.encode("utf-8").hex()


def _dec(ciphertext: str) -> str:
    return bytes.fromhex(ciphertext[4:]).decode("utf-8") if ciphertext.startswith("enc:") else ciphertext


def _token(value: str) -> str:
    return "tok_" + format(binascii.crc32(value.encode("utf-8")) & 0xFFFFFFFF, "08x")


def _require_channel(db: Session, channel_id: str):
    ch = db.get(_cipher.CipherChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail=f"Cipher channel '{channel_id}' not found")
    return ch


class BulkTransformRequest(BaseModel):
    channel_id: str
    records: List[Dict[str, Any]]
    field: str
    mode: str                       # encrypt | tokenize | decrypt
    principal: Optional[str] = None


@router.post("/cipher/channels/{channel_id}/rotate")
def rotate_key(channel_id: str, db: Session = Depends(get_db),
               principal: production_auth.Principal = Depends(production_auth.current_principal)):
    _require_channel(db, channel_id)
    versions = db.query(CipherKeyVersion).filter(CipherKeyVersion.channel_id == channel_id).all()
    for v in versions:
        v.active = False
    next_version = (max((v.version for v in versions), default=0)) + 1
    kv = CipherKeyVersion(id=uuid.uuid4().hex, channel_id=channel_id, version=next_version,
                          key_ref=f"key-v{next_version}-{uuid.uuid4().hex[:8]}", active=True, created_at=_now())
    db.add(kv)
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=semantic_scope.principal_id(principal), event_type="cipher.key.rotated",
                                  subject_type="cipher_channel", subject_id=channel_id, payload={"version": next_version}))
    db.commit()
    return {"channel_id": channel_id, "active_version": next_version, "key_ref": kv.key_ref}


@router.get("/cipher/channels/{channel_id}/keys")
def list_keys(channel_id: str, db: Session = Depends(get_db)):
    _require_channel(db, channel_id)
    rows = db.query(CipherKeyVersion).filter(CipherKeyVersion.channel_id == channel_id).order_by(CipherKeyVersion.version.asc()).all()
    return [{"version": r.version, "key_ref": r.key_ref, "active": r.active, "created_at": r.created_at} for r in rows]


@router.post("/cipher/bulk-transform")
def bulk_transform(body: BulkTransformRequest, db: Session = Depends(get_db),
                   principal: production_auth.Principal = Depends(
                       production_auth.require_permission("execute"))):
    _require_channel(db, body.channel_id)
    if body.mode not in ("encrypt", "tokenize", "decrypt"):
        raise HTTPException(status_code=422, detail=f"Unknown mode '{body.mode}'")
    # A bulk transform is the single-value route in a loop, so every mode answers to
    # the same rule: the caller's own licence, never one named in the body. Encrypt
    # and tokenize checked none at all. R15 of GOAL_REPAIR_2026-08-23.
    _cipher.authorize(body.mode, body.channel_id, db, principal, named=body.principal)

    # The vault rows the records need, read in batches of 500 in place of one read per record:
    # the tokens a tokenize would mint, or the tokens a decrypt would look up. A token minted
    # earlier in this request is reused for a repeated value, so a column with repeats no longer
    # adds the same vault row twice.
    vault_rows: Dict[str, CipherToken] = {}
    if body.mode in ("tokenize", "decrypt"):
        wanted = set()
        for rec in body.records:
            if body.field in rec and rec[body.field] is not None:
                raw = str(rec[body.field])
                if body.mode == "tokenize":
                    wanted.add(_token(raw))
                elif raw.startswith("tok_"):
                    wanted.add(raw)
        ordered = sorted(wanted)
        for start in range(0, len(ordered), 500):
            for row in db.query(CipherToken).filter(CipherToken.token.in_(ordered[start:start + 500])).all():
                vault_rows[row.token] = row

    out: List[Dict[str, Any]] = []
    transformed = 0
    for rec in body.records:
        new = dict(rec)
        if body.field in new and new[body.field] is not None:
            raw = str(new[body.field])
            if body.mode == "encrypt":
                new[body.field] = _enc(raw)
            elif body.mode == "tokenize":
                tok = _token(raw)
                if tok not in vault_rows:
                    vault_rows[tok] = CipherToken(token=tok, channel_id=body.channel_id, value=raw, created_at=_now())
                    db.add(vault_rows[tok])
                new[body.field] = tok
            elif body.mode == "decrypt":
                if raw.startswith("enc:"):
                    new[body.field] = _dec(raw)
                elif raw.startswith("tok_"):
                    vault = vault_rows.get(raw)
                    new[body.field] = vault.value if vault else None
            else:
                raise HTTPException(status_code=422, detail=f"Unknown mode '{body.mode}'")
            transformed += 1
        out.append(new)

    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=principal.id,
                                  event_type=f"cipher.bulk.{body.mode}", subject_type="cipher_channel",
                                  subject_id=body.channel_id, payload={"field": body.field, "rows": transformed}))
    db.commit()
    return {"channel_id": body.channel_id, "mode": body.mode, "field": body.field,
            "transformed": transformed, "records": out}
