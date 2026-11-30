"""#0613 (Accounts KSA): paid Expense Claims shown again as outstanding in
the Accounts Payable report.

The KSA ledger was rebuilt on 10-Jun-2026 (Repost Accounting Ledger). For
Expense Claims the rebuild wrote a NEW Payment Ledger Entry but left the
original one live, so each claim is counted twice (e.g. HR-EXP-2025-00001:
claim 584.05 + 584.05 = 1,168.10 against one payment of 584.05). The
Accounts Payable report reads the Payment Ledger, the GL is correct.

For every Expense Claim that has more than one live, identical claim row
(same claim, account, party, amount), keep the newest and mark the older
ones delinked, which is how ERPNext itself retires replaced rows. Only the
claim's own rows are touched; payments are left alone. No GL change.
Idempotent.
"""
import frappe


def execute():
	groups = frappe.db.sql(
		"""
		SELECT voucher_no, account, party, amount, COUNT(*) n
		FROM `tabPayment Ledger Entry`
		WHERE voucher_type = 'Expense Claim' AND against_voucher_type = 'Expense Claim'
		  AND against_voucher_no = voucher_no AND delinked = 0 AND docstatus = 1
		GROUP BY voucher_no, account, party, amount
		HAVING n > 1
		""",
		as_dict=True,
	)
	retired = 0
	for g in groups:
		rows = frappe.get_all(
			"Payment Ledger Entry",
			filters={
				"voucher_type": "Expense Claim", "voucher_no": g.voucher_no,
				"against_voucher_type": "Expense Claim", "against_voucher_no": g.voucher_no,
				"account": g.account, "party": g.party, "amount": g.amount,
				"delinked": 0, "docstatus": 1,
			},
			pluck="name",
			order_by="creation desc",
		)
		for name in rows[1:]:
			frappe.db.set_value("Payment Ledger Entry", name, "delinked", 1, update_modified=False)
			retired += 1
	if retired:
		print(f"[#0613] {retired} duplicate Payment Ledger rows retired on {len(groups)} Expense Claims")
