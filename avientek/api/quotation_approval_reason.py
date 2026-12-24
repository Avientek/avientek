"""#0650: tell the approver why a Quotation needs Level 1 / Level 2 approval.

The decision itself is made by `set_margin_flags` (events/quotation.py). This
only explains the result it stored: the approval status of each brand, the
incentive, and the two approve-ok flags. Nothing is recalculated or saved.
"""
import frappe
from frappe import _
from frappe.utils import cint, flt


@frappe.whitelist()
def get_approval_reasons(quotation):
	doc = frappe.get_doc("Quotation", quotation)
	doc.check_permission("read")
	return build_approval_reasons(doc)


def build_approval_reasons(doc):
	reasons = []
	for row in doc.get("custom_quotation_brand_summary") or []:
		if row.approval_status == "LEVEL_1":
			reasons.append(_reason(1, _(
				"{0}: margin {1}% is less than {2}% (80% of the standard margin {3}%)."
			).format(row.brand, _n(row.margin_percent), _n(0.8 * flt(row.std_margin_percent)),
				_n(row.std_margin_percent))))
		elif row.approval_status == "LEVEL_2":
			reasons.append(_reason(2, _level_2_brand_text(row)))
	margins_ok = not reasons

	incentive = _incentive_text(doc)
	if incentive:
		reasons.append(_reason(2, incentive))

	auto_ok = cint(doc.get("custom_auto_approve_ok"))
	needs_l2 = not auto_ok and not cint(doc.get("custom_level_1_approve_ok"))
	if needs_l2 and not any(r["level"] == 2 for r in reasons):
		# The stored flags still say Level 2. The other rule in set_margin_flags is
		# the Probability / Closing Date change, which is not stored on the quote;
		# the flags can also be left from earlier prices.
		reasons.append(_reason(2, _(
			"Marked for Level 2 by a change in Probability or Expected Closing Date, or by earlier prices."
		)))

	return {
		"level": max([r["level"] for r in reasons], default=0),
		"margins_ok": margins_ok,
		"reasons": reasons,
	}


def _reason(level, text):
	return {"level": level, "text": text}


def _n(value):
	return "{:g}".format(round(flt(value), 2))


def _level_2_brand_text(row):
	if flt(row.total_selling) <= 0 and flt(row.total_cost) > 0:
		return _("{0}: selling amount is zero but there is a cost.").format(row.brand)
	if flt(row.margin) < 0:
		if not round(flt(row.margin_percent), 2):
			return _("{0}: selling price is the same as cost (no margin).").format(row.brand)
		return _("{0}: selling price is below cost (margin {1}%).").format(row.brand, _n(row.margin_percent))
	return _("{0}: margin {1}% is less than {2}% (60% of the standard margin {3}%).").format(
		row.brand, _n(row.margin_percent), _n(0.6 * flt(row.std_margin_percent)), _n(row.std_margin_percent)
	)


def _incentive_text(doc):
	"""Same three inputs as `_incentive_applied_reason` in events/quotation.py."""
	pct, amount = flt(doc.get("custom_incentive_")), flt(doc.get("custom_incentive_amount"))
	if pct > 0 or amount > 0:
		parts = []
		if pct > 0:
			parts.append(f"{_n(pct)}%")
		if amount > 0:
			parts.append("{0} {1:,.2f}".format(doc.get("currency") or "", amount).strip())
		return _("Incentive is given ({0}).").format(", ".join(parts))
	rows = sum(1 for item in doc.get("items") or [] if flt(item.get("custom_incentive_")) > 0)
	if rows:
		return _("Incentive is given on {0} item(s).").format(rows)
	return None
