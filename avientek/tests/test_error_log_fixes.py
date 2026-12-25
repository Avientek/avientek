import io
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject

from avientek.api.quotation_access import _set_only_permitted_company
from avientek.avientek.doctype.payment_request_form import payment_request_form as prf


def _pdf(broken_bookmark=False, pages=2):
	w = PdfWriter()
	for _i in range(pages):
		w.add_blank_page(200, 200)
	if broken_bookmark:
		# /XYZ takes 3 values, this one has 4
		dest = ArrayObject(
			[w.pages[0].indirect_reference, NameObject("/XYZ"), *[NumberObject(n) for n in (0, 0, 0, 0)]]
		)
		names = DictionaryObject({NameObject("/Names"): ArrayObject([TextStringObject("a"), dest])})
		w._root_object[NameObject("/Names")] = DictionaryObject({NameObject("/Dests"): names})
	out = io.BytesIO()
	w.write(out)
	return out.getvalue()


class TestErrorLogFixes(FrappeTestCase):
	def test_broken_bookmark_does_not_stop_the_combined_pdf(self):
		with self.assertRaises(ValueError):
			PdfWriter().append(io.BytesIO(_pdf(broken_bookmark=True)))

		merger = PdfWriter()
		for data in (_pdf(), _pdf(broken_bookmark=True, pages=3), _pdf(pages=1)):
			prf._append_pdf(merger, data)
		out = io.BytesIO()
		merger.write(out)
		self.assertEqual(len(PdfReader(out).pages), 6)

	def test_placeholder_reference_uses_reference_name(self):
		row = frappe._dict(reference_doctype="Debit Note", reference_name="DRN-1")
		real = {"DRN-1", "PINV-1"}
		with patch.object(prf.frappe.db, "exists", side_effect=lambda dt, name: name in real):
			for given, expected in (("Standalone Return", "DRN-1"), ("", "DRN-1"), ("PINV-1", "PINV-1")):
				self.assertEqual(prf._resolve_ref_name(row, "Purchase Invoice", given), expected)
			row.reference_name = "supplier bill 5"
			self.assertEqual(prf._resolve_ref_name(row, "Purchase Invoice", "gone"), "gone")

	def test_trends_chart_company(self):
		def company(report, permitted, default=None, filters=None):
			filters = filters or {}
			with (
				patch("frappe.defaults.get_user_default", return_value=default),
				patch(
					"frappe.permissions.get_user_permissions",
					autospec=True,
					return_value={"Company": [{"doc": c} for c in permitted]},
				),
			):
				_set_only_permitted_company(report, filters)
			return filters.get("company")

		self.assertEqual(company("Sales Order Trends", ["A"]), "A")
		self.assertIsNone(company("Sales Order Trends", ["A", "B"]))
		self.assertIsNone(company("Sales Order Trends", ["A"], default="A"))
		self.assertIsNone(company("General Ledger", ["A"]))
		self.assertEqual(company("Sales Order Trends", ["A"], filters={"company": "C"}), "C")
