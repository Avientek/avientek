"""#0640 follow-up for AV SOUQ ELECTRONICS TRADING FZCO (AVSQ).

1. On company creation ERPNext picked the first matching account of the
   copied chart for some defaults (income = Sales GST, inventory = Demo
   Stock, cash = Petty Cash KSA, bank = OCBC SGD, accumulated depreciation
   = ROU asset). Set them as on Avientek FZCO. Only while AVSQ has no
   ledger entries.
2. Add the registered company address from the trade licence.
"""

import frappe

COMPANY = "AV SOUQ ELECTRONICS TRADING FZCO"
ABBR = "AVSQ"

DEFAULTS = {
	"default_income_account": f"3-01-01-02 - SALES (VAT) - {ABBR}",
	"default_inventory_account": f"1-03-01-01 - Stock-in-Trade - {ABBR}",
	"default_cash_account": f"1-03-05-01 - Cash - {ABBR}",
}
CLEAR = ("default_bank_account", "accumulated_depreciation_account")  # blank on Avientek FZCO


def execute():
	if not frappe.db.exists("Company", COMPANY):
		return
	_fix_defaults()
	_add_address()
	frappe.db.commit()


def _fix_defaults():
	if frappe.db.exists("GL Entry", {"company": COMPANY}):
		return
	update = {}
	for field, account in DEFAULTS.items():
		if frappe.db.exists("Account", account) and frappe.db.get_value("Company", COMPANY, field) != account:
			update[field] = account
	for field in CLEAR:
		if frappe.db.get_value("Company", COMPANY, field):
			update[field] = None
	if update:
		frappe.db.set_value("Company", COMPANY, update)


def _add_address():
	exists = frappe.get_all(
		"Dynamic Link",
		filters={"link_doctype": "Company", "link_name": COMPANY, "parenttype": "Address"},
		limit=1,
	)
	if exists:
		return
	frappe.get_doc({
		"doctype": "Address",
		"address_title": COMPANY,
		"address_type": "Office",
		"address_line1": "Unit No. 393, DMCC Business Centre, Level No. 5",
		"address_line2": "Jewellery & Gemplex 2",
		"city": "Dubai",
		"state": "Dubai",
		"country": "United Arab Emirates",
		"phone": "+971 55 777 7329",
		"is_your_company_address": 1,
		"is_primary_address": 1,
		"links": [{"link_doctype": "Company", "link_name": COMPANY}],
	}).insert(ignore_permissions=True)
