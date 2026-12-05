import unittest

from service.domain import term_comparison


class ContractComparison(unittest.TestCase):
    def test_amount_precision(self):
        self.assertEqual(term_comparison.amount("0.0100"), "0.01")

    def test_scientific_notation_rejected(self):
        with self.assertRaises(ValueError):
            term_comparison.amount("1.4e9")

    def test_date_supplied_in_basic_iso_format_rejected(self):
        with self.assertRaises(ValueError):
            term_comparison.date_value("20261203")

    def test_equal_numeric_values_have_both_winners(self):
        rows = [{"supplier": "c", "state": "comparable", "unit": "usd", "amount": "0.4"},
                {"supplier": "d", "state": "comparable", "unit": "usd", "amount": "0.40"}]
        self.assertEqual(term_comparison.compare(rows), {"basis": "usd", "smallest": ["c", "d"]})

    def test_incompatible_units_do_not_have_lowest_value(self):
        rows = [{"supplier": "c", "state": "comparable", "unit": "usd", "amount": "1"},
                {"supplier": "d", "state": "comparable", "unit": "days", "amount": "2"}]
        self.assertEqual(term_comparison.compare(rows), {"basis": None, "smallest": []})

    def test_conflicting_same_rank_clauses_detected(self):
        options = [{"details": {"amount": "20", "unit": "days", "section": "3B"}},
                   {"details": {"amount": "30", "unit": "days", "section": "4C"}}]
        self.assertEqual(term_comparison.row_report("ink", options)["state"], "conflict")
