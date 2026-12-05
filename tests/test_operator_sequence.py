from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from tests.business_support import DeskCase


class OperatorSequence(DeskCase):
    def test_failed_source_write_leaves_published_response_current(self):
        self.queue()
        original = self.call("preview-delivery", self.shipment)["fingerprint"]
        source = self.case["source"]
        invalid = source | {"version": 2, "details": source["details"] | self.case["dirty"]}
        self.assertStatus(422, "publish-source", invalid)
        self.assertEqual(self.call("preview-delivery", self.shipment)["fingerprint"], original)

    def test_opening_a_new_application_preserves_all_business_tables(self):
        self.queue()
        updated = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.assertEqual(updated.dispatch("preview-delivery", self.shipment)[0]["status"], "complete")
        self.app = updated
        self.amend()
        self.assertStatus(410, "preview-delivery", self.shipment)

    def test_grant_revisions_flow_through_search_to_answer_and_outbox(self):
        self.queue()
        self.call("grant-desk", self.case["desk"] | {"revision": 2, "allow": []})
        current = self.call(self.case["query_action"], self.query)
        self.assertEqual(current["policy_revision"], 2)
        self.assertEqual(current["citations"], [])
        self.assertStatus(410, "read-answer", self.answer)
        self.assertStatus(410, "preview-delivery", self.shipment)

    def test_publish_is_idempotent_when_client_supplies_request_id(self):
        request = self.case["source"]
        initial, replay = self.app.dispatch("publish-source", request, "source-import-4")
        self.assertFalse(replay)
        self.assertEqual(self.app.dispatch("publish-source", request, "source-import-4"), (initial, True))
        self.assertStatus(409, "publish-source", request)

    def test_audit_contains_digests_instead_of_source_text(self):
        self.seed()
        events = self.app.recent_actions(10)
        self.assertTrue(events)
        for event in events:
            self.assertRegex(event["digest"], r"^[a-f0-9]{64}$")
            self.assertNotIn("caption", event)
