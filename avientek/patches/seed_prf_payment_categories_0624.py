"""#0624: default Payment Categories for the Payment Request Form."""

import frappe

_CATEGORIES = (
	"Supplier Payment", "Logistics Payment", "Duty Payment", "Tax Payment",
	"Marketing Payment", "Admin", "Expense Claim",
)


def execute():
	frappe.reload_doc("avientek", "doctype", "prf_payment_category")
	for name in _CATEGORIES:
		if not frappe.db.exists("PRF Payment Category", name):
			frappe.get_doc({
				"doctype": "PRF Payment Category", "category_name": name, "enabled": 1,
			}).insert(ignore_permissions=True)
