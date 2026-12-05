from service.domain import comparison_notes
from tests.business_support import DeskCase


class CitationAnswers(DeskCase):
    def test_summary_and_digest_are_deterministic(self):
        self.seed()
        issued = self.build()
        replay = self.call("read-answer", self.answer)
        self.assertEqual(issued["summary"], replay["summary"])
        self.assertEqual(issued["digest"], comparison_notes.answer_digest(replay))

    def test_source_revision_invalidates_previous_payload(self):
        self.seed()
        self.build()
        self.amend()
        error = self.assertStatus(410, "read-answer", self.answer)
        self.assertEqual(error.code, "answer_stale")
        self.assertEqual(self.call("answer-diff", self.answer)["changed"], ["citations", "report"])

    def test_independent_generation_does_not_invalidate_answer(self):
        self.seed()
        issued = self.build()
        hidden = self.case["source"] | {"source": "private", "audience": "commercial"}
        self.call("publish-source", hidden)
        self.assertEqual(self.call("read-answer", self.answer)["digest"], issued["digest"])

    def test_new_version_replaces_old_answer(self):
        self.seed()
        self.build()
        self.amend()
        upgraded = self.call(self.case["answer_action"], self.answer | {"version": 2})
        self.assertEqual(upgraded["version"], 2)
        self.assertEqual(self.assertStatus(410, "read-answer", self.answer).code, "answer_superseded")

    def test_blocked_operator_cannot_replay_saved_payload(self):
        self.seed()
        self.build()
        self.call("read-answer", self.answer, "fixed-client-id")
        self.call("block-desk", self.query | {"revision": 1})
        self.assertStatus(403, "read-answer", self.answer)
        self.assertEqual(self.assertStatus(403, "read-answer", self.answer).code, "access_blocked")

    def test_unknown_answer_does_not_leak_cross_desk_revision(self):
        self.seed()
        self.build()
        self.assertStatus(404, "read-answer", self.answer | {"desk": "next-desk"})

    def test_backdating_rejected_and_no_partial_write(self):
        self.seed()
        first = self.build()
        self.assertStatus(409, self.case["answer_action"],
                          self.answer | {"version": 2, "at": self.stamp - 1})
        self.assertEqual(self.call("answer-metadata", self.answer)["digest"], first["digest"])

    def test_confirm_digest_checks_current_snapshot(self):
        self.seed()
        issued = self.build()
        fresh = self.answer | {"digest": issued["digest"]}
        self.assertTrue(self.call("confirm-answer-digest", fresh)["matches"])
        self.assertFalse(self.call("confirm-answer-digest", fresh | {"digest": "f"*64})["matches"])
        self.amend()
        self.assertStatus(410, "confirm-answer-digest", fresh)
