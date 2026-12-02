import re
import frappe
import json
from frappe.utils import flt
from frappe import _


def validate_payment_terms_mandatory(doc, method=None):
	"""Block save of Sales Order / Sales Invoice without Payment Terms.

	Rahul 2026-06-30: Payment Terms mandatory on SO & Invoice.
	Rahul 2026-07-08: moved from SUBMIT to SAVE time (validate) — a document
	can no longer be SAVED (even as a draft) without terms. Data imports /
	migrations / installs are exempt (they bulk-create docs without terms), and
	intercompany / internal / return / POS documents remain exempt so the
	intercompany SO/PO/SI makers and credit notes don't break.

	Accepts a Payment Terms Template, or a Payment Schedule row with a NAMED
	Payment Term. ERPNext's auto-generated blank-term default row does NOT
	count (that is why the original "any schedule row" check never blocked).
	"""
	# Bulk / system-created docs (Data Import, migrate, install) are exempt so
	# imports and patches don't fail — terms are enforced on user saves only.
	if frappe.flags.in_import or frappe.flags.in_migrate or frappe.flags.in_install:
		return
	# Exempt intercompany / internal documents (auto-created without terms).
	if doc.get("is_internal_customer"):
		return
	if doc.get("inter_company_order_reference") or doc.get("inter_company_invoice_reference"):
		return

	# Exempt Credit Notes / Returns and POS invoices. ERPNext hides the
	# Payment Schedule for is_return / is_pos (payment_schedule.depends_on =
	# "!doc.is_pos && !doc.is_return"), so there is no way to add payment
	# terms on them — and terms don't apply to a return anyway. Without this,
	# Credit Notes (e.g. CRN-LLC-26-00058) can't be submitted. (Rahul 2026-07-02)
	if doc.get("is_return") or doc.get("is_pos"):
		return

	# ERPNext auto-creates a single default Payment Schedule row (invoice_portion
	# 100, BLANK payment_term) during validate even when the user picked nothing —
	# so "has a payment_schedule" is NOT proof of real terms (that blank row is why
	# the earlier check never blocked a normal SO/SI). Require a real Payment Terms
	# Template, OR at least one schedule row carrying a NAMED Payment Term.
	has_template = bool(doc.get("payment_terms_template"))
	has_named_term = any(
		(r.get("payment_term") if hasattr(r, "get") else getattr(r, "payment_term", None))
		for r in (doc.get("payment_schedule") or [])
	)
	if not (has_template or has_named_term):
		frappe.throw(
			_("Payment Terms is mandatory. Please set a Payment Terms Template (or a named Payment Term on the schedule) before saving."),
			title=_("Payment Terms Required"),
		)


def fill_missing_item_defaults(doc, method=None):
    """Server-side safety net for CSV/Excel/API-added rows that only have
    item_code populated. Fetches item_name / uom / stock_uom / description
    from Item master so mandatory validation doesn't fail.

    Runs as a before_validate doc_event on every transaction doctype with an
    items child table (Quotation, SO, DN, SI, PO, PI, PR, etc.).
    """
    tables = []
    for fieldname in ("items", "custom_service_items", "optional_items"):
        rows = doc.get(fieldname)
        if rows:
            tables.extend(rows)

    needs = [it for it in tables
             if getattr(it, "item_code", None)
             and (not getattr(it, "item_name", None) or not getattr(it, "uom", None))]
    if not needs:
        return

    codes = list({it.item_code for it in needs})
    rows = frappe.get_all(
        "Item",
        filters={"name": ["in", codes]},
        fields=["name", "item_name", "stock_uom", "description"],
    )
    by_code = {r["name"]: r for r in rows}

    for it in needs:
        src = by_code.get(it.item_code)
        if not src:
            continue
        if not getattr(it, "item_name", None):
            # Fall back to item_code if the Item master itself has no
            # item_name (some imported items, e.g. I030402, have a blank
            # name). item_name is mandatory on the transaction row, so a
            # blank here fails validation — e.g. the ZATCA compliance check
            # picked I030402 and hit "Value missing for: Item Name".
            it.item_name = src["item_name"] or it.item_code
        if not getattr(it, "uom", None):
            it.uom = src["stock_uom"]
        if not getattr(it, "stock_uom", None):
            it.stock_uom = src["stock_uom"]
        if not getattr(it, "description", None):
            it.description = src["description"] or src["item_name"] or it.item_code
        if not getattr(it, "conversion_factor", None):
            it.conversion_factor = 1


def backfill_item_brand(doc, method=None):
    """Populate blank `brand` on item rows from the Item master.

    Sridhar 2026-08-05: ERPNext core's "Update Items" dialog
    (erpnext.utils.update_child_items -> accounts_controller.
    update_child_qty_rate -> set_order_defaults) only copies item_code /
    item_name / description / item_group onto a newly added row — brand
    is silently dropped even though the field exists on Sales Order Item
    / Purchase Order Item.

    That save is also docstatus 1->1, which Frappe tags `_action =
    "update_after_submit"` (document.py check_docstatus_transition). In
    that branch, run_before_save_methods() fires ONLY
    before_update_after_submit — validate/before_validate never run
    (document.py run_before_save_methods, gated on
    `self._action in ("save", "submit")`). So a before_validate hook
    like fill_missing_item_defaults can never reach this path; this
    function is hooked at before_update_after_submit instead (Sales
    Order, Purchase Order) so it actually runs. Quotation's own "Update
    Items" dialog (avientek.events.quotation.update_items_selling_price)
    is fully custom but ends in the same doc.save() +
    ignore_validate_update_after_submit pattern, so the same hook works
    there too.

    Also wired to before_validate on all items-table doctypes (Quotation,
    SO, PO, PR, PI, SI, DN) as a general safety net for Draft saves / CSV
    imports / mapped docs, where before_validate does run normally.
    """
    tables = []
    for fieldname in ("items", "custom_service_items", "optional_items"):
        rows = doc.get(fieldname)
        if rows:
            tables.extend(rows)

    needs = [it for it in tables
             if getattr(it, "item_code", None) and not getattr(it, "brand", None)]
    if not needs:
        return

    codes = list({it.item_code for it in needs})
    rows = frappe.get_all(
        "Item",
        filters={"name": ["in", codes]},
        fields=["name", "brand"],
    )
    brand_by_code = {r["name"]: r["brand"] for r in rows if r["brand"]}

    for it in needs:
        brand = brand_by_code.get(it.item_code)
        if brand:
            it.brand = brand


def autofill_item_tax_template(doc, required_company=None):
    """Try to auto-populate `item_tax_template` on every items row that
    has it blank, picking from the Item's own Item Tax child table.

    Preference order per item:
      1. A tax_template whose name suffix matches the Company abbreviation
         (e.g. "GST 18% - AETPL" for Avientek Electronics Trading PVT. LTD)
      2. First entry in the Item's taxes child table
      3. Leave blank

    If `required_company` is supplied and matches doc.company, any row
    still blank after auto-fill will raise frappe.throw — replicating the
    old behaviour but only when we truly couldn't resolve a template.
    Other companies skip the hard check.

    Called from validate_item_tax_template on Quotation, SO, SI, DN, PI,
    PR, PO. Fires BEFORE the legacy throw so Finance's repeated
    "Kindly choose Item Tax template for item X" errors on items that
    already have configured taxes simply stop appearing.
    """
    if not getattr(doc, "items", None):
        return

    abbr = ""
    if doc.get("company"):
        abbr = frappe.db.get_value("Company", doc.company, "abbr") or ""

    # Sammish 2026-05-15: cross-company carry-over fix.
    # When a doc is created via mapping from another company's source
    # (e.g. PO-AT-26-00126 in Avientek Trading WLL → GRN-KSA-26-00082
    # in Avientek KSA), the source item rows arrive with their original
    # item_tax_template pointing at the SOURCE company's tax template
    # ("UAE VAT 5% - AETL" on a KSA Purchase Receipt). The receipt's
    # parent tax template ("KSA VAT 15% - KSA") then computes rate=0
    # because the per-item template doesn't define a rate for the KSA
    # VAT account → tax silently drops to zero.
    # Detect items whose existing template belongs to a DIFFERENT
    # company than doc.company and clear them so the re-pick loop
    # below assigns the right one.
    if doc.get("company"):
        for it in doc.items:
            tpl = getattr(it, "item_tax_template", None)
            if not tpl:
                continue
            tpl_company = frappe.db.get_value("Item Tax Template", tpl, "company")
            if tpl_company and tpl_company != doc.company:
                it.item_tax_template = None

    rows_to_fill = [it for it in doc.items if not getattr(it, "item_tax_template", None)]
    if not rows_to_fill:
        return

    codes = list({it.item_code for it in rows_to_fill if getattr(it, "item_code", None)})
    if not codes:
        return

    tax_rows = frappe.get_all(
        "Item Tax",
        filters={"parent": ["in", codes], "parenttype": "Item"},
        fields=["parent", "item_tax_template", "idx"],
        order_by="parent asc, idx asc",
    )
    tax_by_item = {}
    for tr in tax_rows:
        tax_by_item.setdefault(tr["parent"], []).append(tr["item_tax_template"])

    for it in rows_to_fill:
        candidates = tax_by_item.get(it.item_code) or []
        if not candidates:
            continue
        picked = None
        if abbr:
            # Only accept templates whose suffix matches doc.company's abbr.
            for t in candidates:
                if not t:
                    continue
                if t.endswith(f" - {abbr}") or t.endswith(f"-{abbr}"):
                    picked = t
                    break
            # Sammish 2026-05-15: when no matching-abbr template exists
            # in the Item's tax table, LEAVE BLANK. The previous
            # candidates[0] fallback was unsafe — it re-assigned a
            # cross-company template (e.g. picked "UAE VAT 5% - A" on
            # a KSA receipt when the Item Master only had UAE/AETPL/
            # AETL/AK/EWCIT templates configured). ERPNext's tax calc
            # then computed 0% per item because the cross-company
            # template had no row for the parent doc's tax account.
            # Leaving item_tax_template blank lets ERPNext fall back
            # to the parent document's tax row rate (e.g. KSA VAT 15%
            # - KSA's 15%), which is the correct behaviour.
        elif candidates:
            # No company on the doc — accept the first candidate as
            # a best-effort default (preserves pre-2026-05-15 behaviour
            # for doctypes without a company link).
            picked = candidates[0]
        if picked:
            it.item_tax_template = picked

    # Hard gate, only for the company that used to throw.
    if required_company and doc.get("company") == required_company:
        missing = [it for it in doc.items if not getattr(it, "item_tax_template", None)]
        if missing:
            row = missing[0]
            frappe.throw(
                frappe._("Kindly choose Item Tax template for item: {0} in Row# {1}").format(
                    row.item_code, row.idx
                )
            )


def normalize_gst_treatment_from_template(doc, method=None):
    """Pull `gst_treatment` onto each item row from its Item Tax Template
    before india_compliance's validate_transaction runs.

    Problem 1 (Apr 21): on a fresh Quotation, `gst_treatment` is a
    `fetch_from: item_tax_template.gst_treatment` field, but the fetch
    isn't guaranteed to have fired server-side when validate runs — rows
    come in blank / stale and the validator flags them as Non-GST.

    Problem 2 (Apr 22, reported by Sridhar — items IO17881, IO1789):
    legacy Item Tax Templates that pre-date india_compliance carry a
    real gst_rate and a populated `taxes` child table, but have no value
    in the `gst_treatment` field. Copying the blank field verbatim leaves
    the row as Non-GST and trips
    `validate_tax_accounts_for_non_gst` → "Cannot charge GST for Non GST
    Items" even though the template clearly represents taxable supply.

    Fix: when the template's gst_treatment is blank, INFER it:
      • gst_rate > 0          → Taxable
      • any child tax row rate > 0 → Taxable
    Otherwise leave the row alone so genuine Non-GST templates still
    enforce the compliance split.
    """
    if not getattr(doc, "items", None):
        return

    templates = {row.item_tax_template for row in doc.items if getattr(row, "item_tax_template", None)}
    if not templates:
        return

    # Read gst_treatment AND gst_rate from each template. gst_rate gives
    # us a fallback when the treatment field is blank on legacy templates.
    tpl_rows = frappe.get_all(
        "Item Tax Template",
        filters={"name": ("in", list(templates))},
        fields=["name", "gst_treatment", "gst_rate"],
    )
    if not tpl_rows:
        return

    # Child tax rates — a second fallback. If gst_treatment is blank AND
    # gst_rate is 0/null, but the template's `taxes` child table carries
    # a positive rate against some account, still infer Taxable.
    child_max_rate = {}
    child_rows = frappe.get_all(
        "Item Tax Template Detail",
        filters={"parent": ("in", list(templates))},
        fields=["parent", "tax_rate"],
    )
    for cr in child_rows:
        try:
            r = float(cr.get("tax_rate") or 0)
        except Exception:
            r = 0
        if r > child_max_rate.get(cr["parent"], 0):
            child_max_rate[cr["parent"]] = r

    resolved = {}
    for tpl in tpl_rows:
        treatment = tpl.get("gst_treatment")
        if not treatment:
            rate = 0
            try:
                rate = float(tpl.get("gst_rate") or 0)
            except Exception:
                rate = 0
            if rate > 0 or child_max_rate.get(tpl["name"], 0) > 0:
                treatment = "Taxable"
        resolved[tpl["name"]] = treatment

    for row in doc.items:
        tpl = getattr(row, "item_tax_template", None)
        if not tpl:
            continue
        tpl_treatment = resolved.get(tpl)
        if not tpl_treatment:
            continue
        current = getattr(row, "gst_treatment", None)
        if not current or current != tpl_treatment:
            row.gst_treatment = tpl_treatment


# Sridhar/Jithin 2026-06-12: India Sales Invoices, Quotations and SOs
# saved without picking a `taxes_and_charges` template come out with
# Total Taxes = 0 — Customer-visible bug: LTD-26-27-00382 (In-Sync
# Solutions) saved with grand_total=₹5,700 and ZERO GST.
#
# Root cause is upstream in india_compliance:
#   gst_india/overrides/transaction.py:1640 ItemGSTTreatment.set()
#       has_gst_accounts = any(row.gst_tax_type in TAX_TYPES
#                              for row in self.doc.taxes)
#       if not has_gst_accounts:
#           self.set_for_no_taxes()
#       ...
#   set_for_no_taxes() forces EVERY item.gst_treatment = "Nil-Rated"
#   (line 1653). Nil-Rated → 0% regardless of the item_tax_template
#   ("GST 18% - AETPL" with gst_treatment='Taxable' in our case).
#
# Our `normalize_gst_treatment_from_template` (earlier in this file)
# correctly sets gst_treatment='Taxable' on before_validate. But
# india_compliance's hook runs LATER and overrides it because the
# taxes table is empty.
#
# Avientek has 0 Tax Rules configured for the India company, so
# ERPNext's standard auto-resolution from tax_category never fires.
# Without a template, the taxes child stays empty, india_compliance
# stamps Nil-Rated, GST = 0. This hook is the missing layer: when an
# India-company sales doc is saved without taxes_and_charges, pick
# the right template based on intra-state vs inter-state, populate
# the taxes child from the template's rows. india_compliance then
# sees real GST accounts on doc.taxes and lets our Taxable treatment
# survive.
_AETPL_INDIA = "Avientek Electronics Trading PVT. LTD"
_AETPL_INSTATE_TEMPLATE = "Output GST In-state - AETPL"
_AETPL_OUTSTATE_TEMPLATE = "Output GST Out-state - AETPL"
_AETPL_TEMPLATES = (_AETPL_INSTATE_TEMPLATE, _AETPL_OUTSTATE_TEMPLATE)
_INDIA_GST_DOCTYPES = {"Quotation", "Sales Order", "Sales Invoice"}

# Sridhar 2026-08-19 (LTD-26-27-00798, The Marketing Hub S.L. / Spain):
# GST categories that are NOT a domestic supply. The In-state /
# Out-state templates above are DOMESTIC templates — neither one is
# ever correct for an export or an SEZ supply, whichever way the state
# codes happen to compare. See the guard in
# autofill_india_sales_taxes_template for the full write-up.
_NON_DOMESTIC_GST_CATEGORIES = frozenset({
    "Overseas",
    "SEZ Unit",
    "SEZ Developer",
})

# place_of_supply for an export is always "96-Other Countries".
_EXPORT_PLACE_OF_SUPPLY_CODE = "96"

# Fields safe to copy from a Sales Taxes and Charges template row across
# Frappe versions. `category` was dropped on some versions — exclude
# the auto-set audit fields and any unknown-future fields. Smoke
# 2026-06-12 caught the version-drift on `category`.
_SAFE_TAX_ROW_FIELDS = (
    "charge_type", "account_head", "description", "rate",
    "row_id", "included_in_print_rate", "cost_center",
    "add_deduct_tax",
)


def _resolve_aetpl_state_pair(doc):
    """Return (company_state_code, customer_state_code) — both two-char
    strings or '' if undeterminable.

    Resilient to the `before_validate` race: at hook firing time the
    Sales Invoice / Quotation may not yet have GSTIN-related fields
    populated (the form posts a doc dict where client-side fetches
    haven't completed, OR set_missing_values hasn't run yet on this
    code path). When that happens, call _get_party_details ourselves to
    derive company_gstin, billing_address_gstin and place_of_supply
    from the chosen customer + address. Stamp them on the doc so
    downstream validators see them too.
    """
    company_gstin = doc.get("company_gstin") or ""
    billing_gstin = doc.get("billing_address_gstin") or ""
    pos = doc.get("place_of_supply") or ""

    needs_fetch = (not company_gstin) or (not billing_gstin and not pos)
    if needs_fetch and doc.get("customer"):
        try:
            from erpnext.accounts.party import _get_party_details

            pd = _get_party_details(
                party=doc.customer,
                party_type="Customer",
                company=doc.company,
                posting_date=doc.get("posting_date"),
                doctype=doc.doctype,
                party_address=doc.get("customer_address"),
                shipping_address=doc.get("shipping_address_name"),
                ignore_permissions=True,
            ) or {}

            if not company_gstin:
                company_gstin = pd.get("company_gstin") or ""
                if company_gstin and not doc.get("company_gstin"):
                    doc.company_gstin = company_gstin
            if not billing_gstin:
                billing_gstin = pd.get("billing_address_gstin") or ""
                if billing_gstin and not doc.get("billing_address_gstin"):
                    doc.billing_address_gstin = billing_gstin
            if not pos:
                pos = pd.get("place_of_supply") or ""
                if pos and not doc.get("place_of_supply"):
                    doc.place_of_supply = pos
            if not doc.get("customer_address") and pd.get("customer_address"):
                doc.customer_address = pd.get("customer_address")
        except Exception:
            # _get_party_details can fail mid-form-build (e.g. customer
            # not saved, address pending). Don't crash the save —
            # fall through and let the early-return below trigger.
            pass

    # Prefer billing GSTIN over place_of_supply when both are set —
    # billing address is the customer's actual registration; pos can be
    # overridden by users.
    customer_state = (billing_gstin or "")[:2] or (pos or "")[:2]
    return (company_gstin or "")[:2], customer_state


def _apply_template_rows(doc, template_name):
    """Replace doc.taxes with rows copied from the named template.

    Reads via frappe.get_doc(...).taxes (not get_all with explicit
    fields) so the copy survives Frappe field-list drift (`category`
    field dropped on some versions). Audit fields (name, idx, parent,
    creation, etc.) are NOT copied — Frappe stamps fresh ones on save.
    """
    template_doc = frappe.get_doc("Sales Taxes and Charges Template", template_name)
    # Clear in-place rather than `doc.taxes = []` so both real Frappe
    # Documents AND test fakes that proxy reads through `.get("taxes")`
    # see the empty state. Frappe Document.taxes IS the list, so
    # `[:] = []` is a legitimate clear.
    existing = doc.get("taxes")
    if isinstance(existing, list):
        existing[:] = []
    for row in (template_doc.get("taxes") or []):
        new_row = {}
        for k in _SAFE_TAX_ROW_FIELDS:
            v = row.get(k)
            if v is not None:
                new_row[k] = v
        if new_row.get("account_head"):
            doc.append("taxes", new_row)


def _is_non_domestic_supply(doc):
    """True when this sales doc is an export / SEZ supply rather than a
    domestic one.

    Reads THREE independent signals because none of them is reliably
    populated at `before_validate` — the same race
    `_resolve_aetpl_state_pair` documents. Any one of them is enough:

      1. `gst_category`   — Overseas / SEZ Unit / SEZ Developer. Set by
         india_compliance from the customer's GST Category.
      2. `tax_category`   — "Overseas". Already the idiom used by
         `avientek.events.sales_order.validate_...` (see sales_order.py).
      3. `place_of_supply` starting "96" — "96-Other Countries", which
         ERPNext stamps on every export regardless of the other two.
    """
    if doc.get("gst_category") in _NON_DOMESTIC_GST_CATEGORIES:
        return True
    if doc.get("tax_category") == "Overseas":
        return True
    if (doc.get("place_of_supply") or "").startswith(_EXPORT_PLACE_OF_SUPPLY_CODE):
        return True
    return False


def autofill_india_sales_taxes_template(doc, method=None, *args, **kwargs):
    """Auto-pick + auto-correct AETPL's GST In-state vs Out-state
    template on India sales docs. Resilient across all save paths.

    Wired on before_validate for Quotation / Sales Order / Sales
    Invoice via hooks.py. NO-OP for every other company.

    Three-layer defense — designed so a user can never end up with the
    "Cannot charge CGST/SGST for inter-state supplies" india_compliance
    error or with ₹0 GST on an AETPL sale:

    Layer 1 (fresh fill): doc has no template set → resolve state pair
        (lazy-fetch GSTINs via _get_party_details if missing) → pick
        In-state for matching state codes, Out-state otherwise → copy
        template rows into doc.taxes.

    Layer 2 (auto-correct WRONG AETPL pick): doc already has one of
        the AETPL templates but it's the WRONG direction for the
        resolved state pair (user picked In-state on an inter-state
        sale, or vice-versa, or a mapper from PI/SO carried over
        across a state-mismatched company) → swap to the correct
        template + msgprint(orange) so the user sees what changed and
        why. india_compliance's downstream validate then sees a
        matching template + GSTIN pair and passes.

    Layer 3 (respect): doc has a NON-AETPL template (custom Export
        GST, SEZ, Reverse Charge, etc.) → no-op. Trust the user's
        explicit pick; india_compliance's own validation will catch
        misuse.

    Layer 0 (bail on non-domestic supply): export / SEZ documents never
        take a domestic template at all — see `_is_non_domestic_supply`
        and the guard below.

    Hook signature is `(doc, method=None, *args, **kwargs)` to absorb
    Frappe's Document.hook composer extras — see
    [[feedback-frappe-doc-hook-composer-3arg-shape]].
    """
    if doc.doctype not in _INDIA_GST_DOCTYPES:
        return
    if doc.get("company") != _AETPL_INDIA:
        return

    # ── Layer 0: never auto-apply a DOMESTIC template to an export ──
    #
    # Sridhar 2026-08-19 — LTD-26-27-00798 (The Marketing Hub S.L.,
    # Spain) was saved with a flat 18% IGST row on a zero-rated export.
    #
    # Root cause: this hook branched on NOTHING but the state-code pair.
    # An Overseas customer has no `billing_address_gstin` (The Marketing
    # Hub's tax_id is "VAT - ESB87738316", a Spanish VAT, not a GSTIN),
    # so `_resolve_aetpl_state_pair` fell through to place_of_supply and
    # returned customer_state "96" ("96-Other Countries"). Company state
    # is "29" (Karnataka). 29 != 96 → the export was classified as an
    # inter-state DOMESTIC supply and stamped Out-state GST @ 18% IGST,
    # overriding the line's "Exempted - AETPL" item_tax_template.
    #
    # Worse, the self-healing behaviour made it unfixable by hand: delete
    # the IGST row and the `if not doc.get("taxes")` refill below puts it
    # straight back; clear taxes_and_charges entirely and Layer 1 re-picks
    # Out-state. Users had no escape except Layer 3 (a non-AETPL template).
    #
    # Neither AETPL template is EVER right for an export or SEZ supply, so
    # bail out completely rather than trying to pick a better one. Bailing
    # (as opposed to forcing zero tax) is deliberate: an export WITH
    # payment of IGST (is_export_with_gst = 1) legitimately carries IGST,
    # and Layer 3 already respects whatever Export/SEZ template the user
    # picks. india_compliance owns the zero-rating from here.
    if _is_non_domestic_supply(doc):
        return

    company_state, customer_state = _resolve_aetpl_state_pair(doc)
    if not company_state or not customer_state:
        # Genuinely no GSTIN data — let india_compliance flag the
        # missing GSTIN rather than guessing.
        return

    is_intra_state = company_state == customer_state
    correct_template = (
        _AETPL_INSTATE_TEMPLATE if is_intra_state else _AETPL_OUTSTATE_TEMPLATE
    )

    if not frappe.db.exists("Sales Taxes and Charges Template", correct_template):
        # Template config drift — skip gracefully rather than crashing
        # the save. Will surface as ₹0 GST and our smoke catches it.
        return

    current = doc.get("taxes_and_charges")

    if current and current not in _AETPL_TEMPLATES:
        # Layer 3 — user explicitly picked a non-AETPL template
        # (Export GST, SEZ, etc.). Trust them; do nothing.
        return

    if current == correct_template:
        # Layer 1 already done on a previous save / already correct.
        # If somehow taxes child is empty (mapper edge case), refill.
        if not doc.get("taxes"):
            _apply_template_rows(doc, correct_template)
        return

    if current in _AETPL_TEMPLATES and current != correct_template:
        # Layer 2 — WRONG AETPL template picked. Auto-correct.
        _apply_template_rows(doc, correct_template)
        doc.taxes_and_charges = correct_template
        try:
            frappe.msgprint(
                frappe._(
                    "GST template auto-corrected: <b>{0}</b> → <b>{1}</b>. "
                    "Reason: detected <b>{2}-state</b> supply "
                    "(company GSTIN state code <b>{3}</b>, "
                    "customer GSTIN / place-of-supply state code <b>{4}</b>). "
                    "The wrong template would have raised "
                    "“Cannot charge CGST/SGST for inter-state supplies”."
                ).format(
                    current, correct_template,
                    "intra" if is_intra_state else "inter",
                    company_state, customer_state,
                ),
                indicator="orange",
                title=frappe._("Auto-corrected GST template"),
                alert=True,
            )
        except Exception:
            pass
        return

    # Layer 1 — fresh fill: no template, no taxes child rows.
    if doc.get("taxes"):
        # Some other hook populated taxes without a template — leave
        # alone, don't disturb their intentional setup.
        return

    doc.taxes_and_charges = correct_template
    _apply_template_rows(doc, correct_template)


_ZERO_RATED_DOCTYPES = ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice")


def align_zero_rated_item_tax_template(doc, method=None, *args, **kwargs):
    """#0618 (Accounts KSA, INV-AT-26-00611 / 00603): ZATCA rejected
    zero-rated exports with BR-S-09 / BR-CO-17. The invoice's VAT row was
    0% (VAT Zero), but every line still carried the item tax template
    "KSA VAT 15% - KSA" (the only one in the items' tax table, carried from
    the Sales Order), so ZATCA read each line as standard-rated 15% with
    0 VAT. An accepted export (INV-AT-26-00523) has "KSA VAT Zero - KSA" on
    the lines.

    For Saudi companies, when every tax row on the document is 0%, give each
    line whose item tax template does not cover one of those tax accounts the
    company's item tax template that does (e.g. VAT Zero - KSA -> "KSA VAT
    Zero - KSA"). Documents with a non-zero VAT row are never touched."""
    if doc.doctype not in _ZERO_RATED_DOCTYPES or doc.docstatus != 0 or not doc.get("company"):
        return
    if frappe.get_cached_value("Company", doc.company, "country") != "Saudi Arabia":
        return
    taxes = doc.get("taxes") or []
    if not taxes or any(flt(t.rate) or flt(t.tax_amount) for t in taxes):
        return
    accounts = [t.account_head for t in taxes if t.account_head]
    if not accounts:
        return

    template_accounts = {}
    for row in frappe.get_all(
        "Item Tax Template Detail",
        filters={"parenttype": "Item Tax Template"},
        fields=["parent", "tax_type"],
    ):
        template_accounts.setdefault(row.parent, set()).add(row.tax_type)
    company_templates = set(frappe.get_all(
        "Item Tax Template", filters={"company": doc.company, "disabled": 0}, pluck="name"))

    target = None
    for account in accounts:
        matches = sorted(t for t in company_templates if account in template_accounts.get(t, set()))
        if matches:
            target = matches[0]
            break
    if not target:
        return

    for it in doc.get("items") or []:
        current = it.get("item_tax_template")
        if current and template_accounts.get(current, set()) & set(accounts):
            continue
        it.item_tax_template = target
        it.item_tax_rate = json.dumps({a: 0.0 for a in template_accounts.get(target, set())})


_AETPL_INPUT_INSTATE = "Input GST In-state - AETPL"
_AETPL_INPUT_OUTSTATE = "Input GST Out-state - AETPL"


def _is_gst_tax_row(row, gst_accounts):
    account = row.get("account_head") or ""
    return account in gst_accounts or bool(re.search(r"\b[CSI]?GST\b", account))


def autofill_india_purchase_taxes_template(doc, method=None, *args, **kwargs):
    """#0616 (accounts.india1): GST was not calculated on India purchase
    invoices for services (freight, clearing). The Input GST template was
    picked, but its GST rows never reached the Taxes table (only a TDS row
    typed by hand), so India Compliance marked every line "Nil-Rated" and
    GST came out 0 (PINVLTD26-27-00373: 485,000 freight, no GST).

    For AETPL purchase invoices from a Registered Regular supplier that have
    NO GST row at all, add the In-state / Out-state Input GST rows (by the
    supplier's GSTIN state vs the company's) in front of any other rows.
    Rows typed by the user (GST or TDS) are kept as they are; overseas,
    unregistered, composition, SEZ and reverse-charge invoices are skipped.
    Runs before validate so India Compliance then sees the GST rows."""
    if doc.doctype != "Purchase Invoice" or doc.docstatus != 0:
        return
    if doc.get("company") != _AETPL_INDIA or doc.get("is_return"):
        return
    # On a new invoice India Compliance fills these later, in validate —
    # fall back to the Supplier / Company records.
    supplier = frappe.db.get_value(
        "Supplier", doc.get("supplier"), ["gst_category", "gstin"], as_dict=True
    ) or frappe._dict() if doc.get("supplier") else frappe._dict()
    gst_category = doc.get("gst_category") or supplier.get("gst_category")
    if gst_category != "Registered Regular" or doc.get("is_reverse_charge"):
        return
    supplier_state = (doc.get("supplier_gstin") or supplier.get("gstin") or "")[:2]
    company_state = (doc.get("company_gstin") or frappe.db.get_value(
        "Address", {"is_your_company_address": 1, "gstin": ["is", "set"],
                    "name": ["in", frappe.get_all("Dynamic Link", filters={
                        "link_doctype": "Company", "link_name": doc.company,
                        "parenttype": "Address"}, pluck="parent")]},
        "gstin") or "")[:2]
    if not (supplier_state.isdigit() and company_state.isdigit()):
        return

    gst_accounts = set()
    for row in frappe.get_all(
        "GST Account", filters={"company": doc.company},
        fields=["cgst_account", "sgst_account", "igst_account", "cess_account"],
    ):
        gst_accounts.update(a for a in row.values() if a)
    if any(_is_gst_tax_row(t, gst_accounts) for t in (doc.get("taxes") or [])):
        return

    template = _AETPL_INPUT_INSTATE if supplier_state == company_state else _AETPL_INPUT_OUTSTATE
    if not frappe.db.exists("Purchase Taxes and Charges Template", {"name": template, "disabled": 0}):
        return

    from erpnext.controllers.accounts_controller import get_taxes_and_charges

    others = [t.as_dict() for t in (doc.get("taxes") or [])]
    doc.set("taxes", [])
    for row in get_taxes_and_charges("Purchase Taxes and Charges Template", template) or []:
        doc.append("taxes", row)
    for row in others:
        for k in ("name", "idx", "parent", "parentfield", "parenttype", "doctype"):
            row.pop(k, None)
        doc.append("taxes", row)
    doc.taxes_and_charges = template


# @frappe.whitelist()
# def get_previous_doc_rate_and_currency(doctype, child):
# 	po_details = []
# 	po_details = frappe.db.sql(
# 				f'''select
# 						po.currency,
# 						pi.rate
# 					from
# 						`tabPurchase Order` po left join
# 						`tabPurchase Order Item` pi on pi.parent = po.name
# 					where
# 						po.name="{doctype}" and pi.name="{child}"
# 					''', as_dict=1)
# 	return po_details

# ---------------------------------------------------------------------
# Date sanity validator
# ---------------------------------------------------------------------
#
# Sridhar / Jithin 2026-06-12 + 2026-06-15: SO-LTD-25-00302 was saved
# with transaction_date = '0205-03-31' (year 205 CE instead of 2025).
# Standard ERPNext + Frappe accept any Python-valid date (years 1 to
# 9999) so a single dropped digit slipped through every layer. This
# validator rejects any year < 1900 or > 2100 on common parent-level
# date fields. No false positives — no legitimate Avientek doc has a
# year outside this range.
#
# Wired on `before_save` for Quotation / Sales Order / Sales Invoice /
# Purchase Order / Purchase Receipt / Purchase Invoice / Delivery
# Note / Payment Entry / Journal Entry via hooks.py.

_DATE_SANITY_MIN_YEAR = 1900
_DATE_SANITY_MAX_YEAR = 2100

# Date-shape fields that show up across the wired doctypes. Each
# doctype only has SOME of these; non-existent fields are skipped
# silently via `doc.get` returning None.
_DATE_SANITY_FIELDS = (
	"transaction_date",
	"delivery_date",
	"posting_date",
	"due_date",
	"schedule_date",
	"po_date",
	"bill_date",
	"reference_date",
	"cheque_date",
	"valid_till",
	# Avientek custom date fields we routinely touch:
	"custom_sales_order_confirmation_date",
)


def validate_date_sanity(doc, method=None, *args, **kwargs):
	"""Reject documents where any parent-level date field has a year
	outside the [_DATE_SANITY_MIN_YEAR, _DATE_SANITY_MAX_YEAR] range.

	Catches the dropped-digit class of typo (e.g. 0205 instead of 2025,
	0225 instead of 2025) that Frappe + Python datetime accept silently
	because year-205 IS a valid date in pure datetime terms.

	Idempotent — calling on a doc with all-valid dates is a no-op.
	Signature widened with *args/**kwargs for forward-compat with Frappe
	doc_event composer extras (see
	[[feedback-frappe-doc-hook-composer-3arg-shape]]).
	"""
	from frappe.utils import getdate

	bad = []
	for fn in _DATE_SANITY_FIELDS:
		val = doc.get(fn)
		if not val:
			continue
		try:
			d = getdate(val)
		except Exception:
			# Frappe will reject unparseable dates with its own error
			# before this hook fires. If we get here on something
			# unparseable, let Frappe handle it — don't pile on.
			continue
		if d is None:
			continue
		year = d.year
		if year < _DATE_SANITY_MIN_YEAR or year > _DATE_SANITY_MAX_YEAR:
			bad.append((fn, val, year))

	if not bad:
		return

	# Build a clear, actionable error. Include EVERY bad field at once
	# so the user fixes them in one save round-trip.
	lines = [
		frappe._("{0} = <b>{1}</b> (year {2}) is outside the valid range "
		         "<b>{3}–{4}</b>. Looks like a digit typo on the year — "
		         "please correct before saving.").format(
		           frappe.unscrub(fn), val, year,
		           _DATE_SANITY_MIN_YEAR, _DATE_SANITY_MAX_YEAR)
		for fn, val, year in bad
	]
	frappe.throw(
		"<br>".join(lines),
		title=frappe._("Invalid date — year out of range"),
	)


@frappe.whitelist()
def get_previous_doc_rate_and_currency(item_list):
	item_list = json.loads(item_list)
	for item in item_list:
		po_details = frappe.db.sql(
		f'''select
				po.currency,
				pi.rate
			from
				`tabPurchase Order` po left join
				`tabPurchase Order Item` pi on pi.parent = po.name
			where
				po.name="{item.get("doctype")}" and pi.name="{item.get("child")}"
			''', as_dict=1)
		if po_details:
			if po_details[0] and po_details[0].get("currency"):
				item["currency"] = po_details[0].get("currency")
			if po_details[0] and po_details[0].get("rate"):
				item["rate"] = po_details[0].get("rate")
	return item_list


def autofill_foreign_conversion_rate(doc, method=None):
	"""before_validate: guarantee a foreign-currency document carries the real
	transaction-currency -> company-currency exchange rate, so its base
	(company-currency) amounts and stock valuation are actually converted.

	Generic sibling of avientek.events.purchase_order.autofill_foreign_conversion_rate
	(Sammish 2026-08-05, PR #19) for documents whose date field is `posting_date`
	rather than `transaction_date`.

	SUP-2026-00048 / GRN-KSA-26-00149 (Jithin 2026-09-09): a USD Purchase Receipt
	on AVIENTEK TRADING LLC (base SAR) saved with conversion_rate = 1.0, so every
	base/SAR amount equalled the USD amount (SAR 42,500 instead of ~SAR 159,375)
	and the received stock posted to the ledger undervalued ~3.75x. The PO guard
	was never wired to Purchase Receipt, so a GRN keyed directly (not pulled from
	a PO) slipped through with the default 1.0.

	Fix: whenever the transaction currency differs from the company's default
	currency but conversion_rate is missing or 1.0 (the tell-tale of an
	unconverted foreign document — none of the currencies Avientek deals in is
	pegged 1:1 to a base currency), pull the real rate from Currency Exchange and
	set it here, in before_validate, so the controller then recomputes every base
	amount and valuation_rate correctly. If no system rate exists, block the save
	with a clear message rather than persist a wrong 1.0. A genuine, non-1.0 rate
	already set is left untouched.
	"""
	from erpnext.setup.utils import get_exchange_rate
	from frappe.utils import flt, nowdate

	if not doc.get("currency") or not doc.get("company"):
		return
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	if not company_currency or doc.currency == company_currency:
		return  # base-currency document — conversion_rate 1.0 is correct

	rate = flt(doc.get("conversion_rate"))
	if rate and abs(rate - 1.0) > 1e-9:
		return  # a real (non-1.0) foreign rate is already set — respect it

	txn_date = doc.get("transaction_date") or doc.get("posting_date") or nowdate()
	sys_rate = flt(get_exchange_rate(doc.currency, company_currency, txn_date))
	if sys_rate and abs(sys_rate - 1.0) > 1e-9:
		doc.conversion_rate = sys_rate
		frappe.msgprint(
			_("Exchange rate for {0} → {1} was set to {2} from Currency Exchange "
			  "(it was left at 1.0). Base amounts recalculated.").format(
				doc.currency, company_currency, sys_rate),
			indicator="blue", alert=True,
		)
	else:
		frappe.throw(
			_("{0} is in {1} but has no valid exchange rate to the company "
			  "currency {2} for {3}. Set the correct conversion rate (or add a "
			  "Currency Exchange record) before saving — a rate of 1.0 would book "
			  "base amounts equal to the {1} amounts.").format(
				_(doc.doctype), doc.currency, company_currency, txn_date)
		)
