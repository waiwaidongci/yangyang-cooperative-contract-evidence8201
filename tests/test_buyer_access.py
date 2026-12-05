from service.domain import buyer_access
from tests.business_support import DeskCase


class AccessPolicy(DeskCase):
    def grant(self, **kwargs):
        return self.call("grant-desk", {**self.case["desk"], **kwargs})

    def test_deny_precedes_allow(self):
        self.grant()
        self.assertEqual(self.call("desk-access", self.query)["audiences"], ["field"])

    def test_missing_desk_cannot_query(self):
        self.assertEqual(self.assertStatus(403, "desk-access", self.query).code, "access_inactive")

    def test_unique_groups_reject_duplicates(self):
        with self.assertRaises(ValueError):
            buyer_access.groups(["field", "field"])

    def test_future_revision_does_not_activate_early(self):
        self.grant()
        self.grant(revision=2, active_at=50, allow=["commercial"], deny=[])
        self.assertEqual(self.call("desk-access", {**self.query, "at": 49})["audiences"], ["field"])
        self.assertEqual(self.call("desk-access", {**self.query, "at": 50})["audiences"], ["commercial"])

    def test_expired_grant_does_not_resurrect_previous(self):
        self.grant()
        self.grant(revision=2, active_at=50, expires=55)
        self.assertStatus(403, "desk-access", {**self.query, "at": 55})

    def test_block_manual_release_requires_new_revision(self):
        self.grant()
        block = {**self.query, "revision": 1}
        self.assertTrue(self.call("block-desk", block)["blocked"])
        self.assertStatus(403, "desk-access", self.query)
        self.grant(revision=2)
        self.assertEqual(self.call("desk-access", self.query)["revision"], 2)

    def test_access_diff_does_not_mutate_state(self):
        self.grant()
        preview = self.call("preview-grant", {**self.query, "allow": ["other"], "deny": ["field"]})
        self.assertEqual((preview["added"], preview["removed"]), (["other"], ["field"]))
        self.assertEqual(self.call("desk-access", self.query)["audiences"], ["field"])

    def test_backdated_grant_rejected(self):
        self.grant(active_at=10)
        self.assertStatus(409, "grant-desk", self.case["desk"] | {"active_at": 9, "revision": 2})

    def test_history_orders_by_authoritative_revision(self):
        self.grant()
        self.grant(revision=2)
        response = self.call("desk-history", self.query)
        self.assertEqual([row["revision"] for row in response["policies"]], [2, 1])

    def test_version_status_reports_future_cutover_without_early_use(self):
        self.grant()
        self.grant(revision=2, active_at=50)
        prior = self.call("desk-version-status", self.query | {"at": 49})
        self.assertEqual(prior["effective"], 1)
        self.assertEqual(prior["scheduled"], {"revision": 2, "activates": 50})
        self.assertIsNone(self.call("desk-version-status", self.query | {"at": 50})["scheduled"])
