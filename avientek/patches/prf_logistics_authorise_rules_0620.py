"""#0620 (Jithin): PRFs with Department = Logistics for LLC and FZCO must be
authorised by Akhil Sathyan (Logistics Manager, as@avientek.com).

Creates one PRF Approval Rule per company: requesting department = that
company's Logistics department, Level 1 (Pending Authorisation ->
Authorised) = as@avientek.com. Later approval levels are not part of the
rule, so Finance's steps are unchanged. Other PRFs are not affected.
Skipped if the user or a department does not exist; idempotent."""
import frappe

APPROVER = "as@avientek.com"
RULES = (
	("Logistics PRF - LLC - Akhil", "Avientek Electronics Trading L.L.C", "logistic - AETL"),
	("Logistics PRF - FZCO - Akhil", "Avientek FZCO", "Logistics - A"),
)


def execute():
	if not frappe.db.exists("User", APPROVER) or not frappe.db.exists("DocType", "PRF Approval Rule"):
		return
	for rule_name, company, department in RULES:
		if not (frappe.db.exists("Company", company) and frappe.db.exists("Department", department)):
			continue
		if frappe.db.exists("PRF Approval Rule", {"rule_name": rule_name}):
			continue
		frappe.get_doc({
			"doctype": "PRF Approval Rule",
			"rule_name": rule_name,
			"priority": 10,
			"is_active": 1,
			"company": company,
			"requesting_department": department,
			"on_empty_chain": "Fall Through",
			"allow_self_approval": 0,
			"approval_chain": [{"level": 1, "approver_type": "User", "approver_user": APPROVER}],
		}).insert(ignore_permissions=True)
