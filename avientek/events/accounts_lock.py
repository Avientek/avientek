"""Accounts lock for changes made after submit (#0642).

ERPNext lets some accounting fields be edited on a submitted invoice, journal or
payment (Income/Expense Account, cost center, tax account, ...). Saving such an
edit creates a "Repost Accounting Ledger" record within the same request; the
ledger itself is then rebuilt by a background job.

The Accounts Settings lock (Accounts Frozen Upto + the role allowed to edit
frozen entries) is only checked inside that background job. When it fails
there, the job just marks the voucher "Failed": the user saw no error, the
document now shows the new account, but the ledger and P&L still show the old
one.

Checking the lock here, while the repost record is validated, stops the edit
in the user's own save, so the document and the ledger stay the same. The rule
is the same as ERPNext's own check_freezing_date: posting date on or before the
lock date needs the "Role Allowed to Set Frozen Accounts..." role (Finance
Controller), and Administrator is never exempt.
"""

import frappe
from frappe import _
from frappe.utils import formatdate, getdate


def validate_repost_against_accounts_lock(doc, method=None):
    lock_date = frappe.db.get_single_value("Accounts Settings", "acc_frozen_upto")
    if not lock_date:
        return

    modifier_role = frappe.db.get_single_value("Accounts Settings", "frozen_accounts_modifier")
    if (
        modifier_role
        and modifier_role in frappe.get_roles()
        and frappe.session.user != "Administrator"
    ):
        return

    lock_date = getdate(lock_date)
    for row in doc.get("vouchers") or []:
        if not (row.voucher_type and row.voucher_no):
            continue
        posting_date = frappe.db.get_value(row.voucher_type, row.voucher_no, "posting_date")
        if posting_date and getdate(posting_date) <= lock_date:
            frappe.throw(
                _(
                    "Accounts are locked up to {0}. {1} {2} is dated {3}, so its accounting "
                    "details cannot be changed. Only the {4} role can change entries in the "
                    "locked period."
                ).format(
                    formatdate(lock_date),
                    _(row.voucher_type),
                    frappe.bold(row.voucher_no),
                    formatdate(posting_date),
                    frappe.bold(modifier_role or _("Finance Controller")),
                ),
                title=_("Accounts Locked"),
            )
