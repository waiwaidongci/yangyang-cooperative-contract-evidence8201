"""Create and revalidate versioned citation answers."""

from hashlib import sha256
import json

from ..errors import ServiceError
from . import term_comparison
from .clause_editions import identifier, integer


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS answer_revision(
            answer TEXT NOT NULL,
            version INTEGER NOT NULL,
            desk TEXT NOT NULL,
            evidence_at INTEGER NOT NULL,
            question TEXT NOT NULL,
            body TEXT NOT NULL,
            digest TEXT NOT NULL,
            PRIMARY KEY(answer,version)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS answer_desk ON answer_revision(desk,answer,version)")


def frozen(result):
    # Overall source generations are useful diagnostics. They do not invalidate an
    # answer when the cited revisions and the actual decision are unchanged.
    return {key: result[key] for key in ("report", "citations", "policy_revision")}


def answer_digest(result):
    canonical = json.dumps(frozen(result), ensure_ascii=False, allow_nan=False,
                           sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def latest(db, identity):
    return db.execute("""
        SELECT * FROM answer_revision WHERE answer=? ORDER BY version DESC LIMIT 1
    """, (identity,)).fetchone()


def present(row):
    view = json.loads(row["body"])
    view.update(answer=row["answer"], version=row["version"],
                digest=row["digest"], evidence_at=row["evidence_at"])
    return view


def get_owned(db, answer, desk):
    previous = latest(db, answer)
    if previous is None or previous["desk"] != desk:
        raise ServiceError(404, "answer_missing", "No answer in this desk")
    return previous


def synthesize(report):
    status = report["status"]
    if status == "complete":
        return compose_complete(report)
    if status in PARTIAL_STATES:
        return compose_partial(report)
    return compose_empty(report)


def build(db, data):
    answer = identifier(data["answer"])
    version = integer(data["version"], "version", 1)
    desk, at, question = term_comparison.request(data)
    previous = latest(db, answer)
    if previous and previous["desk"] != desk:
        raise ServiceError(404, "answer_missing", "No answer in this desk")
    expected = previous["version"] + 1 if previous else 1
    if expected != version:
        raise ServiceError(409, "answer_conflict", f"Next answer revision is {expected}")
    if previous and at < previous["evidence_at"]:
        raise ServiceError(409, "answer_backdated", "New answers cannot move backwards in time")
    result = term_comparison.retrieval(db, desk, at, question)
    digest = answer_digest(result)
    result["summary"] = synthesize(result["report"])
    db.execute("INSERT INTO answer_revision VALUES(?,?,?,?,?,?,?)",
               (answer, version, desk, at, json.dumps(question, sort_keys=True),
                json.dumps(result, sort_keys=True), digest))
    return present(latest(db, answer))


def validated(db, desk, answer, at, expected_version=None):
    row = get_owned(db, answer, desk)
    if at < row["evidence_at"]:
        raise ServiceError(409, "query_backdated", "Answer was created after the requested time")
    if expected_version is not None and row["version"] != expected_version:
        raise ServiceError(410, "answer_superseded", "A newer answer revision exists")
    result = term_comparison.retrieval(db, desk, at, json.loads(row["question"]))
    if answer_digest(result) != row["digest"]:
        raise ServiceError(410, "answer_stale", "Evidence or access changed; build a new answer")
    return present(row)


def read(db, data):
    desk = identifier(data["desk"])
    answer = identifier(data["answer"])
    at = integer(data["at"], "at")
    version = data.get("version")
    if version is not None:
        integer(version, "version", 1)
    return validated(db, desk, answer, at, version)


def metadata(db, data):
    desk = identifier(data["desk"])
    answer = identifier(data["answer"])
    at = integer(data["at"], "at")
    term_comparison.buyer_access.effective(db, desk, at)
    row = get_owned(db, answer, desk)
    return {"answer": answer, "version": row["version"],
            "evidence_at": row["evidence_at"], "digest": row["digest"]}


def diff(db, data):
    desk = identifier(data["desk"])
    answer = identifier(data["answer"])
    at = integer(data["at"], "at")
    row = get_owned(db, answer, desk)
    if at < row["evidence_at"]:
        raise ServiceError(409, "query_backdated", "Answer was created after the requested time")
    current = term_comparison.retrieval(db, desk, at, json.loads(row["question"]))
    current_body = frozen(current)
    old_body = frozen(present(row))
    fields = [name for name, value in current_body.items() if old_body[name] != value]
    # Old evidence bodies are intentionally not surfaced after access or version changes.
    return {"answer": answer, "version": row["version"], "changed": sorted(fields),
            "current_digest": answer_digest(current)}


def confirm_digest(db, data):
    presented = data["digest"]
    if not isinstance(presented, str) or len(presented) != 64:
        raise ValueError("A 64-character answer digest is required")
    answer = read(db, data)
    return {"answer": answer["answer"], "version": answer["version"],
            "matches": presented == answer["digest"]}

PARTIAL_STATES = {"incomparable"}


def clause_cards(report):
    cards = []
    for row in report["clauses"]:
        if row["state"] == "comparable":
            cards.append(f"{row['supplier']}: {row['amount']} {row['unit']} ({row['section']})")
        else:
            cards.append(f"{row['supplier']}: {row['state']}")
    return cards


def compose_complete(report):
    return {"headline": f"Clause values compared in {report['basis']}",
            "table_lines": clause_cards(report), "lowest": report["smallest"]}


def compose_partial(report):
    return {"headline": "Review terms and precedence before comparing",
            "table_lines": clause_cards(report), "lowest": []}


def compose_empty(report):
    return {"headline": "No visible clauses for this date and agreement type",
            "table_lines": clause_cards(report), "lowest": []}
