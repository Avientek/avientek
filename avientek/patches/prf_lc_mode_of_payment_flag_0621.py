"""#0621: the "LC" Mode of Payment was not ticked as LC, so LC PRFs never
showed the LC section or printed the LC application page. "Trust Receipt"
had both TR and LC ticked. Set each mode to its own flag and refresh the
flags on PRFs that are still in draft (submitted PRFs are left as they are).
"""

import frappe


def execute():
	if not frappe.db.has_column("Mode of Payment", "custom_is_lc"):
		return

	if frappe.db.exists("Mode of Payment", "LC"):
		frappe.db.set_value("Mode of Payment", "LC", {"custom_is_lc": 1, "custom_is_tr": 0})
	if frappe.db.exists("Mode of Payment", "Trust Receipt"):
		frappe.db.set_value("Mode of Payment", "Trust Receipt", {"custom_is_tr": 1, "custom_is_lc": 0})

	if not frappe.db.has_column("Payment Request Form", "is_lc_payment"):
		return

	lc_modes = frappe.get_all(
		"Mode of Payment", filters={"custom_is_lc": 1, "custom_is_tr": 0}, pluck="name"
	)
	if lc_modes:
		frappe.db.sql(
			"""UPDATE `tabPayment Request Form`
			SET is_tr_lc_payment = 1, is_lc_payment = 1
			WHERE docstatus = 0 AND payment_mode IN %(modes)s""",
			{"modes": tuple(lc_modes)},
		)
