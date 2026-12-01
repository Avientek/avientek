import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt


def strip_quotation_optional_items(doc, method=None):
    """Remove SO Item rows whose source Quotation Item belongs to the
    `custom_service_items` table (Quotation's "Optional Items" section).

    Frappe's get_mapped_doc iterates *every* table on the source whose
    doctype matches the table_map key. Because the avientek custom field
    `Quotation.custom_service_items` is also a `Quotation Item` table,
    rows from there get merged into Sales Order's items table alongside
    the regular `items` rows. Optional Items are quote-time-only — they
    must not flow into a Sales Order.

    Runs on before_save for new SOs only. Identifies offending rows by
    looking up the source Quotation Item's parentfield via the
    `quotation_item` field set by ERPNext's standard mapper.
    """
    if doc.docstatus != 0 or not doc.is_new() or not doc.items:
        return

    qi_names = [it.quotation_item for it in doc.items if getattr(it, "quotation_item", None)]
    if not qi_names:
        return

    optional_qi = set(frappe.db.get_all(
        "Quotation Item",
        filters={"name": ["in", qi_names], "parentfield": "custom_service_items"},
        pluck="name",
    ))
    if not optional_qi:
        return

    kept = [it for it in doc.items if it.quotation_item not in optional_qi]
    if len(kept) == len(doc.items):
        return

    doc.items = kept
    for i, it in enumerate(doc.items, 1):
        it.idx = i


def strip_core_margin_from_quotation_lines(doc, method=None):
    """#0614 (Orders.Mea, QN-FZCO-26-01233 -> SO-FZCO-26-02842): a Sales
    Order made from a quote copies ERPNext's per-line Margin / Discount, and
    ERPNext then re-derives rate = price_list_rate + margin, so the order
    came out at a different price from the quote (143,179.80 vs 122,042.60).
    The Avientek Selling Price on the Quotation line is the price; for new
    orders put that on the line and clear the core margin / discount.
    Runs before validate so ERPNext's totals use the corrected rate."""
    if doc.docstatus != 0 or not doc.is_new():
        return
    qi_names = [it.quotation_item for it in doc.items if it.get("quotation_item")]
    if not qi_names:
        return
    qi_map = {
        r.name: r for r in frappe.get_all(
            "Quotation Item", filters={"name": ["in", qi_names]},
            fields=["name", "custom_special_rate"],
        )
    }
    for it in doc.items:
        if not (flt(it.get("margin_rate_or_amount")) or flt(it.get("discount_percentage"))
                or flt(it.get("discount_amount"))):
            continue
        qi = qi_map.get(it.get("quotation_item"))
        selling = flt(qi.custom_special_rate) if qi else 0
        if selling <= 0:
            continue
        it.margin_type = ""
        it.margin_rate_or_amount = 0
        it.rate_with_margin = 0
        it.discount_percentage = 0
        it.discount_amount = 0
        it.price_list_rate = selling
        it.rate = selling


def carry_forward_quotation_fields(doc, method=None):
    """Restore payment terms and other fields from source Quotation.

    ERPNext's set_missing_values resets payment_terms_template based on the
    customer's default, overwriting what was mapped from the Quotation.
    This hook runs on before_save to restore those values.
    """
    if doc.docstatus != 0 or not doc.is_new():
        return

    # Find linked Quotation from items
    quotation_name = None
    for item in doc.items:
        if item.prevdoc_docname:
            quotation_name = item.prevdoc_docname
            break

    if not quotation_name:
        return

    qt = frappe.db.get_value(
        "Quotation", quotation_name,
        ["payment_terms_template", "tc_name", "terms", "custom_end_user", "project_name"],
        as_dict=True,
    )
    if not qt:
        return

    # #0611 (Orders.Mea): End User and Project Name travel from the Quotation
    # to the Sales Order (shown on the form and the SO print). The mapper
    # copies same-named fields; this fills them if it did not.
    for f in ("custom_end_user", "project_name"):
        if qt.get(f) and not doc.get(f):
            doc.set(f, qt.get(f))

    # Restore payment terms if the Quotation had them
    if qt.payment_terms_template and not doc.payment_terms_template:
        doc.payment_terms_template = qt.payment_terms_template
        # Re-fetch payment schedule from the Quotation
        qt_schedules = frappe.get_all(
            "Payment Schedule",
            filters={"parent": quotation_name, "parenttype": "Quotation"},
            fields=["payment_term", "description", "due_date", "invoice_portion", "discount_type", "discount", "mode_of_payment"],
            order_by="idx asc",
        )
        if qt_schedules:
            doc.set("payment_schedule", [])
            for ps in qt_schedules:
                doc.append("payment_schedule", {
                    "payment_term": ps.payment_term,
                    "description": ps.description,
                    "due_date": ps.due_date,
                    "invoice_portion": ps.invoice_portion,
                    "discount_type": ps.discount_type,
                    "discount": ps.discount,
                    "mode_of_payment": ps.mode_of_payment,
                    "payment_amount": flt(doc.grand_total or doc.rounded_total) * flt(ps.invoice_portion) / 100,
                })

    # Restore terms and conditions if not already set
    if qt.tc_name and not doc.tc_name:
        doc.tc_name = qt.tc_name
        doc.terms = qt.terms

    # Belt-and-braces alongside get_mapped_doc's automatic same-fieldname
    # copy: backfill Special Price / Special Price Note per item from the
    # linked Quotation Item, in case a row's copy was skipped (e.g. rows
    # added after the initial mapping).
    # Also carry Margin Value / Margin % / Markup Value / Markup % (#0520 /
    # TSK-2026-00681) — read-only mirror columns on SO/DN/SI so these figures
    # reach reports without opening the Quotation. Same belt-and-braces pattern:
    # get_mapped_doc already copies same-fieldname custom fields, this fills any
    # row it skipped. SO -> DN/SI then propagates natively (same fieldnames).
    # Rahul 2026-10-13: Shipping per Unit rides the same backfill.
    _MARGIN_COLS = ("custom_margin_value", "custom_margin_", "custom_markup_value", "custom_markup_",
                    "custom_shipping_per_unit")
    qi_names = [it.quotation_item for it in doc.items if getattr(it, "quotation_item", None)]
    if qi_names:
        qi_map = {
            qi.name: qi for qi in frappe.db.get_all(
                "Quotation Item",
                filters={"name": ["in", qi_names]},
                fields=["name", "custom_special_price", "custom_special_price_note", *_MARGIN_COLS],
            )
        }
        for item in doc.items:
            qi = qi_map.get(getattr(item, "quotation_item", None))
            if not qi:
                continue
            if not item.custom_special_price:
                item.custom_special_price = qi.custom_special_price
            if not item.custom_special_price_note:
                item.custom_special_price_note = qi.custom_special_price_note
            for col in _MARGIN_COLS:
                if not item.get(col):
                    item.set(col, qi.get(col))


def block_cancel_if_linked_to_purchase_order(doc, method=None):
    """SUP-2026-00052 (Jithin): a Sales Order that a non-cancelled Purchase
    Order links to (via PO Item.sales_order) must NOT be cancellable.

    ERPNext's own LinkExistsError blocks cancellation only while a *submitted*
    PO link is intact; it was bypassed here because the SO link had first been
    stripped/re-pointed off the submitted PO (PO-FZCO-26-01218 → SO-FZCO-26-01980),
    letting the SO be cancelled and orphaning the references. This is an explicit,
    forward-direction guard: block SO cancel whenever ANY non-cancelled PO
    (draft or submitted) still references it, with a clear message naming the POs.
    Runs on before_cancel so it aborts the whole cancel cleanly.
    """
    linked = frappe.db.sql(
        """SELECT DISTINCT poi.parent
           FROM `tabPurchase Order Item` poi
           JOIN `tabPurchase Order` po ON po.name = poi.parent
           WHERE poi.sales_order = %s AND po.docstatus < 2
           ORDER BY poi.parent""",
        doc.name, pluck=True,
    )
    if linked:
        pos = ", ".join(linked)
        frappe.throw(
            _("Cannot cancel {0} — it is linked to Purchase Order(s): {1}. "
              "A document linked forward cannot be cancelled. Cancel those "
              "Purchase Orders first (or re-link them to another Sales Order).").format(
                doc.name, pos),
            title=_("Linked to Purchase Order"),
        )


# ── Server Script: "Delivery Date" ──
# DocType Event: Sales Order, After Save
def sync_delivery_date_to_items(doc, method=None):
    """Copy parent delivery_date to all child items."""
    for item in doc.items:
        item.delivery_date = doc.delivery_date


# ── Server Script: "SO submit date" ──
# DocType Event: Sales Order, After Submit (on_submit)
def set_sales_order_confirmation_date(doc, method=None):
    """Set the custom confirmation date on submit."""
    doc.db_set("custom_sales_order_confirmation_date", frappe.utils.nowdate())


def clear_cross_company_project(doc, method=None):
	"""Drop a Project (parent or item level) that belongs to a different
	company than the Sales Order's own company.

	Sammish 2026-08-06 (ticket #0489, INT-C001 / PO-LLC-26-00905-2): an
	intercompany Sales Order created in the receiving company (Avientek FZCO)
	inherited the originating LLC document's Project (PROJ-0069, company
	'Avientek Electronics Trading L.L.C'). ERPNext's
	accounts_controller.validate_company then blocks the save:
	  'Project: PROJ-0069 does not belong to the Company: Avientek FZCO'.

	A Project belongs to exactly one company, so it can't legitimately carry
	across an intercompany order — clear it (and any item-level project) when
	it belongs to a different company. A same-company project is left intact;
	only genuinely cross-company values (which would error anyway) are removed.
	Runs in before_validate so it precedes validate_company.
	"""
	if not doc.get("company"):
		return

	def _belongs(project):
		if not project:
			return True
		pc = frappe.db.get_value("Project", project, "company")
		return (not pc) or pc == doc.company

	cleared = False
	if doc.get("project") and not _belongs(doc.project):
		doc.project = None
		cleared = True
	for it in (doc.get("items") or []):
		if it.get("project") and not _belongs(it.project):
			it.project = None
			cleared = True

	if cleared:
		frappe.msgprint(
			_("A Project from the originating document belongs to a different "
			  "company and was cleared for this intercompany Sales Order."),
			indicator="orange", alert=True,
		)


def set_submission_datetime(doc, method=None):
    """CR-01 (Rahul, spec final 2026-07-22): stamp the exact moment of
    submission — the Stock Allocation priority key.

    Why not transaction_date: an SO can sit in Draft for weeks (e.g.
    awaiting advance payment) while keeping its original booking date,
    which wrongly preserved its place in the FIFO allocation queue.

    Why not custom_sales_order_confirmation_date (above): that field is
    date-only; same-day orders need the TIME for tie-breaking (spec:
    12:00 PM submission beats 12:01 PM).

    The field is no_copy, so an amended SO starts blank and gets a fresh
    stamp when IT is submitted — it does not inherit the cancelled
    order's priority (confirmed expected behaviour, doc §1.5).
    """
    doc.db_set("custom_submission_datetime", frappe.utils.now_datetime())


# ── Server Script: "Validate Customer Company" ──
# DocType Event: Sales Order, Before Validate
def validate_customer_company(doc, method=None):
    """Ensure customer belongs to the same company on the order."""
    if doc.customer and doc.company and not doc.is_internal_customer:
        customer = frappe.get_doc("Customer", doc.customer)
        if customer.company and customer.company != doc.company:
            frappe.throw(_("Customer does not belongs to company"))


# ── Server Script: "SO - Item Tax Template" ──
# DocType Event: Sales Order, Before Save
def validate_item_tax_template(doc, method=None):
    """Auto-fill Item Tax Template from the Item's configured taxes, then
    hard-require it for Avientek Electronics Trading PVT. LTD (non-Overseas).

    The old version only threw an error if the field was blank — but most
    items have 6+ valid templates configured on the Item master already.
    Now we try to auto-pick the right one (matching the company
    abbreviation, e.g. 'GST 18% - AETPL' for AETPL) and only throw when
    the Item genuinely has no tax template to pick from."""
    from avientek.events.utils import autofill_item_tax_template
    required = None
    if doc.company == "Avientek Electronics Trading PVT. LTD" and doc.tax_category != "Overseas":
        required = "Avientek Electronics Trading PVT. LTD"
    autofill_item_tax_template(doc, required_company=required)


# ── Server Script: "Validate exchange rate v2" ──
# DocType Event: Sales Order, Before Validate
def validate_exchange_rate_v2(doc, method=None):
    """Warn if exchange rate does not match the latest system Currency Exchange rate."""
    if doc.currency == doc.price_list_currency:
        if doc.conversion_rate and doc.plc_conversion_rate:
            if doc.conversion_rate != doc.plc_conversion_rate:
                doc.plc_conversion_rate = doc.conversion_rate
            else:
                company_default_currency = frappe.db.get_value(
                    "Company", doc.company, "default_currency"
                )

                exc_rate = None
                entries = frappe.get_all(
                    "Currency Exchange",
                    fields=["exchange_rate"],
                    filters=[
                        ["date", "<=", frappe.utils.get_datetime_str(doc.transaction_date)],
                        ["from_currency", "=", doc.currency],
                        ["to_currency", "=", company_default_currency],
                    ],
                    order_by="date desc",
                    limit=1,
                )

                if entries:
                    exc_rate = flt(entries[0].exchange_rate)

                if exc_rate is None:
                    frappe.msgprint(
                        _("No Currency Exchange rate found for {0} -> {1} on or before {2}").format(
                            doc.currency, company_default_currency, doc.transaction_date
                        ),
                        indicator="orange",
                    )
                else:
                    if abs(exc_rate - doc.conversion_rate) > 0.000001 or abs(exc_rate - doc.plc_conversion_rate) > 0.000001:
                        frappe.msgprint(
                            _("Exchange rate does not match the system rate. Please review."),
                            indicator="orange",
                        )


# ── Server Script: "Validate Exchange Rate" (DISABLED) ──
# Superseded by validate_exchange_rate_v2 above.
# def validate_exchange_rate(doc, method=None):
#     if doc.currency == doc.price_list_currency:
#         if doc.conversion_rate and doc.plc_conversion_rate:
#             if doc.conversion_rate != doc.plc_conversion_rate:
#                 doc.plc_conversion_rate = doc.conversion_rate
#             else:
#                 company_default_currency = frappe.db.get_value("Company", doc.company, "default_currency")
#                 entries = frappe.get_all("Currency Exchange", fields=["exchange_rate"],
#                     filters=[["date", "<=", frappe.utils.get_datetime_str(doc.transaction_date)],
#                              ["from_currency", "=", doc.currency],
#                              ["to_currency", "=", company_default_currency]],
#                     order_by="date desc", limit=1)
#                 if entries:
#                     exc_rate = frappe.utils.flt(entries[0].exchange_rate)
#                 if (exc_rate != doc.conversion_rate) or (exc_rate != doc.plc_conversion_rate):
#                     frappe.throw("Exchange rate is wrong!")


# ── Server Script: "Auto Share Order with Parent Sales Users" (DISABLED) ──
# DocType Event: Sales Order, After Save
# NOTE: This script was disabled in the site. Auto-sharing is handled client-side.
# def auto_share_with_parent_sales_users(doc, method=None):
#     ... (see server_client_scripts_backup.json for full logic)


def validate_quotation_approved(doc, method=None):
	"""Block Sales Order creation from a Quotation that hasn't yet
	cleared the V3 workflow Approved gate.

	Sridhar 2026-05-24: Frappe v15 shows the Create→Sales Order button
	on a Quotation as soon as docstatus=1, regardless of workflow_state.
	That let creators submit a quote (margin auto-OK fast-forward) and
	convert it to SO without ever hitting the Pending For Approval →
	L1 → L2 → Approved chain. The JS button-strip in quotation.js
	refresh hides the button for non-admins; this server-side check
	catches API / direct-create / bench-console bypass.

	Allowed source states: 'Approved' and 'Approved for Update' (the
	post-amend approved state). System Manager bypasses entirely
	(matches the JS escape hatch). Only fires on doc CREATION (the
	`__islocal` flag) — once an SO is saved, re-validating the source
	quote's state on every edit would lock the SO unhelpfully if the
	source quote later moves back to Sent for Revision.
	"""
	# Only enforce on new SO creation, not on subsequent edits.
	if not doc.get("__islocal"):
		return
	if "System Manager" in (frappe.get_roles() or []):
		return
	# Walk distinct source quotations referenced by item rows.
	quotation_names = set()
	for it in (doc.items or []):
		if it.get("prevdoc_docname"):
			quotation_names.add(it.prevdoc_docname)
	# Some flows put the source on the parent as `quotation`/source field
	# (depends on Frappe version + custom field). Cover both.
	for fld in ("quotation", "source"):
		val = doc.get(fld)
		if val and isinstance(val, str):
			quotation_names.add(val)
	if not quotation_names:
		return
	APPROVED_STATES = {"Approved", "Approved for Update"}
	for qn in quotation_names:
		ws = frappe.db.get_value("Quotation", qn, "workflow_state")
		if ws and ws not in APPROVED_STATES:
			frappe.throw(
				frappe._(
					"Source Quotation <b>{0}</b> is in <b>{1}</b> state — "
					"Sales Order can only be created after the quote reaches "
					"<b>Approved</b>. Please complete the workflow approval "
					"(Pending L1 Approval → L1 → L2) first."
				).format(qn, ws),
				title=frappe._("Quotation Not Yet Approved"),
			)


@frappe.whitelist()
def create_proforma_invoice(source_name, target_doc=None, args=None):
	target_doc = get_mapped_doc(
		"Sales Order",
		source_name,
		{
			"Sales Order": {
				"doctype": "Avientek Proforma Invoice",
			},
			"Sales Order Item": {
				"doctype": "Proforma Invoice Item",
				"field_map": [
					# ["qty", "quantity"]
					# ["name","purchase_order_item"]
				],
				# "postprocess":update_item,
				# "condition": lambda doc: abs(doc.received_qty) <= abs(doc.qty),
			},
			"Sales Taxes and Charges":{
				"doctype":"Sales Taxes and Charges",
			}
		},
		target_doc,
	)
	return target_doc


def update_eta_in_po(doc, method):
	for item in doc.items:
		if item.purchase_order:
			po = frappe.get_doc("Purchase Order", item.purchase_order)
			updated = False
			for po_item in po.items:
				if po_item.item_code == item.item_code:
					po_item.db_set("avientek_eta", item.avientek_eta)
					po_item.db_set("eta", item.eta)
					po.db_set("avientek_eta",item.avientek_eta)
					updated = True
			if updated:
				po.save()
