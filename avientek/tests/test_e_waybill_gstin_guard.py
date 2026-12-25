import frappe
from frappe.tests.utils import FrappeTestCase


class TestEWaybillGstinGuard(FrappeTestCase):
	"""#0651: documents of companies without a GSTIN must open."""

	def test_not_applicable_without_company_gstin(self):
		try:
			from india_compliance.gst_india.overrides import delivery_note, sales_invoice
		except ImportError:
			self.skipTest("india_compliance is not installed")

		doc = frappe._dict(doctype="Delivery Note", company_gstin=None, gst_category="Overseas")
		self.assertFalse(sales_invoice.is_e_waybill_applicable(doc))
		self.assertFalse(delivery_note.is_e_waybill_applicable(doc))
