"""Bind operations for the CLI and HTTP entry points."""

from . import (clause_editions, buyer_access, term_comparison, comparison_notes,
               review_outbox, handover_alerts)


def configure(db):
    clause_editions.configure(db)
    buyer_access.configure(db)
    comparison_notes.configure(db)
    review_outbox.configure(db)
    handover_alerts.configure(db)


ACTIONS = {
    "publish-source": clause_editions.publish,
    "withdraw-source": clause_editions.withdraw,
    "source-history": clause_editions.history,
    "grant-desk": buyer_access.grant,
    "desk-access": buyer_access.inspect,
    "block-desk": buyer_access.freeze,
    "desk-history": buyer_access.history,
    "desk-version-status": buyer_access.version_status,
    "preview-grant": buyer_access.preview_change,
    "compare-clauses": term_comparison.search,
    "explain-compare-clauses": term_comparison.search_explain,
    "compose-clause-memo": comparison_notes.build,
    "read-answer": comparison_notes.read,
    "answer-metadata": comparison_notes.metadata,
    "answer-diff": comparison_notes.diff,
    "confirm-answer-digest": comparison_notes.confirm_digest,
    "queue-delivery": review_outbox.enqueue,
    "preview-delivery": review_outbox.preview,
    "acknowledge-delivery": review_outbox.acknowledge,
    "cancel-delivery": review_outbox.cancel,
    "delivery-history": review_outbox.history,
    "reconcile-deliveries": review_outbox.reconcile,
    "subscribe-handover": handover_alerts.subscribe,
    "refresh-handover": handover_alerts.refresh,
    "record-handover-revision": handover_alerts.record_revision,
    "acknowledge-handover": handover_alerts.acknowledge,
    "read-handover": handover_alerts.read,
    "handover-history": handover_alerts.history,
}

# Permission checks and publication invalidation always use live state.
REPLAY_ACTIONS = {"publish-source", "withdraw-source", "grant-desk", "block-desk"}
