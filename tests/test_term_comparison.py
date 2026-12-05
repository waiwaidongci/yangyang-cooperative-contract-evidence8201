from service.domain import term_comparison
from tests.business_support import DeskCase


class EvidenceSearch(DeskCase):
    def search(self, **patch):
        return self.call(self.case["query_action"], self.query | patch)

    def assertReport(self, expected, report):
        for key, value in expected.items():
            self.assertEqual(report[key], value, key)

    def test_judgment_carries_versioned_citations(self):
        self.seed()
        match = self.search()
        self.assertReport(self.case["result"], match["report"])
        self.assertEqual(match["citations"][0]["version"], 1)
        self.assertEqual(match["source_generation"], len(self.case["sources"]))

    def test_canary_query_covers_uncertainty_or_alternate_route(self):
        self.seed()
        payload = self.case["query"] | self.case["canary_query"]
        self.assertReport(self.case["canary_result"], self.search(query=payload)["report"])

    def test_source_switch_changes_result_immediately(self):
        self.seed()
        self.amend()
        self.assertReport(self.case["after"], self.search()["report"])

    def test_audience_filter_removes_hidden_material(self):
        self.seed()
        self.call("grant-desk", self.case["desk"] | {"revision": 2, "allow": ["commercial"], "deny": []})
        self.assertEqual(self.search()["citations"], [])

    def test_expiry_hides_current_revisions(self):
        self.seed()
        self.assertEqual(self.search(at=self.case["source"]["expires"])["citations"], [])

    def test_query_parsing_does_not_mutate_caller(self):
        initial = self.case["query"].copy()
        term_comparison.request(self.query)
        self.assertEqual(self.case["query"], initial)

    def test_bad_query_shape(self):
        self.seed()
        self.assertStatus(422, self.case["query_action"], {**self.query, "query": []})

    def test_additional_revision_in_other_group_does_not_leak(self):
        self.seed()
        hidden = self.case["source"] | {"source": "private", "audience": "commercial"}
        self.call("publish-source", hidden)
        self.assertNotIn("private", {item["id"] for item in self.search()["citations"]})
