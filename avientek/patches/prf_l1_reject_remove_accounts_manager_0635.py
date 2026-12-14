"""#0635: Accounts Manager must not Reject a PRF at "Approved Level 1".

Jithin 2026-12-11 (AVLTD-02180): a PRF already approved at Level 1 was
rejected by the authorising user (Accounts Manager role). Only the Level 1
approver (Finance Manager) or Level 2 approvers (General Manager / Director)
may reject it; Finance Controller keeps its Cancel action at every level.

create_payment_request_workflow runs once per site, so its seeder change
never reaches prod on its own. This patch removes the live transition row.
Idempotent.
"""
import frappe

WORKFLOW = "Payment Request Form Approval"


def execute():
	if not frappe.db.exists("Workflow", WORKFLOW):
		return
	wf = frappe.get_doc("Workflow", WORKFLOW)
	keep = [
		t for t in wf.transitions
		if not (t.state == "Approved Level 1" and t.action == "Reject" and t.allowed == "Accounts Manager")
	]
	if len(keep) == len(wf.transitions):
		print("[prf_l1_reject_remove_accounts_manager_0635] nothing to remove")
		return
	wf.transitions = keep
	for i, t in enumerate(wf.transitions, 1):
		t.idx = i
	wf.flags.ignore_permissions = True
	wf.save()
	print("[prf_l1_reject_remove_accounts_manager_0635] removed Accounts Manager Reject at Approved Level 1")
