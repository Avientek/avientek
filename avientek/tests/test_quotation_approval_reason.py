"""#0650: the approver must see why a Quotation needs Level 1 / Level 2."""
import unittest

import frappe

from avientek.api.quotation_approval_reason import build_approval_reasons


def brand(name, new, std, status, **kw):
	row = dict(brand=name, margin_percent=new, std_margin_percent=std, approval_status=status,
		margin=100, total_selling=1000, total_cost=900)
	row.update(kw)
	return frappe._dict(row)


def quote(brands, auto=0, l1=0, **kw):
	return frappe._dict(custom_quotation_brand_summary=brands, custom_auto_approve_ok=auto,
		custom_level_1_approve_ok=l1, currency="USD", items=[], **kw)


class TestApprovalReason(unittest.TestCase):
	def levels(self, doc):
		return [(r["level"], r["text"]) for r in build_approval_reasons(doc)["reasons"]]

	def test_ticket_example_two_brands(self):
		doc = quote([brand("Crestron", 22, 30, "LEVEL_1"), brand("Sennheiser", 5, 20, "LEVEL_2"),
			brand("SMART", 30, 16, "APPROVED")])
		got = self.levels(doc)
		self.assertEqual([g[0] for g in got], [1, 2])
		self.assertIn("Crestron", got[0][1])
		self.assertIn("24", got[0][1])  # 80% of 30
		self.assertIn("Sennheiser", got[1][1])
		self.assertIn("12", got[1][1])  # 60% of 20
		self.assertEqual(build_approval_reasons(doc)["level"], 2)

	def test_incentive_only(self):
		"""QN-FZCO-26-01407: margins fine, incentive alone forces Level 2."""
		doc = quote([brand("Hisense", 12.4071, 15, "APPROVED")],
			custom_incentive_=6.2588, custom_incentive_amount=255.61)
		got = self.levels(doc)
		self.assertEqual(len(got), 1)
		self.assertEqual(got[0][0], 2)
		self.assertIn("255.61", got[0][1])
		self.assertTrue(build_approval_reasons(doc)["margins_ok"])

	def test_item_incentive(self):
		doc = quote([])
		doc["items"] = [frappe._dict(custom_incentive_=2), frappe._dict(custom_incentive_=0)]
		self.assertEqual([g[0] for g in self.levels(doc)], [2])

	def test_loss(self):
		got = self.levels(quote([brand("X", -5, 10, "LEVEL_2", margin=-50)]))
		self.assertIn("below cost", got[0][1])

	def test_zero_selling(self):
		got = self.levels(quote([brand("X", 0, 10, "LEVEL_2", margin=-900, total_selling=0)]))
		self.assertIn("selling amount is zero", got[0][1])

	def test_selling_at_cost(self):
		got = self.levels(quote([brand("X", -0.0006, 25, "LEVEL_2", margin=-0.0027)]))
		self.assertIn("same as cost", got[0][1])

	def test_level_1_only(self):
		self.assertEqual(build_approval_reasons(quote([brand("X", 7, 10, "LEVEL_1")], l1=1))["level"], 1)

	def test_flag_without_margin_or_incentive(self):
		got = self.levels(quote([brand("X", 12, 10, "APPROVED")]))
		self.assertEqual(got[0][0], 2)
		self.assertIn("Probability", got[0][1])

	def test_nothing_requires_approval(self):
		out = build_approval_reasons(quote([brand("X", 12, 10, "APPROVED")], auto=1, l1=1))
		self.assertEqual((out["level"], out["reasons"]), (0, []))
