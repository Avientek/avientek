from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from avientek.events.sales_invoice import clear_unused_discount_dates

BANKS = {"BANK-A": "Company A", "BANK-B": "Company B", "BANK-NO-COMPANY": None}


class TestIssuedBankCompany(FrappeTestCase):
	def check(self, bank, docstatus=0, changed=True):
		doc = frappe.new_doc("Payment Request Form")
		doc.update({"company": "Company A", "issued_bank": bank, "docstatus": docstatus})
		with (
			patch.object(frappe.db, "get_value", side_effect=lambda dt, name, field: BANKS[name]),
			patch.object(doc, "has_value_changed", return_value=changed),
		):
			doc._validate_issued_bank_company()

	def test_bank_of_another_company_is_refused(self):
		self.assertRaises(frappe.ValidationError, self.check, "BANK-B")
		self.assertRaises(frappe.ValidationError, self.check, "BANK-B", docstatus=1)

	def test_allowed_banks(self):
		self.check("BANK-A")
		self.check("BANK-NO-COMPANY")
		self.check(None)

	def test_submitted_prf_with_an_unchanged_bank_is_not_blocked(self):
		self.check("BANK-B", docstatus=1, changed=False)

	def test_draft_with_an_unchanged_wrong_bank_is_refused(self):
		self.assertRaises(frappe.ValidationError, self.check, "BANK-B", changed=False)


class TestUnusedDiscountDates(FrappeTestCase):
	def schedule(self, **row):
		doc = frappe.new_doc("Sales Invoice")
		doc.append("payment_schedule", {"due_date": "2026-12-30", "discount_date": "2026-12-31", **row})
		clear_unused_discount_dates(doc)
		return doc

	def test_due_date_before_invoice_date_is_accepted_without_a_discount(self):
		doc = self.schedule()
		self.assertIsNone(doc.payment_schedule[0].discount_date)
		doc.validate_payment_schedule_dates()

	def test_a_real_discount_keeps_its_date_and_the_check(self):
		doc = self.schedule(discount=5)
		self.assertEqual(str(doc.payment_schedule[0].discount_date), "2026-12-31")
		self.assertRaises(frappe.ValidationError, doc.validate_payment_schedule_dates)

	def test_hook_is_registered(self):
		hooks = frappe.get_hooks("doc_events")["Sales Invoice"]["before_validate"]
		self.assertIn("avientek.events.sales_invoice.clear_unused_discount_dates", hooks)
