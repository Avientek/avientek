import frappe
from frappe import _
from frappe.utils import flt
from frappe.model.mapper import get_mapped_doc


# ── Server Script: "SI - Item Tax Template" ──
# DocType Event: Sales Invoice, Before Validate
def validate_item_tax_template(doc, method=None):
    """Auto-fill Item Tax Template from Item master, then hard-require
    it for Avientek Electronics Trading PVT. LTD. See
    avientek.events.utils.autofill_item_tax_template."""
    from avientek.events.utils import autofill_item_tax_template
    required = "Avientek Electronics Trading PVT. LTD" if doc.company == "Avientek Electronics Trading PVT. LTD" else None
    autofill_item_tax_template(doc, required_company=required)


# ── Server Script: "SI validate customer company" ──
# DocType Event: Sales Invoice, Before Validate
def _in_ksa_compliance_check():
    """True when we're inside ksa_compliance's compliance-check flow.

    ZATCA onboarding ("Perform Compliance Checks" / "Get Production CSID")
    builds a THROWAWAY Sales Invoice for the ZATCA company using an
    auto-picked customer/item that may belong to a different Avientek
    company (e.g. simplified customer C-AETPL-00855 for the KSA company).
    That synthetic invoice must not be blocked by our company-ownership
    rule. Checked only when a mismatch is about to throw (rare), so no
    cost on normal saves.
    """
    import inspect
    for frame in inspect.stack(0):
        if "ksa_compliance" in frame.filename and "compliance_checks" in frame.filename:
            return True
    return False


def validate_customer_company(doc, method=None):
    """Ensure customer belongs to the same company on the invoice."""
    if doc.customer and doc.company and not doc.is_internal_customer:
        customer = frappe.get_doc("Customer", doc.customer)
        if customer.company and customer.company != doc.company:
            # Allow ZATCA compliance-check synthetic invoices through.
            if _in_ksa_compliance_check():
                return
            frappe.throw(_("Customer does not belongs to company"))


# ── Server Script: "Get VAT Emirate" ──
# DocType Event: Sales Invoice, Before Save
def set_vat_emirate(doc, method=None):
    """Copy emirate from customer address to vat_emirate field."""
    if doc.customer_address:
        emirate = frappe.db.get_value("Address", doc.customer_address, "emirate")
        if emirate:
            doc.db_set("vat_emirate", emirate)


def sync_custom_sales_person(doc, method=None):
    """Mirror the first sales_team row's sales_person onto the parent
    custom_sales_person field.

    Why: Sales Invoice has a custom parent-level Link field
    `custom_sales_person` (label "Sales Person") that users use in the
    list/report filter. The field wasn't being auto-populated, so
    ~10,700 existing SIs had it blank and filtering by "Sales Person =
    MIDHUN" returned just the handful where someone had set it manually
    — even though MIDHUN was actually allocated on 1,000+ invoices via
    the Sales Team child. This helper syncs the parent field on every
    save so the UI filter matches user expectations going forward.

    Only touches the value when it's genuinely out of sync — respects
    a manual override where sales_team is empty."""
    if not doc.get("sales_team"):
        return
    primary = None
    for row in doc.sales_team:
        sp = getattr(row, "sales_person", None)
        if not sp:
            continue
        primary = sp
        break
    if not primary:
        return
    if (doc.get("custom_sales_person") or "") != primary:
        doc.custom_sales_person = primary


# ── Server Script: "Sales Invoice" (DISABLED) ──
# DocType Event: Sales Invoice, Before Validate
# NOTE: This script was disabled in the site.
# def validate_delivery_note_linked(doc, method=None):
#     """Ensure non-return invoices have delivery notes for stock items."""
#     if not doc.is_return:
#         for item in doc.items:
#             order_type = frappe.db.get_value("Sales Order", item.sales_order, "order_type")
#             if order_type != "Support" and not item.delivery_note:
#                 frappe.throw(
#                     _("Delivery Note is required for the stock item {0}.").format(item.item_name)
#                 )


@frappe.whitelist()
def create_payment_request(source_name, target_doc=None, args=None):
    def set_missing_values(source, target):
        target.party_type = "Customer"
        target.party = source.customer
        target.party_name = source.customer_name

        ref_type = "Credit Note" if source.is_return else "Sales Invoice"
        exchange_rate = flt(source.conversion_rate) or 1
        os_company = flt(source.outstanding_amount) or 0
        os_invoice = os_company / exchange_rate if exchange_rate else os_company

        # Sammish 2026-05-21 (Jithin escalation): Create → Payment Request
        # Form on a Sales Invoice was putting the Frappe SI doc name into
        # `reference_name` and leaving `document_reference` empty. That
        # violates the canonical contract (established 2026-05-18):
        #   - reference_name      = customer-side bill identifier (blank
        #                           for SI — Avientek's own SI doc IS the
        #                           invoice from the customer's view)
        #   - document_reference  = Frappe doc name of the SI (canonical
        #                           pointer used by Combined PDF builder,
        #                           print template and Connections panel)
        target.append("payment_references", {
            "reference_doctype": ref_type,
            "reference_name": "",
            "bill_no": "",
            "grand_total": flt(source.grand_total),
            "base_grand_total": flt(source.base_grand_total),
            "outstanding_amount": abs(os_invoice),
            "base_outstanding_amount": abs(os_company),
            "invoice_date": source.posting_date,
            "due_date": source.due_date,
            "document_reference": source.name,
            "currency": source.currency,
            "exchange_rate": exchange_rate,
            "is_return": source.is_return,
            "return_against": source.return_against,
        })

        total_outstanding = sum(abs(flt(row.outstanding_amount)) for row in target.payment_references)
        target.total_outstanding_amount = total_outstanding
        target.total_payment_amount = 0
        target.total_amount = abs(flt(source.grand_total))

    target_doc = get_mapped_doc(
        "Sales Invoice",
        source_name,
        {
            "Sales Invoice": {
                "doctype": "Payment Request Form",
                "field_map": {
                    "company": "company",
                    "posting_date": "posting_date",
                    "cost_center": "cost_center",
                },
            },
        },
        target_doc,
        postprocess=set_missing_values,
    )

    return target_doc


def clear_unused_discount_dates(doc, method=None):
	"""ERPNext gives every Payment Schedule row a Discount Date (the invoice
	date), even when the row has no discount, and then refuses a Due Date
	before it. An advance that was due before the invoice date therefore
	stopped the invoice with "Due Date must be after Discount Date"."""
	for row in doc.get("payment_schedule") or []:
		if row.get("discount_date") and not flt(row.get("discount")):
			row.discount_date = None
