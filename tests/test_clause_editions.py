from service.domain import clause_editions
from tests.business_support import DeskCase


class SourceRegistry(DeskCase):
    def test_source_payload_rejects_empty_caption(self):
        self.assertStatus(422, "publish-source", {**self.case["source"], "caption": "  "})

    def test_bad_record_does_not_advance_head(self):
        source = self.case["source"]
        self.assertStatus(422, "publish-source", {**source, "details": source["details"] | self.case["dirty"]})
        self.assertEqual(self.call("source-history", source)["changes"], [])
        with self.app.storage.connection() as db:
            self.assertEqual(clause_editions.current_generation(db), 0)

    def test_source_sequence_is_compare_and_swap(self):
        source = self.case["source"]
        self.call("publish-source", source)
        code = self.assertStatus(409, "publish-source", {**source, "version": 3})
        self.assertEqual(code.code, "outdated_revision")

    def test_latest_head_and_window_filter(self):
        source = self.case["source"]
        self.call("publish-source", source)
        self.call("publish-source", {**source, "version": 2, "effective": 40, "expires": 80})
        with self.app.storage.connection() as db:
            self.assertEqual(clause_editions.eligible(db, ["field"], 20), [])
            rows = clause_editions.eligible(db, ["field"], 40)
            self.assertEqual([(row["version"], row["generation"]) for row in rows], [(2, 2)])
            self.assertEqual(clause_editions.eligible(db, ["field"], 80), [])
            self.assertEqual(clause_editions.eligible(db, [], 45), [])

    def test_withdrawal_preserves_history_without_content(self):
        source = self.case["source"]
        self.call("publish-source", source)
        self.assertEqual(self.call("withdraw-source", source)["enabled"], False)
        history = self.call("source-history", source)["changes"]
        self.assertEqual([event["change"] for event in history], ["withdraw", "publish"])
        self.assertFalse(any("caption" in entry for entry in history))

    def test_withdrawing_noncurrent_version_fails(self):
        source = self.case["source"]
        self.call("publish-source", source)
        self.amend()
        self.assertStatus(409, "withdraw-source", source)

    def test_citation_binds_exact_revision(self):
        source = self.case["source"]
        self.call("publish-source", source)
        with self.app.storage.connection() as db:
            entry, = clause_editions.eligible(db, ["field"], self.stamp)
            self.assertEqual(clause_editions.citation(entry)["id"], source["source"])
            self.assertEqual(clause_editions.citation(entry)["expires"], source["expires"])
