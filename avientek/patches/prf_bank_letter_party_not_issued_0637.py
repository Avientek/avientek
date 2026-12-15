"""#0637: PRFs whose Party Bank Details "Bank Letter" holds the company's
issuing-bank letter (copied in by the old Issued Bank handler) get the
party's own letter instead, or blank when the party has none. The issued
bank letter still prints from the Issued Bank account. Idempotent.
"""
import frappe


def execute():
	from avientek.avientek.doctype.payment_request_form.payment_request_form import (
		_issued_bank_letter_url,
		_party_master_bank_letter_url,
	)

	rows = frappe.db.sql(
		"""SELECT prf.name FROM `tabPayment Request Form` prf
		JOIN `tabBank Account` ba ON ba.name = prf.issued_bank
		WHERE IFNULL(prf.bank_letter, '') != '' AND prf.bank_letter = ba.bank_letter
		  AND prf.payment_type != 'Internal Transfer'""",
		pluck="name",
	)
	for name in rows:
		doc = frappe.get_doc("Payment Request Form", name)
		if (doc.bank_letter or "").strip() != _issued_bank_letter_url(doc):
			continue
		new = _party_master_bank_letter_url(doc)
		frappe.db.set_value("Payment Request Form", name, "bank_letter", new or "", update_modified=False)
		print(f"[prf_bank_letter_party_not_issued_0637] {name}: {doc.bank_letter} -> {new or '(blank)'}")
	print(f"[prf_bank_letter_party_not_issued_0637] checked {len(rows)} PRF(s)")
