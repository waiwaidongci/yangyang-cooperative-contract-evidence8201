"""Queue and acknowledge citation outputs under current access and source versions."""

import json
from hashlib import sha256

from ..errors import ServiceError
from . import comparison_notes
from .clause_editions import identifier, integer


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS delivery_queue(
            delivery TEXT PRIMARY KEY,
            desk TEXT NOT NULL,
            answer TEXT NOT NULL,
            version INTEGER NOT NULL,
            channel TEXT NOT NULL,
            enqueued_at INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','sent','canceled')),
            changed_at INTEGER NOT NULL,
            receipt TEXT,
            FOREIGN KEY(answer,version) REFERENCES answer_revision(answer,version)
        )
    """)
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS delivery_open
        ON delivery_queue(desk,answer,version,channel) WHERE state!='canceled'
    """)
    db.execute("CREATE INDEX IF NOT EXISTS delivery_history ON delivery_queue(desk,state,changed_at)")


def info(db, desk, delivery):
    row = db.execute("SELECT * FROM delivery_queue WHERE desk=? AND delivery=?",
                     (desk, delivery)).fetchone()
    if row is None:
        raise ServiceError(404, "delivery_missing", "No queued delivery in this desk")
    return dict(row)


def coordinates(data):
    return (identifier(data["desk"]), identifier(data["delivery"]), integer(data["at"], "at"))


def enqueue(db, data):
    desk, delivery, at = coordinates(data)
    answer = identifier(data["answer"])
    version = integer(data["version"], "version", 1)
    channel = identifier(data["channel"])
    options = CHANNEL_STATES.get(channel)
    if options is None:
        raise ValueError("Unknown delivery channel")
    payload = comparison_notes.validated(db, desk, answer, at, version)
    if payload["report"]["status"] not in options:
        raise ServiceError(409, "delivery_not_ready", "Evidence disposition is incompatible with this channel")
    db.execute("""
        INSERT INTO delivery_queue(delivery,desk,answer,version,channel,enqueued_at,state,changed_at)
        VALUES (?,?,?,?,?,?,'pending',?)
    """, (delivery, desk, answer, version, channel, at, at))
    return info(db, desk, delivery)


def active_preview(db, row, at):
    if at < row["changed_at"]:
        raise ServiceError(409, "delivery_backdated", "Delivery state was recorded after the requested time")
    if row["state"] == "canceled":
        raise ServiceError(410, "delivery_canceled", "Delivery was canceled")
    payload = comparison_notes.validated(db, row["desk"], row["answer"], at, row["version"])
    material = {
        "channel": row["channel"], "status": payload["report"]["status"],
        "delivery": row["delivery"], "summary": payload["summary"],
        "citations": payload["citations"], "answer_version": payload["version"],
    }
    encoded = json.dumps(material, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    material["fingerprint"] = sha256(encoded.encode()).hexdigest()
    return material


def preview(db, data):
    desk, delivery, at = coordinates(data)
    return active_preview(db, info(db, desk, delivery), at)


def acknowledge(db, data):
    desk, delivery, at = coordinates(data)
    received = data["fingerprint"]
    row = info(db, desk, delivery)
    current = active_preview(db, row, at)
    if received != current["fingerprint"]:
        raise ServiceError(409, "delivery_conflict", "Receipt fingerprint differs from live preview")
    if row["state"] == "sent":
        return row
    db.execute("""
        UPDATE delivery_queue SET state='sent', receipt=?, changed_at=?
        WHERE desk=? AND delivery=? AND state='pending'
    """, (received, at, desk, delivery))
    return info(db, desk, delivery)


def cancel(db, data):
    desk, delivery, at = coordinates(data)
    comparison_notes.term_comparison.buyer_access.effective(db, desk, at)
    row = info(db, desk, delivery)
    if at < row["changed_at"] or row["state"] == "sent":
        raise ServiceError(409, "cannot_cancel", "Only pending deliveries can be canceled now")
    if row["state"] == "pending":
        db.execute("""
            UPDATE delivery_queue SET state='canceled',changed_at=? WHERE desk=? AND delivery=?
        """, (at, desk, delivery))
    return info(db, desk, delivery)


def history(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    comparison_notes.term_comparison.buyer_access.effective(db, desk, at)
    limit = integer(data.get("limit", 20), "limit", 1, 100)
    state = data.get("state")
    if state not in (None, "pending", "sent", "canceled"):
        raise ValueError("Unknown delivery state")
    sql = """SELECT delivery,channel,state,changed_at
             FROM delivery_queue WHERE desk=? AND changed_at<=?"""
    args = [desk, at]
    if state is not None:
        sql += " AND state=?"
        args.append(state)
    sql += " ORDER BY changed_at DESC,delivery LIMIT ?"
    return {"deliveries": [dict(row) for row in db.execute(sql, (*args, limit))]}


def reconcile(db, data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    comparison_notes.term_comparison.buyer_access.effective(db, desk, at)
    results = {"eligible": [], "invalidated": []}
    for row in db.execute("""
        SELECT * FROM delivery_queue WHERE desk=? AND state='pending' AND enqueued_at<=?
        ORDER BY enqueued_at,delivery
    """, (desk, at)):
        try:
            active_preview(db, row, at)
        except ServiceError as exc:
            if exc.status not in {403, 410}:
                raise
            results["invalidated"].append({"delivery": row["delivery"], "reason": exc.code})
        else:
            results["eligible"].append(row["delivery"])
    return results


CHANNEL_STATES = {'committee-memo': ['complete'], 'review-queue': ['complete', 'incomparable', 'unknown']}
