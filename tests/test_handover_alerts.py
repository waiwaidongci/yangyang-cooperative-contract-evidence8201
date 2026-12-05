"""Lowest-price payment handover subscriptions and revision-aware notices."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.errors import ServiceError

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure


def clause(supplier, amount, section=None, priority=0):
    return {
        "supplier": supplier,
        "kind": "payment",
        "unit": "usd",
        "amount": amount,
        "starts": "2026-01-01",
        "ends": "2027-01-01",
        "priority": priority,
        "section": section or f"{supplier} payment",
    }


class HandoverCase(unittest.TestCase):
    def setUp(self):
        location = TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.path = Path(location.name) / "handover.db"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.at = 1000
        self.desk = {"desk": "operator", "revision": 1, "allow": ["field"], "deny": []}
        self.query = {"suppliers": ["alpha", "beta", "gamma"], "kind": "payment",
                      "as_of": "2026-06-01"}
        self.subscription = {"subscription": "price-watch", "desk": "operator",
                             "at": self.at, "query": self.query}

    def call(self, action, data, token=None):
        return self.app.dispatch(action, data, token)[0]

    def seed(self, *sources):
        self.call("grant-desk", self.desk)
        for source, version, terms in sources:
            self.call("publish-source", {
                "source": source, "version": version, "caption": source,
                "effective": 0, "expires": None, "audience": "field",
                "details": terms,
            })

    def subscribe(self, **patch):
        return self.call("subscribe-handover", self.subscription | patch)

    def refresh(self, **patch):
        return self.call("refresh-handover", {"desk": "operator", "at": self.at} | patch)

    def revise(self, revision, kind="split", **patch):
        return self.call("record-handover-revision", {
            "desk": "operator", "at": self.at, "subscription": "price-watch",
            "revision": revision, "kind": kind,
        } | patch)

    def sign(self, receipt, at=None):
        return self.call("acknowledge-handover",
                         {"desk": "operator", "at": at or self.at, "receipt": receipt})

    def read(self, receipt, at=None):
        return self.call("read-handover",
                         {"desk": "operator", "at": at or self.at, "receipt": receipt})


class SubscriptionBasics(HandoverCase):
    def test_seed_roster_and_first_notice(self):
        self.seed(("alpha-price", 1, clause("alpha", "10.00")),
                  ("beta-price", 1, clause("beta", "20.00")),
                  ("gamma-price", 1, clause("gamma", "30.00")))
        self.assertEqual(self.subscribe()["roster"], ["alpha"])
        self.assertEqual(self.refresh()["notices"], [])

        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25.00"),
        })
        changed = self.refresh()
        self.assertEqual(changed["subscriptions"][0]["roster"], ["beta"])
        self.assertEqual(len(changed["notices"]), 1)
        notice = changed["notices"][0]
        self.assertEqual((notice["from_roster"], notice["to_roster"]), (["alpha"], ["beta"]))
        self.assertEqual(notice["status"], "pending")

    def test_tied_minimum_includes_every_supplier(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "10.00")),
                  ("gamma-price", 1, clause("gamma", "30")))
        self.assertEqual(self.subscribe()["roster"], ["alpha", "beta"])
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "11"),
        })
        notice, = self.refresh()["notices"]
        self.assertEqual(notice["to_roster"], ["beta"])

    def test_non_usd_or_privileged_quotes_are_ignored(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")))
        self.call("publish-source", {
            "source": "beta-terms", "version": 1, "caption": "beta",
            "effective": 0, "expires": None, "audience": "commercial",
            "details": clause("beta", "1"),
        })
        self.assertEqual(self.subscribe()["roster"], ["alpha"])
        self.assertEqual(self.refresh()["notices"], [])

    def test_only_payment_subscriptions_and_known_desk(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")))
        bad = self.subscription | {"query": self.query | {"kind": "termination"}}
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as caught:
            self.call("subscribe-handover", bad)
        self.assertEqual(caught.exception.status, 422)


class LateRevisionSplit(HandoverCase):
    def setUp(self):
        super().setUp()
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        # Original handover: alpha replaced by beta.
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        self.original, = self.refresh()["notices"]

    def test_unsigned_original_is_replaced_by_both_steps(self):
        revised = self.revise("split-1", steps=[["gamma"], ["beta"]])
        self.assertEqual(revised["outcome"], "split")
        self.assertEqual([item["receipt"] for item in revised["notices"]],
                         ["price-watch-2", "price-watch-3"])
        self.assertEqual([(item["from_roster"], item["to_roster"])
                          for item in revised["notices"]],
                         [(["alpha"], ["gamma"]), (["gamma"], ["beta"])])
        self.assertEqual(revised["roster"], ["beta"])
        history = self.read(self.original["receipt"])["notices"]
        self.assertEqual([item["status"] for item in history], ["withdrawn", "pending", "pending"])

    def test_signed_original_is_kept_and_correction_is_delivered(self):
        self.sign(self.original["receipt"])
        revised = self.revise("split-2", steps=[["gamma"], ["beta"]])
        self.assertEqual(revised["outcome"], "correction")
        correction, = revised["notices"]
        self.assertEqual(correction["kind"], "correction")
        self.assertEqual(correction["to_roster"], ["beta"])
        self.assertEqual(correction["detail"]["path"], [["alpha"], ["gamma"], ["beta"]])
        self.assertEqual(self.read(self.original["receipt"])["notices"][0]["status"], "signed")

    def test_duplicate_revision_is_idempotent_but_conflict_is_rejected(self):
        first = self.revise("split-3", steps=[["gamma"], ["beta"]])
        again = self.revise("split-3", steps=[["gamma"], ["beta"]])
        self.assertTrue(again["duplicate"])
        self.assertEqual(first["notices"], again["notices"])
        self.assertEqual(len(self.refresh()["notices"]), 0)
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as caught:
            self.revise("split-3", steps=[["gamma"], ["gamma"]])
        self.assertEqual(caught.exception.status, 409)


class RestoreOriginal(HandoverCase):
    def setUp(self):
        super().setUp()
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        self.original, = self.refresh()["notices"]
        self.split = self.revise("split-a", steps=[["gamma"], ["beta"]])

    def test_unsigned_correction_is_withdrawn(self):
        restored = self.revise("restore-a", kind="restore")
        self.assertEqual(restored["outcome"], "withdrawn")
        branch = self.read(self.original["receipt"])["notices"]
        self.assertEqual([item["status"] for item in branch], ["pending", "withdrawn", "withdrawn"])
        self.assertEqual(restored["roster"], ["beta"])
        self.assertEqual(self.refresh()["notices"], [])

    def test_signed_correction_gets_restoration_notice(self):
        self.sign(self.split["notices"][0]["receipt"])
        restored = self.revise("restore-b", kind="restore")
        self.assertEqual(restored["outcome"], "restored")
        correction, = restored["notices"]
        self.assertEqual((correction["kind"], correction["to_roster"]),
                         ("correction", ["beta"]))
        self.assertEqual(restored["roster"], ["beta"])


class ConcurrencyAndRetries(HandoverCase):
    def test_refresh_is_idempotent_with_same_input(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        self.assertEqual(len(self.refresh()["notices"]), 1)
        self.assertEqual(self.refresh()["notices"], [])

    def test_acknowledge_is_idempotent(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        notice, = self.refresh()["notices"]
        first = self.sign(notice["receipt"])
        second = self.sign(notice["receipt"])
        self.assertEqual(first, second)

    def test_concurrent_sign_and_revision_use_the_committed_order(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        notice, = self.refresh()["notices"]
        request = {"desk": "operator", "at": self.at, "subscription": "price-watch",
                   "revision": "split-late", "kind": "split",
                   "steps": [["gamma"], ["beta"]]}
        def sign_or_error():
            try:
                return self.sign(notice["receipt"])
            except ServiceError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as pool:
            sign_future = pool.submit(sign_or_error)
            revision_future = pool.submit(self.call, "record-handover-revision", request)
            signed = sign_future.result()
            revised = revision_future.result()
        # SQLite serializes the two writers; the earlier commit governs what the
        # later action sees, and the outcome must be one of the two valid orders.
        if isinstance(signed, ServiceError):
            self.assertEqual((signed.status, signed.code), (409, "receipt_withdrawn"))
            self.assertEqual(revised["outcome"], "split")
        else:
            self.assertEqual(revised["outcome"], "correction")
            self.assertEqual(revised["notices"][0]["kind"], "correction")
        retried = self.call("record-handover-revision", request)
        self.assertTrue(retried["duplicate"])
        self.assertEqual(retried["notices"], revised["notices"])
        self.assertEqual(retried["outcome"], revised["outcome"])


class ReceiptLookup(HandoverCase):
    def test_receipt_reads_current_handover_after_revision(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        original, = self.refresh()["notices"]
        revised = self.revise("split-c", steps=[["gamma"], ["beta"]])
        current = self.read(original["receipt"])
        self.assertEqual(current["subscription"], "price-watch")
        self.assertEqual(current["roster"], revised["roster"])
        self.assertEqual(current["current"]["receipt"], revised["notices"][-1]["receipt"])

    def test_unknown_receipt_does_not_leak(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")))
        self.subscribe()
        with self.assertRaises(ServiceError) as caught:
            self.read("nope")
        self.assertEqual(caught.exception.status, 404)

    def test_sign_before_issue_is_rejected(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        notice, = self.refresh()["notices"]
        with self.assertRaises(ServiceError) as caught:
            self.sign(notice["receipt"], at=self.at - 1)
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, "acknowledge_backdated"))
        self.assertEqual(self.read(notice["receipt"])["notices"][0]["status"], "pending")

    def test_new_handover_retires_unseen_pending_notice(self):
        self.seed(("alpha-price", 1, clause("alpha", "10")),
                  ("beta-price", 1, clause("beta", "20")))
        self.subscribe()
        self.call("publish-source", {
            "source": "alpha-price", "version": 2, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "25"),
        })
        first, = self.refresh()["notices"]
        self.call("publish-source", {
            "source": "alpha-price", "version": 3, "caption": "alpha",
            "effective": 0, "expires": None, "audience": "field",
            "details": clause("alpha", "15"),
        })
        second = self.refresh()
        self.assertEqual(second["subscriptions"][0]["superseded"], [first["receipt"]])
        self.assertEqual(len(second["notices"]), 1)
        with self.assertRaises(ServiceError) as caught:
            self.sign(first["receipt"])
        self.assertEqual(caught.exception.code, "receipt_withdrawn")
        current = self.read(first["receipt"])
        self.assertEqual(current["current"]["receipt"], second["notices"][0]["receipt"])
