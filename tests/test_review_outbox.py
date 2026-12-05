from service.domain import review_outbox
from tests.business_support import DeskCase


class CurrentDelivery(DeskCase):
    def test_pending_delivery_has_unique_live_fingerprint(self):
        item = self.queue()
        self.assertEqual(item["state"], "pending")
        digest = self.call("preview-delivery", self.shipment)["fingerprint"]
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        self.assertIn(item["channel"], review_outbox.CHANNEL_STATES)

    def test_changed_source_stops_delivery(self):
        self.queue()
        self.amend()
        self.assertStatus(410, "preview-delivery", self.shipment)
        self.assertEqual(self.call("reconcile-deliveries", self.shipment)["invalidated"],
                         [{"delivery": "delivery-b18", "reason": "answer_stale"}])

    def test_fingerprint_mismatch_does_not_acknowledge(self):
        self.queue()
        self.assertStatus(409, "acknowledge-delivery", self.shipment | {"fingerprint": "no"})
        history = self.call("delivery-history", self.shipment)
        self.assertEqual(history["deliveries"][0]["state"], "pending")

    def test_acknowledgment_is_idempotent_for_matching_live_state(self):
        self.queue()
        payload = self.call("preview-delivery", self.shipment)
        request = self.shipment | {"fingerprint": payload["fingerprint"]}
        first = self.call("acknowledge-delivery", request)
        second = self.call("acknowledge-delivery", request)
        self.assertEqual(first, second)
        self.assertEqual(first["state"], "sent")
        self.assertStatus(409, "cancel-delivery", self.shipment)

    def test_cancel_releases_channel_without_resurfacing_old_preview(self):
        self.queue()
        self.call("cancel-delivery", self.shipment)
        self.assertStatus(410, "preview-delivery", self.shipment)
        self.assertEqual(self.call("queue-delivery", self.shipment | {"delivery": "replacement"})["state"],
                         "pending")

    def test_blocked_operator_cannot_cancel_delivery(self):
        self.queue()
        self.call("block-desk", self.query | {"revision": 1})
        self.assertStatus(403, "cancel-delivery", self.shipment)

    def test_incomplete_answer_rejected_by_public_channel(self):
        self.seed()
        self.amend()
        self.build()
        self.assertStatus(409, "queue-delivery", self.shipment)

    def test_future_enqueue_not_reported_to_earlier_cycle(self):
        self.queue()
        self.assertEqual(self.call("reconcile-deliveries", self.shipment | {"at": self.stamp - 1}),
                         {"eligible": [], "invalidated": []})
