"""#0631: "Void this Draft" on Stock Entry (same rules as Delivery Note).

- void only on Draft, one-way (cannot be un-voided), reason required
- a voided draft cannot be edited or submitted
"""
import frappe
from frappe import _
from frappe.utils import now_datetime

def validate_void_state(doc, method=None):
	"""before_save: enforce void rules and stamp who/when."""
	new_void = bool(int(doc.get("custom_is_void") or 0))
	old_void = False
	if not doc.is_new():
		old_void = bool(int(frappe.db.get_value("Stock Entry", doc.name, "custom_is_void") or 0))

	if old_void and not new_void:
		frappe.throw(_("A voided Stock Entry cannot be un-voided. Use Duplicate to create a new one."))

	if old_void:
		frappe.throw(_("This Stock Entry is voided and cannot be changed."))

	if new_void and doc.docstatus != 0:
		frappe.throw(_("Only Draft Stock Entries can be voided."))

	if new_void and not old_void:
		if not (doc.get("custom_void_reason") or "").strip():
			frappe.throw(_("Void Reason is required to void this Stock Entry."))
		doc.custom_voided_on = now_datetime()
		doc.custom_voided_by = frappe.session.user


def block_submit_when_voided(doc, method=None):
	"""before_submit: a voided draft can never be submitted."""
	if bool(int(doc.get("custom_is_void") or 0)):
		frappe.throw(_("Voided Stock Entry cannot be submitted. Use Duplicate to create a new one."))


@frappe.whitelist()
def void_draft(name, reason):
	"""Void a Draft Stock Entry. Needs write access only (Stock Users have
	no delete right), so the draft is closed without a gap in numbering."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Void Reason is required."))
	doc = frappe.get_doc("Stock Entry", name)
	doc.check_permission("write")
	if doc.docstatus != 0:
		frappe.throw(_("Only Draft Stock Entries can be voided."))
	if int(doc.get("custom_is_void") or 0):
		return doc.name
	doc.custom_is_void = 1
	doc.custom_void_reason = reason
	# ignore_validate also skips before_save hooks, so stamp here.
	doc.custom_voided_on = now_datetime()
	doc.custom_voided_by = frappe.session.user
	doc.flags.ignore_mandatory = True
	doc.flags.ignore_validate = True
	doc.save()
	return doc.name
