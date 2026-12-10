"""#0625: "Get Items From" missing on new / amended Sales Invoices.

ksa_compliance 0.63 added `frappe.has_permission(doctype, doc=invoice_id,
throw=True)` to get_zatca_integration_status. Its Sales Invoice /
Payment Entry form script calls this on every refresh, also for an
unsaved document ("new-sales-invoice-..."), which does not exist in the
database. For any user except Administrator that raises "not found", the
async refresh handler rejects, and the rest of the form refresh stops,
so ERPNext never adds the Get Items From buttons.

An unsaved document has no ZATCA status, so answer "" for it and keep
the app's own behaviour (including its permission check) for saved ones.
"""
import frappe

_DOCTYPES = ("Sales Invoice", "POS Invoice", "Payment Entry")


@frappe.whitelist()
def get_zatca_integration_status(invoice_id: str, doctype: str):
	if doctype not in _DOCTYPES:
		frappe.throw(frappe._("Invalid document type"))

	if not invoice_id or not frappe.db.exists(doctype, invoice_id):
		frappe.response["integration_status"] = ""
		return

	from ksa_compliance.ksa_compliance.doctype.sales_invoice_additional_fields.sales_invoice_additional_fields import (
		get_zatca_integration_status as _original,
	)

	return _original(invoice_id=invoice_id, doctype=doctype)
