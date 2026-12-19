"""Order Stage: Pipeline Order / Confirmed Order (#0645, Orders.Mea).

- Quotation: "Order Stage" sits below Expected Closing Date and is mandatory
  once Probability is 100%. It can be changed after submit.
- Sales Order: read-only copy of the Quotation's stage. To change it, change
  it on the Quotation; the change is copied to every Sales Order made from
  that Quotation.
- Delivery Note: a Sales Order whose stage is Pipeline Order cannot be
  delivered. Inter-company Sales Orders (internal customer) are not blocked,
  and returns are not blocked.

Submitted quotations that were already at 100% before this change are left
alone until someone sets a stage, so old quotes keep saving.
"""

import frappe
from frappe import _

PIPELINE_ORDER = "Pipeline Order"
CONFIRMED_ORDER = "Confirmed Order"
FIELD = "custom_order_stage"


def _is_100(value):
	return (value or "").strip() == "100%"


def validate_quotation_order_stage(doc, method=None):
	"""Hooked on Quotation validate and before_update_after_submit."""
	if not _is_100(doc.get("probabilities")) or doc.get(FIELD):
		return

	before = doc.get_doc_before_save()
	if (
		before
		and before.docstatus == 1
		and _is_100(before.get("probabilities"))
		and not before.get(FIELD)
	):
		# Submitted at 100% before Order Stage existed: do not block
		# unrelated updates on old quotes.
		return

	frappe.throw(
		_("Please select the Order Stage (Pipeline Order or Confirmed Order). It is mandatory when Probability is 100%."),
		title=_("Order Stage Required"),
	)


def _quotation_stage_for_sales_order(doc):
	quotations = {d.prevdoc_docname for d in doc.get("items") or [] if d.get("prevdoc_docname")}
	if not quotations:
		return None
	stages = set(
		frappe.get_all(
			"Quotation",
			filters={"name": ["in", list(quotations)]},
			pluck=FIELD,
		)
	)
	if PIPELINE_ORDER in stages:
		return PIPELINE_ORDER
	if CONFIRMED_ORDER in stages:
		return CONFIRMED_ORDER
	return None


def set_sales_order_stage_from_quotation(doc, method=None):
	"""Hooked on Sales Order validate: the stage always follows the Quotation."""
	if doc.get("is_internal_customer"):
		return
	stage = _quotation_stage_for_sales_order(doc)
	if stage or any(d.get("prevdoc_docname") for d in doc.get("items") or []):
		doc.set(FIELD, stage)


def sync_order_stage_to_sales_orders(doc, method=None):
	"""Hooked on Quotation on_update_after_submit: copy a changed stage to the
	Sales Orders made from this Quotation."""
	before = doc.get_doc_before_save()
	if before is not None and before.get(FIELD) == doc.get(FIELD):
		return

	sales_orders = frappe.get_all(
		"Sales Order Item",
		filters={"prevdoc_docname": doc.name, "docstatus": ["<", 2]},
		pluck="parent",
		distinct=True,
	)
	for so in set(sales_orders):
		if frappe.db.get_value("Sales Order", so, "is_internal_customer"):
			continue
		so_doc = frappe._dict(
			items=[frappe._dict(prevdoc_docname=q) for q in frappe.get_all(
				"Sales Order Item", filters={"parent": so}, pluck="prevdoc_docname", distinct=True
			) if q]
		)
		frappe.db.set_value(
			"Sales Order", so, FIELD, _quotation_stage_for_sales_order(so_doc),
			update_modified=False,
		)


def block_delivery_for_pipeline_orders(doc, method=None):
	"""Hooked on Delivery Note validate."""
	if doc.get("is_return"):
		return

	sales_orders = {d.against_sales_order for d in doc.get("items") or [] if d.get("against_sales_order")}
	blocked = []
	for so in sorted(sales_orders):
		row = frappe.db.get_value("Sales Order", so, [FIELD, "is_internal_customer"], as_dict=True)
		if row and row.get(FIELD) == PIPELINE_ORDER and not row.is_internal_customer:
			blocked.append(so)

	if blocked:
		frappe.throw(
			_("Sales Order {0} is a Pipeline Order and cannot be delivered yet. Change the Order Stage to Confirmed Order on its Quotation first.").format(
				", ".join(frappe.bold(so) for so in blocked)
			),
			title=_("Pipeline Order"),
		)
