"""#0631 (Jithin): let users cancel a Draft Stock Entry.

Frappe only cancels submitted documents, and Stock Users cannot delete.
Same "Void Draft" fields as the Delivery Note (add_dn_void_fields): the
draft keeps its number, shows red "Cancelled (Voided)" and can no
longer be edited or submitted.
"""
import copy

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from avientek.patches.add_dn_void_fields import _FIELDS as _DN_FIELDS


def execute():
	fields = copy.deepcopy(_DN_FIELDS)
	for f in fields:
		if f["fieldname"] == "custom_is_void":
			f["description"] = (
				"Mark this Draft as voided (cancelled). The Stock Entry stays "
				"with its original number and can no longer be edited or submitted."
			)
	create_custom_fields({"Stock Entry": fields}, ignore_validate=True)
	frappe.clear_cache(doctype="Stock Entry")
