from __future__ import unicode_literals
import frappe
from frappe import _
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.utils import flt


def _run_step(label, fn):
	"""Run one after_migrate step in isolation. A failure in one step must NOT
	abort the rest — before this guard, an early step raising (e.g. during a
	Frappe Cloud deploy) skipped everything after it, including
	_unblock_avientek_module, so GM-CS users lost the Sales Team workspace +
	number cards (prod 2026-07-08). Each step commits on success; on failure it
	rolls back its own partial work, logs, and we continue."""
	try:
		fn()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"after_migrate step failed: {label}",
			message=frappe.get_traceback(),
		)
		print(f"[after_migrate] step {label!r} FAILED (continuing) — see Error Log")


def after_migrate():
	# Jithin 2026-05-15 — default PRF print format = "Payment Voucher Fast".
	# Idempotent via make_property_setter.
	steps = [
		("item_search_fields", lambda: make_property_setter(
			"Item", None, "search_fields",
			"item_name,description,item_group,customer_code,part_number",
			"Data", for_doctype="Doctype")),
		("prf_default_print_format", lambda: make_property_setter(
			"Payment Request Form", None, "default_print_format",
			"Payment Voucher Fast", "Data", for_doctype="Doctype")),
		("create_asset_dam_fields", _create_asset_dam_fields),
		("create_so_po_special_price_fields", _create_so_po_special_price_fields),
		("create_po_stock_availability_field", _create_po_stock_availability_field),
		("create_so_end_user_project_fields", _create_so_end_user_project_fields),
		# #0614: the Avientek Selling Price drives a quote line's Rate. ERPNext's
		# own Rate / Margin / Discount on the line, when typed, set a core
		# margin that later re-priced the quote — make them read-only.
		("quotation_item_core_pricing_read_only", lambda: [
			make_property_setter("Quotation Item", f, "read_only", "1", "Check",
			                     for_doctype=False, validate_fields_for_doctype=False)
			for f in ("rate", "margin_type", "margin_rate_or_amount",
			          "discount_percentage", "discount_amount")]),
		# #0608 (Jithin): Brand on Purchase Invoice lines is a standard field,
		# filled on every line, but hidden — and the report column picker
		# leaves hidden fields out. Show it so Purchase Invoice reports can
		# add a Brand column. Read-only: it comes from the Item.
		("pi_item_brand_visible", lambda: [
			make_property_setter("Purchase Invoice Item", "brand", prop, "0" if prop == "hidden" else "1",
			                     "Check", for_doctype=False, validate_fields_for_doctype=False)
			for prop in ("hidden", "read_only")]),
		("create_margin_markup_carry_fields", _create_margin_markup_carry_fields),
		("prf_bank_fields_allow_on_submit", _prf_bank_fields_allow_on_submit),
		("so_po_item_derived_fields_allow_on_submit", _so_po_item_derived_fields_allow_on_submit),
		("ensure_project_l2_role", _ensure_project_l2_role),
		# Must precede create_project_enhancement_fields, which pins the
		# Project field order — see _create_project_contact_fields.
		("project_contact_fields", _create_project_contact_fields),
		("project_edit_lock_fields", _create_project_edit_lock_fields),
		("create_project_enhancement_fields", _create_project_enhancement_fields),
		("deactivate_old_quotation_workflows", _deactivate_old_quotation_workflows),
		("fix_quotation_item_calc_layout", _fix_quotation_item_calc_layout),
		("fix_global_field_settings", _fix_global_field_settings),
		("enforce_custom_role_permissions", _enforce_custom_role_permissions),
		("enforce_export_permissions", _enforce_export_permissions),
		("sync_payment_voucher_formats", _sync_payment_voucher_formats),
		("sync_sales_team_workspace", _sync_sales_team_workspace),
		("prf_connection_links", _ensure_prf_connection_links),
		("unblock_avientek_module", _unblock_avientek_module),
		("unblock_projects_module", _unblock_projects_module_for_project_users),
		# saudi.sales 2026-07-15 (TSK-00519): non-admin users with a Report
		# User Permission (apply_to_all_doctypes) got a fully BLANK workspace
		# dashboard. With System Settings "Apply Strict User Permissions" ON,
		# Frappe applies the Report restriction to a Number Card via its
		# `report_name` Link→Report field; the sales cards have report_name
		# EMPTY, and strict mode rejects the empty link → every number card is
		# permission-filtered out of get_desktop_page (admins bypass, so it's
		# invisible to them). Marking report_name to ignore user permissions
		# makes the dashboard cards render regardless of a user's Report/report
		# restrictions. Site-wide, idempotent. (Proven on a prod-data restore.)
		("number_card_ignore_report_up", lambda: make_property_setter(
			"Number Card", "report_name", "ignore_user_permissions", 1, "Check")),
		# ng@avientek.com 2026-08-19 (#0503): the Print Format dropdown was EMPTY
		# for sales users, so they could not pick a print format for a quote (and
		# the quote fell back to a format that didn't show the price they expected).
		# SAME root cause as the blank-dashboard number cards above: with "Apply
		# Strict User Permissions" ON, a user who has a Report User Permission has
		# the Print Format list filtered by its `report` Link→Report field — and
		# every DOCUMENT print format (quote formats etc.) has `report` EMPTY, so
		# strict mode rejects them all and the dropdown returns 0 rows. The `report`
		# field only matters for report-type print formats; ignoring user
		# permissions on it lets document formats show for everyone. Proven on a
		# prod-data restore: ng went 0 → 14 Quotation formats. Site-wide, idempotent.
		("print_format_ignore_report_up", lambda: make_property_setter(
			"Print Format", "report", "ignore_user_permissions", 1, "Check")),
		("quotation_valuation_allow_on_submit", _allow_quotation_cost_fields_after_submit),
		("quotation_expected_closing_date_allow_on_submit", _allow_quotation_expected_closing_date_after_submit),
		("quotation_valid_till_date_allow_on_submit", _allow_quotation_valid_till_and_date_after_submit),
		("quote_finance_processing_editable", _make_quote_finance_processing_editable),
		("label_eta_date_and_note_fields", _label_eta_date_and_note_fields),
		("free_stock_report_sales_manager_roles", _free_stock_report_sales_manager_roles),
		("disable_prepared_reports", _disable_prepared_reports),
		("backfill_asset_owner_company", _backfill_asset_owner_company),
		# #0556 (accounts.ksa, AS-0926-00001): saving an asset with depreciation
		# inserts an Asset Depreciation Schedule whose `company` is fetched from
		# the asset AFTER Frappe's create-permission check, so under "Apply
		# Strict User Permissions" a Company-restricted user is refused ("linked
		# to Company 'empty'... need 'create' permission"). The schedule always
		# belongs to an asset whose company IS checked, so the field can safely
		# ignore User Permissions. Idempotent.
		("asset_depr_schedule_company_ignore_up", lambda: make_property_setter(
			"Asset Depreciation Schedule", "company", "ignore_user_permissions", 1, "Check")),
		("backfill_ksa_vat_from_tax_id", _backfill_ksa_vat_from_tax_id),
		("seed_quotation_approval_v3_workflow", _seed_quotation_approval_v3_workflow),
		("purge_custom_quote_project_field", _purge_custom_quote_project_field),
		("lead_type_consolidation", _lead_type_consolidation),
		("contact_crm_fields", _create_contact_crm_fields),
	]
	for label, fn in steps:
		_run_step(label, fn)


def _ensure_project_l2_role():
	"""Project enhancement (Rahul 2026-08-22): the approver role that gates
	status/date changes on an Approved Project (see
	avientek.events.project.enforce_l2_approval). Idempotent."""
	if not frappe.db.exists("Role", "Project L2 Approver"):
		frappe.get_doc({
			"doctype": "Role",
			"role_name": "Project L2 Approver",
			"desk_access": 1,
		}).insert(ignore_permissions=True)


# Shown under both USD budget columns on the Project form. Rahul 2026-09-08
# asked for the refresh instruction to live ON the field, so a user who wants a
# newer rate can see how to get one without asking anyone.
_RATE_REFRESH_HINT = (
	"Converted from the company currency at the frozen Exchange Rate below. "
	"To refresh the rate, re-enter Budget Amount / Budget Value and save."
)


def _create_project_enhancement_fields():
	"""Rahul 2026-08-22 — Project module enhancement. Adds a sales-pipeline
	layer to Project in a new 'Project Details' section right after Department,
	laid out in two columns (column break).

	The 8-value pipeline status is a NEW field (custom_project_status); the
	standard `status` (Open/Completed/Cancelled) is deliberately left untouched
	so ERPNext's own project logic is unaffected. Idempotent.

	Client meeting 2026-09-08 (Rahul):
	  * Budget Amount and Budget Value were split across the column break
	    (amount in column 1, value stranded in column 2 after "Project by").
	    They are now adjacent in column 1, each followed by its USD twin.
	  * Two read-only USD columns + the frozen rate that produced them
	    (see avientek.events.project.set_budget_usd).
	  * Focused Brands (keyed in by hand since 2026-09-10, when the client
	    cancelled the auto-fetch from the customer's Lead)."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	# Rahul follow-up 2026-08-25: "Discussion" removed from the status list
	# (item 7); "Sales Person" relabelled "Assigned to Sales Person" (item 3);
	# "Parent Sales Person" added, auto-filled from the assigned SP's tree
	# parent (item 1); "Probabilities" removed (item 2, deleted below).
	status_options = "\n".join([
		"Open", "In Progress", "Negotiation",
		"Finalisation", "Approved", "Closed", "Lost",
	])

	fields = [
		{"fieldname": "custom_project_details_sb", "fieldtype": "Section Break",
		 "label": "Project Details", "insert_after": "department"},
		# ── Column 1 ──
		# Rahul 2026-10-13: Project Status is mandatory, defaulting to Open
		# (existing blanks backfilled by patches.project_status_mandatory).
		{"fieldname": "custom_project_status", "fieldtype": "Select",
		 "label": "Project Status", "options": status_options,
		 "reqd": 1, "default": "Open",
		 "insert_after": "custom_project_details_sb"},
		{"fieldname": "custom_sales_person", "fieldtype": "Link",
		 "label": "Assigned to Sales Person", "options": "Sales Person",
		 "insert_after": "custom_project_status", "ignore_user_permissions": 1},
		{"fieldname": "custom_parent_sales_person", "fieldtype": "Link",
		 # #0522: Parent Sales Person is now user-selectable, independent of the
		 # Assigned Sales Person (read_only 1 -> 0). set_parent_sales_person only
		 # fills it as a convenience when the user leaves it blank.
		 "label": "Parent Sales Person", "options": "Sales Person", "read_only": 0,
		 "insert_after": "custom_sales_person", "ignore_user_permissions": 1},
		# Manu 2026-10-31: Territory is mandatory.
		{"fieldname": "custom_territory", "fieldtype": "Link",
		 "label": "Territory", "options": "Territory", "reqd": 1,
		 "insert_after": "custom_parent_sales_person", "ignore_user_permissions": 1},
		# ── Budget block (Rahul 2026-09-08) ──
		# Amount and Value sit together, each immediately followed by its
		# read-only USD twin, then the single frozen rate that produced both.
		# The company-currency fields carry `options: custom_company_currency`
		# so they render in the COMPANY's symbol (AED) rather than the system
		# default — the conversion is defined as company currency → USD.
		{"fieldname": "custom_budget_amount", "fieldtype": "Currency",
		 "label": "Budget Amount", "options": "custom_company_currency",
		 "insert_after": "custom_territory"},
		{"fieldname": "custom_budget_amount_usd", "fieldtype": "Currency",
		 "label": "Budget Amount (USD)", "options": "USD", "read_only": 1,
		 "insert_after": "custom_budget_amount",
		 "description": _RATE_REFRESH_HINT},
		# Manu 2026-10-31: Budget Value is the sum of the Focused Brands
		# values (avientek.events.project.set_budget_value_from_brands).
		{"fieldname": "custom_budget_value", "fieldtype": "Currency",
		 "label": "Budget Value", "options": "custom_company_currency",
		 "read_only": 1, "description": "Sum of the Focused Brands values.",
		 "insert_after": "custom_budget_amount_usd"},
		{"fieldname": "custom_budget_value_usd", "fieldtype": "Currency",
		 "label": "Budget Value (USD)", "options": "USD", "read_only": 1,
		 "insert_after": "custom_budget_value",
		 "description": _RATE_REFRESH_HINT},
		{"fieldname": "custom_exchange_rate", "fieldtype": "Float",
		 "label": "Exchange Rate (per 1 USD)", "read_only": 1, "precision": "9",
		 "insert_after": "custom_budget_value_usd",
		 "description": (
			 "Company currency per 1 USD, frozen at the moment the budget was "
			 "last entered — the USD columns do not move with the market. "
			 "To pick up today's rate, re-enter Budget Amount / Budget Value "
			 "and save.")},
		# Holds the company's default currency (AED) so the Currency fields
		# above know which symbol to render. Set on validate; never keyed in.
		{"fieldname": "custom_company_currency", "fieldtype": "Data",
		 "label": "Company Currency", "read_only": 1, "hidden": 1,
		 "insert_after": "custom_exchange_rate"},
		{"fieldname": "custom_expected_closing_date", "fieldtype": "Date",
		 "label": "Expected Closing Date", "insert_after": "custom_company_currency"},
		# ── Column 2 ──
		{"fieldname": "custom_project_details_cb", "fieldtype": "Column Break",
		 "insert_after": "custom_expected_closing_date"},
		{"fieldname": "custom_created_by", "fieldtype": "Link", "label": "Created By",
		 "options": "User", "read_only": 1,
		 "insert_after": "custom_project_details_cb", "ignore_user_permissions": 1},
		{"fieldname": "custom_project_by", "fieldtype": "Link", "label": "Project by",
		 "options": "Sales Person", "insert_after": "custom_created_by",
		 "ignore_user_permissions": 1},
		# Focused Brands, keyed in by hand (Sridhar 2026-09-10; client cancelled
		# the auto-fetch from the customer's Lead). 2026-09-24: changed from a
		# tag-style Table MultiSelect to a grid (Brand + Value per row). Same
		# child doctype + parentfield, so existing Project rows carry over
		# untouched (Value blank); Lead keeps its Table MultiSelect.
		{"fieldname": "custom_focused_brands", "fieldtype": "Table",
		 "label": "Focused Brands", "options": "Focused Brands", "read_only": 0,
		 "insert_after": "custom_project_by", "allow_on_submit": 0,
		 "description": ""},
		# Manu 2026-10-31: a project can be for a Lead that is not a Customer
		# yet. Shown next to Customer; the Lead's Connections panel lists the
		# project, and converting the Lead fills in the Customer
		# (avientek.events.customer._link_projects_from_lead).
		{"fieldname": "custom_lead", "fieldtype": "Link",
		 "label": "Lead", "options": "Lead", "insert_after": "customer",
		 "depends_on": "eval:!doc.customer || doc.custom_lead"},
	]

	for f in fields:
		f["dt"] = "Project"
		cf_name = f"Project-{f['fieldname']}"
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field("Project", f)
		else:
			upd = {k: f[k] for k in
			       ("fieldtype", "label", "options", "insert_after", "read_only",
			        "ignore_user_permissions", "description", "precision", "hidden",
			        "reqd", "default", "depends_on")
			       if k in f}
			if upd:
				frappe.db.set_value("Custom Field", cf_name, upd)

	# Manu 2026-10-31: Customer / Lead were hidden in the collapsed
	# "Customer Details" section, so the project never looked linked.
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter
	make_property_setter("Project", "customer_details", "collapsible", 0, "Check",
	                     validate_fields_for_doctype=False)

	# Item 2 (Rahul 2026-08-25): remove the Probabilities field added on
	# 2026-08-22. Idempotent — only deletes if it still exists.
	if frappe.db.exists("Custom Field", "Project-custom_probabilities"):
		frappe.delete_doc("Custom Field", "Project-custom_probabilities",
		                  ignore_permissions=True, force=True)

	# Item 4 (Rahul 2026-08-25): move the standard Company field to the top of
	# the form (just under Project Name). A standard field can ONLY be reordered
	# via a DocType `field_order` Property Setter — Meta.sort_fields honours a
	# field's own `insert_after` for CUSTOM fields only and ignores it for
	# standard fields, so the earlier insert_after PS was a silent no-op
	# (company stayed in "Costing and Billing"). Layout only, no logic change.
	_move_project_company_to_top()

	# Backfill 'Created By' on existing projects from the built-in `owner`
	# (the real creator) — the before_insert stamp only fires for NEW projects,
	# so without this every pre-existing project shows a blank Created By.
	# Idempotent: only fills rows that are still empty.
	frappe.db.sql(
		"""UPDATE `tabProject`
		   SET custom_created_by = owner
		   WHERE IFNULL(custom_created_by, '') = '' AND IFNULL(owner, '') != ''"""
	)

	# Item 1 (Rahul 2026-08-25): backfill Parent Sales Person on existing
	# projects from the Assigned Sales Person's tree parent. Idempotent.
	frappe.db.sql(
		"""UPDATE `tabProject` p
		   JOIN `tabSales Person` sp ON sp.name = p.custom_sales_person
		   SET p.custom_parent_sales_person = sp.parent_sales_person
		   WHERE IFNULL(p.custom_sales_person, '') != ''"""
	)

	# Rahul 2026-09-08: fill the USD columns on projects that already carry a
	# budget, so the new columns aren't blank across the existing pipeline.
	_backfill_project_budget_usd()


def _backfill_project_budget_usd():
	"""One-off-shaped but idempotent: stamp company currency, today's rate and
	the USD budget figures onto existing projects that have a budget but no
	rate yet. Only touches rows where custom_exchange_rate is still empty, so a
	rerun never re-rates a project the users have already seen (the whole point
	of the frozen rate)."""
	from avientek.events.project import _usd_rate

	rows = frappe.db.sql(
		"""SELECT p.name, p.company,
		          IFNULL(p.custom_budget_amount, 0) AS amount,
		          IFNULL(p.custom_budget_value, 0)  AS value
		   FROM `tabProject` p
		   WHERE IFNULL(p.custom_exchange_rate, 0) = 0
		     AND (IFNULL(p.custom_budget_amount, 0) != 0
		          OR IFNULL(p.custom_budget_value, 0) != 0)""",
		as_dict=True,
	)
	if not rows:
		return

	# Match the precision the save path uses (doc.precision(...)), so a
	# backfilled project doesn't shift value the first time someone saves it.
	usd_precision = frappe.get_precision("Project", "custom_budget_amount_usd") or 2

	# One rate lookup per company, not per project.
	rate_cache = {}
	for r in rows:
		if r.company not in rate_cache:
			ccy = frappe.get_cached_value("Company", r.company, "default_currency") \
				if r.company else None
			rate_cache[r.company] = (ccy, _usd_rate(ccy))
		company_currency, rate = rate_cache[r.company]
		if not rate or rate <= 0:
			continue
		frappe.db.set_value(
			"Project", r.name,
			{
				"custom_company_currency": company_currency or "",
				"custom_exchange_rate": rate,
				"custom_budget_amount_usd": flt(flt(r.amount) / rate, usd_precision),
				"custom_budget_value_usd": flt(flt(r.value) / rate, usd_precision),
			},
			update_modified=False,
		)
	print(f"[after_migrate] backfilled USD budget on {len(rows)} project(s)")


def _move_project_company_to_top():
	"""Reorder the standard Project `company` field to just under Project Name.

	Standard fields are reordered ONLY through a DocType-level `field_order`
	Property Setter (this is exactly what Customize Form writes). An
	`insert_after` Property Setter on a standard field is ignored by
	Meta.sort_fields, which is why the first attempt never moved it.

	Idempotent: the order is rebuilt from the CURRENT meta each run (so it
	always matches the deployed ERPNext version's field set) with `company`
	moved to right after `project_name`; running it again produces the same
	order. Also clears the stale, ineffective insert_after PS from the first
	attempt.

	The field_order PS must be dropped BEFORE meta is read (2026-09-08): once
	written, it PINS every field's position, and Meta.sort_fields then honours
	it over a custom field's own `insert_after`. So re-positioning an existing
	custom field in _create_project_enhancement_fields had no visible effect —
	the field kept the slot recorded in the stored order (this is exactly how
	Budget Value stayed stranded in column 2 after being moved to column 1).
	Deleting it first makes get_meta fall back to natural insert_after order,
	which is the order we then want to freeze."""
	import json

	if frappe.db.exists("Property Setter", "Project-company-insert_after"):
		frappe.delete_doc("Property Setter", "Project-company-insert_after",
		                  ignore_permissions=True, force=True)

	# Drop the previous run's pinned order so the meta below reflects the
	# CURRENT insert_after values rather than yesterday's layout.
	for ps in frappe.get_all(
		"Property Setter",
		filters={"doc_type": "Project", "property": "field_order",
		         "doctype_or_field": "DocType"},
		pluck="name",
	):
		frappe.delete_doc("Property Setter", ps, ignore_permissions=True, force=True)

	frappe.clear_cache(doctype="Project")
	meta = frappe.get_meta("Project")
	order = [df.fieldname for df in meta.fields]
	if "company" not in order or "project_name" not in order:
		return
	order.remove("company")
	order.insert(order.index("project_name") + 1, "company")

	frappe.make_property_setter(
		{
			"doctype": "Project",
			"doctype_or_field": "DocType",
			"property": "field_order",
			"value": json.dumps(order),
		},
		is_system_generated=False,
	)
	frappe.clear_cache(doctype="Project")


def _so_po_item_derived_fields_allow_on_submit():
	"""#0506 (Avientek Electronics Trading LLC, SO-FZCO-25-03429): requesting an
	update on a submitted Sales Order failed with
	"Cannot Update After Submit — Row #28: Not allowed to change Brand after
	submission from None to Sennheiser."

	Real cause (traced on a prod-data restore): the SO's `before_save` hook
	`avientek.events.sales_order.update_eta_in_po` re-saves the LINKED, already
	submitted Purchase Order (PO-LLC-25-01712) to push ETA down. On that
	`po.save()`, ERPNext's item-details fetch re-populates read-only display
	fields that were left EMPTY on older rows — `Purchase Order Item.brand`
	None → "Sennheiser" — and the post-submit field guard (allow_on_submit=0)
	blocks the whole save, so the SO update never goes through.

	Verified the re-save touches ONLY these derived display fields — no rate,
	amount, qty, tax or total changed and the grand total was identical — so
	letting the derived value be written after submit is safe.

	Fix the WHOLE set of read-only derived fields at once (same lesson as the
	PRF bank fields — fixing one at a time just moves the error to the next
	empty derived field on the next document / the sibling doctype), on BOTH
	the Sales Order Item (the update flow re-saves the SO too) and the Purchase
	Order Item (the doctype that actually threw here). All are read-only and
	populated only from the item / item tax template. Idempotent."""
	so_item_fields = ("brand", "part_number", "gst_treatment", "grant_commission")
	po_item_fields = ("brand", "part_number", "gst_treatment", "is_fixed_asset")
	for fieldname in so_item_fields:
		make_property_setter("Sales Order Item", fieldname, "allow_on_submit", 1, "Check")
	for fieldname in po_item_fields:
		make_property_setter("Purchase Order Item", fieldname, "allow_on_submit", 1, "Check")


def _prf_bank_fields_allow_on_submit():
	"""Jithin/Orders.Mea 2026-08-18 (SUP-2026-00014): Finance Controller must be
	able to change bank/party Details on a submitted (pre-release) Payment
	Request Form. Editing Issued Bank / Party Bank Account / Receiving Bank /
	Party fires JS handlers that re-populate dependent fields — and any field
	with allow_on_submit=0 then throws "Cannot Update After Submit" (e.g.
	"Account No", "Address"). The issued-side fields (account, account_no,
	bank_letter, issued_currency) were already allow_on_submit=1 — which is why
	#0491's bank_letter-only fix was incomplete. This covers the full set of
	AUTO-POPULATED party/bank/address fields so editing any bank detail before
	release no longer trips the guard. Read-only/derived fields; workflow
	role/state still govern who may edit. Idempotent (Property Setter)."""
	for fieldname in (
		"account_number", "iban", "bank", "swift_code",          # party bank account
		"address_display", "supplier_address", "party_name",     # party / address
		"receiving_bank", "receiving_account",                    # internal-transfer bank
		"receving_account_no", "receiving_currency",              # (sic) IT account no + currency
	):
		make_property_setter("Payment Request Form", fieldname, "allow_on_submit", 1, "Check")


def _allow_quotation_cost_fields_after_submit():
	"""Rahul 2026-07-15 (QN-FZCO-26-00340): "Cannot Update After Submit —
	Row #N: Not allowed to change Valuation Rate after submission from
	4889.700565217 to 4889.700565217391" blocked post-submit edits (the
	Request-for-Update / Cancellation-Check flow).

	Cause: ERPNext refetches Quotation Item.valuation_rate from the Item
	master on every save at full float precision; the stored value is rounded,
	so on a submitted-doc edit the two differ and the immutable-field check
	(the field is allow_on_submit=0) throws — even though nothing meaningful
	changed. Marking the recomputed cost fields allow_on_submit lets the check
	skip them, so a cosmetic valuation refresh no longer blocks the edit.
	Idempotent. custom_final_valuation_rate derives from valuation_rate, so it
	gets the same treatment to avoid the block simply shifting to it."""
	for fieldname in ("valuation_rate", "custom_final_valuation_rate"):
		make_property_setter("Quotation Item", fieldname, "allow_on_submit", 1, "Check")


def _make_quote_finance_processing_editable():
	"""#0566 (Orders.Mea): Finance (%) and Processing (%) on quotation lines are
	editable like Shipping (%) — the minimum (the item's Item Price value) is
	enforced in quotation.js. Clears read_only on both tables; the Optional
	Item copies are DB-only (cloned by clone_quotation_item_custom_fields_to_
	optional_item), so the fixture alone can't reach them. Idempotent."""
	names = [
		f"{dt}-{fn}"
		for dt in ("Quotation Item", "Optional Item")
		for fn in ("custom_finance_", "custom_transport_")
	]
	changed = False
	for name in names:
		if frappe.db.get_value("Custom Field", name, "read_only"):
			frappe.db.set_value("Custom Field", name, "read_only", 0)
			changed = True
	if changed:
		for dt in ("Quotation Item", "Optional Item", "Quotation"):
			frappe.clear_cache(doctype=dt)


def _disable_prepared_reports():
	"""#0579 (Jithin): no report runs as a background "Prepared Report" — users
	get the result directly. Frappe switches a script report back to prepared
	once it runs for 15 s unless Disable Prepared Report Automation is set, so
	both are set; re-applied on every migrate because standard reports are
	re-synced from their JSON. Idempotent."""
	frappe.db.sql(
		"""UPDATE `tabReport`
		   SET prepared_report = 0, disable_prepared_report_automation = 1
		   WHERE prepared_report = 1 OR IFNULL(disable_prepared_report_automation, 0) = 0"""
	)
	frappe.clear_cache(doctype="Report")


def _free_stock_report_sales_manager_roles():
	"""#0578: dr@ (CSM / GM-CS / Sales Support L2) could not open the
	Avientek Free Stock report — none of his roles were on it. Added through
	a Custom Role, which survives avientek_reports' report sync. A Custom
	Role REPLACES the report's own roles, so the existing ones are kept in
	it. Idempotent."""
	report = "Avientek Free Stock"
	if not frappe.db.exists("Report", report):
		return
	extra = [r for r in ("CSM", "GM-CS", "Sales Support L2") if frappe.db.exists("Role", r)]
	name = frappe.db.get_value("Custom Role", {"report": report}, "name")
	if name:
		doc = frappe.get_doc("Custom Role", name)
	else:
		doc = frappe.new_doc("Custom Role")
		doc.report = report
		doc.ref_doctype = frappe.db.get_value("Report", report, "ref_doctype")
		for role in frappe.get_all("Has Role", filters={"parent": report, "parenttype": "Report"}, pluck="role"):
			doc.append("roles", {"role": role})
	have = {d.role for d in doc.roles}
	for role in extra:
		if role not in have:
			doc.append("roles", {"role": role})
	doc.save(ignore_permissions=True) if name else doc.insert(ignore_permissions=True)


def _label_eta_date_and_note_fields():
	"""Rahul 2026-10-13 (point 8): PO and SO lines had two columns both
	labelled "ETA" — the date `eta` and the free-text `avientek_eta` — so
	users could not tell which one they were filling. Label them "ETA Date"
	and "ETA Note". The fixture covers the rest; Purchase Order Item-eta
	exists only in the database, so the fixture alone can't reach it.
	Idempotent."""
	labels = {
		"Purchase Order Item-eta": "ETA Date",
		"Sales Order Item-eta": "ETA Date",
		"Purchase Order Item-avientek_eta": "ETA Note",
		"Sales Order Item-avientek_eta": "ETA Note",
		"Purchase Order-avientek_eta": "ETA Note",
		"Purchase Order Item-eta_history_text": "ETA History",
	}
	changed = False
	for name, label in labels.items():
		current = frappe.db.get_value("Custom Field", name, "label")
		if current is not None and current != label:
			frappe.db.set_value("Custom Field", name, "label", label)
			changed = True
	if changed:
		for dt in ("Purchase Order", "Purchase Order Item", "Sales Order", "Sales Order Item"):
			frappe.clear_cache(doctype=dt)

def _allow_quotation_valid_till_and_date_after_submit():
	"""#0583 (Orders.Mea): Valid Till is editable on a submitted Quotation, and
	Date too when the probability is 100% - no workflow step. The 100% rule is
	enforced by avientek.events.quotation.validate_quotation_dates_after_submit;
	read_only_depends_on keeps Date locked on the form otherwise. Idempotent."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	for fieldname in ("valid_till", "transaction_date"):
		make_property_setter("Quotation", fieldname, "allow_on_submit", 1, "Check")
	make_property_setter(
		"Quotation", "transaction_date", "read_only_depends_on",
		"eval:doc.docstatus==1 && doc.probabilities!='100%'", "Code",
	)
	frappe.clear_cache(doctype="Quotation")


def _allow_quotation_expected_closing_date_after_submit():
	"""Sammish 2026-09-24: Expected Closing Date must be editable on a submitted
	Quotation (like Sales Person). Who may change it, and when approval is
	needed, is enforced by
	avientek.events.quotation.validate_expected_closing_date_change.
	The field is a site-only Custom Field (not in fixtures), so flip it here.
	Idempotent."""
	name = "Quotation-expected_closing_dates"
	if frappe.db.exists("Custom Field", name) and not frappe.db.get_value(
		"Custom Field", name, "allow_on_submit"
	):
		frappe.db.set_value("Custom Field", name, "allow_on_submit", 1)
		frappe.clear_cache(doctype="Quotation")
	# Rahul 2026-10-12: at 75%+ the date may be set / changed ONCE without
	# approval. This hidden flag records that the one change has been used.
	if frappe.db.exists("Custom Field", name) and not frappe.db.exists(
		"Custom Field", "Quotation-custom_ecd_changed_at_high_probability"
	):
		from frappe.custom.doctype.custom_field.custom_field import create_custom_field
		create_custom_field("Quotation", {
			"fieldname": "custom_ecd_changed_at_high_probability",
			"label": "Expected Closing Date Changed at 75%+",
			"fieldtype": "Check",
			"insert_after": "expected_closing_dates",
			"hidden": 1,
			"read_only": 1,
			"allow_on_submit": 1,
			"no_copy": 1,
		})


def _backfill_asset_owner_company():
	"""#0544 follow-up: existing assets (incl. submitted) with a blank Asset
	Owner / Asset Owner Company are unreadable for Company-restricted users
	under strict User Permissions. Fill them from the asset's own company —
	same default avientek.events.asset.default_asset_owner_company applies on
	save. Ownership fields only (no GL / depreciation impact). Idempotent."""
	frappe.db.sql(
		"""UPDATE `tabAsset`
		   SET asset_owner = 'Company'
		   WHERE IFNULL(asset_owner, '') = '' AND IFNULL(company, '') != ''"""
	)
	frappe.db.sql(
		"""UPDATE `tabAsset`
		   SET asset_owner_company = company
		   WHERE asset_owner = 'Company'
		     AND IFNULL(asset_owner_company, '') = ''
		     AND IFNULL(company, '') != ''"""
	)


def _backfill_ksa_vat_from_tax_id():
	"""KSA ZATCA B2B detection: fill ksa_compliance's
	custom_vat_registration_number from ERPNext Tax ID on existing customers
	where it is empty and Tax ID is a valid-format Saudi VAT number (see
	avientek.events.customer.sync_ksa_vat_from_tax_id). 16 customers invoiced
	by AVIENTEK TRADING LLC since ZATCA go-live were being reported as
	Simplified/B2C. Idempotent; never overwrites."""
	if not frappe.db.has_column("Customer", "custom_vat_registration_number"):
		return
	frappe.db.sql(
		"""UPDATE `tabCustomer`
		   SET custom_vat_registration_number = TRIM(tax_id)
		   WHERE IFNULL(custom_vat_registration_number, '') = ''
		     AND TRIM(IFNULL(tax_id, '')) REGEXP '^3[0-9]{13}3$'"""
	)


def _unblock_projects_module_for_project_users():
	"""#0589 (Rahul 2026-11-07): the Projects workspace was missing from the
	sidebar for many users who can open projects, e.g. sa@ (Projects User,
	Sales Support L2) on Module Profile "CSM", which blocks the Projects module.
	30 such users on prod (CSM, Accounts L2, Procurement 2, Sales Team 1-L1).

	Unlike Avientek, Projects stays blocked for users who cannot read Project:
	only Module Profiles used by such a user, and those users' own block rows,
	are cleaned. Same caches cleared as _unblock_avientek_module."""
	roles = {
		p.role for p in frappe.get_meta("Project").permissions
		if p.read and not p.permlevel and p.role not in ("All", "Guest")
	}
	if not roles:
		return
	users = set(frappe.get_all("Has Role", filters={
		"role": ["in", list(roles)], "parenttype": "User",
	}, pluck="parent"))
	users &= set(frappe.get_all("User", filters={"enabled": 1, "user_type": "System User"}, pluck="name"))
	if not users:
		return
	profiles = {p for p in frappe.get_all("User", filters={"name": ["in", list(users)]},
	                                      pluck="module_profile") if p}
	blocked = frappe.get_all("Block Module", filters={"module": "Projects"},
	                         fields=["name", "parent", "parenttype"])
	to_delete = [b.name for b in blocked
	             if (b.parenttype == "User" and b.parent in users)
	             or (b.parenttype == "Module Profile" and b.parent in profiles)]
	if not to_delete:
		return
	frappe.db.delete("Block Module", {"name": ["in", to_delete]})
	cleaned_profiles = {b.parent for b in blocked
	                    if b.parenttype == "Module Profile" and b.name in to_delete}
	touched = {b.parent for b in blocked if b.parenttype == "User" and b.name in to_delete}
	if cleaned_profiles:
		touched |= set(frappe.get_all("User", filters={
			"module_profile": ["in", list(cleaned_profiles)], "enabled": 1}, pluck="name"))
	frappe.db.commit()
	for u in touched:
		frappe.clear_cache(user=u)
		# The sidebar reads the block list from the CACHED User doc, which
		# clear_cache(user=) leaves in place.
		frappe.clear_document_cache("User", u)
	frappe.cache.delete_value("workspace_sidebar_items")


def _unblock_avientek_module():
	"""Keep the Avientek + Avientek Reports modules UNblocked on every Module
	Profile AND User, every migrate.

	Frappe v15's desk sidebar hides a workspace whose `module` is blocked for
	the user. The Sales Team workspace is module=Avientek, so a GM-CS / CS user
	whose Module Profile blocks 'Avientek' can't see it even with the right
	roles + read perms (Jithin 2026-05-19: Rahul; Sridhar 2026-07-06:
	st@/Shijin Thomas). The one-time `unblock_avientek_module_for_module_profiles`
	patch fixes it once, but does NOT re-apply if a profile/user gets re-blocked
	later — so we re-assert it here idempotently (same pattern as the workspace
	sync + workflow re-seed).

	Cleans BOTH the Module Profile rows AND any direct User-level block rows,
	then re-saves affected users so their cached block_modules table syncs.
	No-op (a cheap scan) when nothing is blocked.
	"""
	UNBLOCK = ("Avientek", "Avientek Reports")
	rows = frappe.db.get_all(
		"Block Module",
		filters={
			"module": ["in", UNBLOCK],
			"parenttype": ["in", ("Module Profile", "User")],
		},
		fields=["parent", "parenttype"],
	)
	if not rows:
		return

	profiles = {r.parent for r in rows if r.parenttype == "Module Profile"}
	users = {r.parent for r in rows if r.parenttype == "User"}

	# Drop the block rows at both levels in one shot.
	frappe.db.delete("Block Module", {
		"module": ["in", UNBLOCK],
		"parenttype": ["in", ("Module Profile", "User")],
	})

	# Users inheriting a now-cleaned profile also need their cached table synced.
	if profiles:
		for u in frappe.db.get_all(
			"User",
			filters={"module_profile": ["in", list(profiles)], "enabled": 1},
			pluck="name",
		):
			users.add(u)

	frappe.db.commit()

	# NOTE: Administrator's cache MUST be cleared when it was the blocked party.
	# Frappe filters Number Card / Dashboard Chart visibility by
	# get_modules_from_all_apps_for_user(), which subtracts *Administrator's*
	# blocked modules GLOBALLY for every user (frappe/config/__init__.py) — on
	# top of the per-user list. So a stale cached Administrator doc with Avientek
	# still blocked hides all module=Avientek number cards for EVERY user, even
	# though the workspace itself (filtered only by the user's own block list)
	# still renders. This exact mismatch caused a long prod hunt on 2026-07-15
	# (saudi.sales: workspace visible but body blank). Only Guest is skipped.
	admin_was_blocked = "Administrator" in users
	for u in users:
		if u == "Guest":
			continue
		try:
			frappe.clear_cache(user=u)
		except Exception:
			pass
	try:
		frappe.cache.delete_value("workspace_sidebar_items")
	except Exception:
		pass

	print(
		f"[after_migrate] Unblocked Avientek module: cleared block rows on "
		f"{len(profiles)} profile(s) + synced {len(users)} user(s)"
		f"{' [Administrator was blocked — cleared its cache]' if admin_was_blocked else ''}"
	)


def _purge_custom_quote_project_field():
	"""Sridhar 2026-05-27: Custom Field Quotation-custom_quote_project keeps
	reappearing after live updates (module=None, not from our app's code or
	fixtures — likely re-added via Customize Form UI by someone). Deleted once
	via patch; this after_migrate hook ensures it stays gone on every bench
	migrate regardless of what re-creates it.
	"""
	field = "Quotation-custom_quote_project"
	if frappe.db.exists("Custom Field", field):
		frappe.delete_doc("Custom Field", field, ignore_permissions=True, force=True)
		frappe.db.commit()
		frappe.clear_cache(doctype="Quotation")
		print(f"[after_migrate] Purged stale Custom Field {field}")


def _sync_payment_voucher_formats():
	"""Push the on-disk Payment Voucher Professional + Fast print
	format JSON sources into their DB rows. Frappe's standard
	import path skips updating Print Format rows whose existing row
	has custom_format=1, so manual edits to the source JSON would
	otherwise never reach a running site. Calling the idempotent
	sync helper from after_migrate ensures every `bench migrate`
	re-syncs them — the helper is a no-op when DB already matches
	source, so it's safe to run on every migrate."""
	try:
		from avientek.patches.sync_payment_voucher_formats_v2026_04_27 import execute as _sync
		_sync()
	except Exception:
		frappe.log_error(
			title="after_migrate: PV format sync failed",
			message=frappe.get_traceback(),
		)


def _seed_quotation_approval_v3_workflow():
	"""Idempotent seed/refresh of the Quotation Approval Workflow Avientek (V3)
	on every migrate (Rahul/Sridhar 2026-05-08 — replaced the QAR 2-level
	flow with the SO-style Document Approval pattern). Source of truth lives
	in `avientek/patches/seed_quotation_approval_v3_workflow.py`."""
	try:
		from avientek.patches.seed_quotation_approval_v3_workflow import (
			seed,
		)
		seed()
	except Exception:
		frappe.log_error(
			title="after_migrate: Quotation V3 workflow seed failed",
			message=frappe.get_traceback(),
		)


def _block_prf_workflow_self_approval():
	"""Defensive re-assertion: set allow_self_approval=0 on every
	transition of every Payment Request Form workflow on every migrate.
	The patch in patches.txt does the one-shot retroactive fix; this
	helper guards against someone toggling it back to 1 in the UI
	(Sridhar 2026-05-06)."""
	try:
		from avientek.patches.block_prf_workflow_self_approval import (
			enforce_no_self_approval,
		)
		enforce_no_self_approval()
	except Exception:
		frappe.log_error(
			title="after_migrate: PRF self-approval block failed",
			message=frappe.get_traceback(),
		)


def _ensure_prf_connection_links():
	"""#0587 (Jithin 2026-11-03): PRFs stopped showing under the Connections of
	the Purchase Order they pay. patches.add_prf_dashboard_links had appended
	the links to the STANDARD DocType records (parenttype "DocType"), and every
	ERPNext update that reloads purchase_order.json etc. deletes and re-inserts
	the DocType, wiping those rows.

	Customize Form stores its links as custom rows (custom=1, parenttype
	"Customize Form"). Reloads leave those alone and Meta adds them back to the
	DocType, so recreate the link that way here, on every migrate.

	Only ONE field per doctype can drive the Connections count (Meta keeps a
	single non_standard_fieldnames entry; the last link row wins). The patch
	added both reference_name and document_reference, so whichever row came
	last decided, and PO-LLC-26-00752's PRF (document_reference only) showed 0.
	document_reference is the real document pointer on every line (reference_name
	holds the supplier bill no. for invoices), so keep that link alone and fill
	document_reference on the few older lines that only carry reference_name."""
	from avientek.patches.add_prf_dashboard_links import (
		CHILD_DOCTYPE, CHILD_TABLE_FIELDNAME, GROUP_LABEL, PRF_DOCTYPE, SOURCE_DOCTYPES,
	)
	if not frappe.db.exists("DocType", PRF_DOCTYPE):
		return
	for source in SOURCE_DOCTYPES:
		if not frappe.db.exists("DocType", source):
			continue
		# document_reference only, so filling it backs the count.
		frappe.db.sql(
			f"""UPDATE `tab{CHILD_DOCTYPE}` r JOIN `tab{source}` d ON d.name = r.reference_name
			    SET r.document_reference = r.reference_name
			    WHERE r.reference_doctype = %s AND IFNULL(r.document_reference, '') = ''""",
			source,
		)
		competing = frappe.get_all("DocType Link", filters={
			"parent": source, "link_doctype": PRF_DOCTYPE,
			"link_fieldname": ["!=", "document_reference"],
		}, pluck="name")
		changed = bool(competing)
		for name in competing:
			frappe.db.delete("DocType Link", name)
		if not frappe.db.exists("DocType Link", {
			"parent": source, "custom": 1, "link_doctype": PRF_DOCTYPE,
			"link_fieldname": "document_reference",
		}):
			frappe.get_doc({
				"doctype": "DocType Link",
				"parent": source,
				"parenttype": "Customize Form",
				"parentfield": "links",
				"custom": 1,
				"link_doctype": PRF_DOCTYPE,
				"link_fieldname": "document_reference",
				"parent_doctype": PRF_DOCTYPE,
				"table_fieldname": CHILD_TABLE_FIELDNAME,
				"group": GROUP_LABEL,
			}).db_insert()
			changed = True
		if changed:
			frappe.clear_cache(doctype=source)


def _sync_sales_team_workspace():
	"""Push the Sales Team workspace's `number_cards` table + content
	from on-disk sales_team.json into the DB record. Frappe's reload-doc
	doesn't always propagate child-table changes for Workspace, so without
	this hook every migrate would leave the workspace stuck on whatever
	rows were originally inserted. Idempotent — overwrites with the
	on-disk state on every migrate. Sridhar 2026-05-06."""
	try:
		from avientek.scripts.sync_sales_team_workspace import run as _sync
		_sync()
	except Exception:
		frappe.log_error(
			title="after_migrate: Sales Team workspace sync failed",
			message=frappe.get_traceback(),
		)


def _create_asset_dam_fields():
	"""Add Demo Asset Management custom fields to the standard ERPNext Asset doctype."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	fields = [
		{
			"dt": "Asset",
			"fieldname": "custom_dam_section",
			"fieldtype": "Section Break",
			"label": "Demo Asset Management",
			"insert_after": "gross_purchase_amount",
			"collapsible": 1,
		},
		{
			"dt": "Asset",
			"fieldname": "custom_is_demo_asset",
			"fieldtype": "Check",
			"label": "Is Demo Asset",
			"description": "Mark if this asset is designated for demo purposes",
			"insert_after": "custom_dam_section",
			"in_standard_filter": 1,
			"allow_on_submit": 1,
		},
		{
			"dt": "Asset",
			"fieldname": "custom_dam_status",
			"fieldtype": "Select",
			"label": "Demo Status",
			"options": "\nFree\nOn Demo\nIssued as Standby",
			"default": "Free",
			"read_only": 1,
			"insert_after": "custom_is_demo_asset",
			"in_standard_filter": 1,
			"depends_on": "eval:doc.custom_is_demo_asset",
		},
		{
			"dt": "Asset",
			"fieldname": "custom_dam_customer",
			"fieldtype": "Link",
			"label": "Current Demo Customer",
			"options": "Customer",
			"read_only": 1,
			"insert_after": "custom_dam_status",
			"depends_on": "eval:doc.custom_is_demo_asset",
		},
		{
			"dt": "Asset",
			"fieldname": "custom_serial_no",
			"fieldtype": "Data",
			"label": "Serial No",
			"insert_after": "custom_dam_customer",
		},
		{
			"dt": "Asset",
			"fieldname": "custom_part_no",
			"fieldtype": "Data",
			"label": "Part No",
			"insert_after": "custom_serial_no",
		},
		{
			"dt": "Asset",
			"fieldname": "custom_dam_country",
			"fieldtype": "Link",
			"label": "Country",
			"options": "Country",
			"insert_after": "custom_owned_by",
		},
		{
			"dt": "Asset",
			"fieldname": "custom_dam_notes",
			"fieldtype": "Small Text",
			"label": "Notes",
			"insert_after": "custom_dam_country",
		},
	]

	for f in fields:
		fieldname = f["fieldname"]
		dt = f["dt"]
		cf_name = f"{dt}-{fieldname}"
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field(dt, f)
		else:
			# Patch properties that may have changed after initial creation
			update_vals = {}
			if f.get("allow_on_submit"):
				update_vals["allow_on_submit"] = f["allow_on_submit"]
			# Ensure fieldtype and options stay in sync (e.g. Select → Link)
			if f.get("fieldtype"):
				update_vals["fieldtype"] = f["fieldtype"]
			if "options" in f:
				update_vals["options"] = f["options"]
			if update_vals:
				frappe.db.set_value("Custom Field", cf_name, update_vals)


def _create_so_end_user_project_fields():
	"""#0611 (Orders.Mea): End User and Project Name from the Quotation on
	the Sales Order, under the customer name. Same fieldnames as on the
	Quotation so the Quotation -> Sales Order mapper copies them;
	sales_order.carry_forward_quotation_fields fills any it missed."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	create_custom_field("Sales Order", {
		"fieldname": "custom_end_user", "label": "End User", "fieldtype": "Data",
		"insert_after": "customer_name", "allow_on_submit": 1,
	})
	create_custom_field("Sales Order", {
		"fieldname": "project_name", "label": "Project Name", "fieldtype": "Data",
		"insert_after": "custom_end_user", "allow_on_submit": 1,
	})


def _create_po_stock_availability_field():
	"""#0600 (Orders.Mea): Stock Availability panel on the Purchase Order,
	above the Items table — same panel as on the Quotation. An HTML field
	holds no data; purchase_order.js fills it when a line is picked."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	create_custom_field("Purchase Order", {
		"fieldname": "custom_item_info_html",
		"fieldtype": "HTML",
		"label": "Stock Availability",
		"insert_after": "items_section",
	})


def _create_so_po_special_price_fields():
	"""Surface Quotation Item's Special Price / Special Price Note on the
	connected Sales Order and Purchase Order item grids.

	Orders.Mea (Avientek Electronics Trading LLC) — client request 2026-08-17:
	these two columns, already on Quotation Item, need to be visible on SO/PO
	so buyers can see what special price was quoted without opening the
	Quotation. Read-only here — the Quotation stays the source of truth.
	Values are populated by avientek.events.sales_order.carry_forward_quotation_fields
	(Quotation -> SO) and avientek.events.purchase_order.sync_special_price_from_sales_order
	/ update_eta (SO -> PO, only for PO rows linked via sales_order_item).
	"""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	fields = []
	for dt in ("Sales Order Item", "Purchase Order Item"):
		fields += [
			{
				"dt": dt,
				"fieldname": "custom_special_price",
				"fieldtype": "Currency",
				"label": "Special Price",
				"options": "currency",
				"insert_after": "rate",
				"read_only": 1,
				"in_list_view": 1,
			},
			{
				"dt": dt,
				"fieldname": "custom_special_price_note",
				"fieldtype": "Data",
				"label": "Special Price Note",
				"insert_after": "custom_special_price",
				"read_only": 1,
				"in_list_view": 1,
			},
			# Rahul 2026-10-13: Quotation Item's Shipping per Unit, carried
			# by the same hooks as Special Price (PO value converted into the
			# PO's currency). Not in the grid by default — the PO/SO grids
			# are already at Frappe's column limit; add it via grid settings.
			{
				"dt": dt,
				"fieldname": "custom_shipping_per_unit",
				"fieldtype": "Currency",
				"label": "Shipping per Unit",
				"options": "currency",
				"insert_after": "custom_special_price_note",
				"read_only": 1,
				"in_list_view": 0,
			},
		]

	for f in fields:
		cf_name = f"{f['dt']}-{f['fieldname']}"
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field(f["dt"], f)
		else:
			frappe.db.set_value("Custom Field", cf_name, {
				"fieldtype": f["fieldtype"],
				"read_only": f["read_only"],
				"in_list_view": f["in_list_view"],
			})


def _create_margin_markup_carry_fields():
	"""Surface Quotation Item's Margin Value / Margin % / Markup Value / Markup %
	on Sales Order, Delivery Note and Sales Invoice item grids (#0520 / TSK-00681,
	Orders.Mea — extended to DN 2026-09-11).

	Read-only mirror columns so these figures flow through to SO/DN/SI reports
	without opening the Quotation. Source = Quotation Item custom_margin_value /
	custom_margin_ / custom_markup_value / custom_markup_. Values propagate
	Quotation -> SO -> DN/SI via ERPNext's same-fieldname get_mapped_doc copy,
	plus the belt-and-braces backfill in
	avientek.events.sales_order.carry_forward_quotation_fields (Quotation -> SO).
	Idempotent.
	"""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	specs = [
		("custom_margin_value", "Currency", "Margin Value", "currency", "amount"),
		("custom_margin_", "Percent", "Margin (%)", None, "custom_margin_value"),
		("custom_markup_value", "Currency", "Markup Value", "currency", "custom_margin_"),
		("custom_markup_", "Percent", "Markup (%)", None, "custom_markup_value"),
	]
	fields = []
	for dt in ("Sales Order Item", "Delivery Note Item", "Sales Invoice Item"):
		for fieldname, fieldtype, label, options, insert_after in specs:
			f = {
				"dt": dt, "fieldname": fieldname, "fieldtype": fieldtype,
				"label": label, "insert_after": insert_after, "read_only": 1,
				"in_list_view": 0,
			}
			if options:
				f["options"] = options
			fields.append(f)

	for f in fields:
		cf_name = f"{f['dt']}-{f['fieldname']}"
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field(f["dt"], f)
		else:
			upd = {"fieldtype": f["fieldtype"], "label": f["label"], "read_only": 1}
			if f.get("options"):
				upd["options"] = f["options"]
			frappe.db.set_value("Custom Field", cf_name, upd)


# The four carry columns, in the order they appear on Quotation Item.
_MARGIN_MARKUP_COLS = ("custom_margin_value", "custom_margin_", "custom_markup_value", "custom_markup_")


def _backfill_margin_markup_carry_fields():
	"""One-off backfill of the margin/markup mirror columns on existing
	SO / DN / SI items, following the source chain:

	    Quotation Item -> Sales Order Item (quotation_item)
	    Sales Order Item -> Delivery Note Item (so_detail)
	    Sales Order Item -> Sales Invoice Item (so_detail)
	    Delivery Note Item -> Sales Invoice Item (dn_detail)   [SIs made from a DN
	                                                             with no SO link]

	Set-based UPDATE ... JOIN; does NOT touch `modified` or any ledger — these
	are display-only fields, so it is safe on submitted / 2025 documents.
	Idempotent (re-running just re-copies the same values). Run via the
	backfill_margin_markup_carry_fields patch, which creates the fields first.
	"""
	set_clause = lambda tgt, src: ", ".join(
		f"{tgt}.`{c}` = {src}.`{c}`" for c in _MARGIN_MARKUP_COLS
	)

	# 1) SO Item <- Quotation Item
	frappe.db.sql(f"""
		UPDATE `tabSales Order Item` soi
		JOIN `tabQuotation Item` qi ON qi.name = soi.quotation_item
		SET {set_clause('soi', 'qi')}
		WHERE IFNULL(soi.quotation_item, '') <> ''
	""")
	# 2) DN Item <- SO Item
	frappe.db.sql(f"""
		UPDATE `tabDelivery Note Item` dni
		JOIN `tabSales Order Item` soi ON soi.name = dni.so_detail
		SET {set_clause('dni', 'soi')}
		WHERE IFNULL(dni.so_detail, '') <> ''
	""")
	# 3) SI Item <- SO Item
	frappe.db.sql(f"""
		UPDATE `tabSales Invoice Item` sii
		JOIN `tabSales Order Item` soi ON soi.name = sii.so_detail
		SET {set_clause('sii', 'soi')}
		WHERE IFNULL(sii.so_detail, '') <> ''
	""")
	# 4) SI Item <- DN Item (only rows without an SO link)
	frappe.db.sql(f"""
		UPDATE `tabSales Invoice Item` sii
		JOIN `tabDelivery Note Item` dni ON dni.name = sii.dn_detail
		SET {set_clause('sii', 'dni')}
		WHERE IFNULL(sii.so_detail, '') = '' AND IFNULL(sii.dn_detail, '') <> ''
	""")
	frappe.db.commit()
	print("[patch] backfilled margin/markup carry fields on SO/DN/SI items")


def _fix_quotation_item_calc_layout():
	"""Ensure correct field ordering for Quotation Item expanded form.

	Runs after fixture sync so idx values aren't overwritten.
	Fixes:
	  - Pre-calc section (Standard Price, Special Price, Shipping Mode)
	  - 4-column calculation section with correct idx ordering
	  - Hides legacy fields and stale column breaks
	"""
	dt = "Quotation Item"

	# ── Create missing column breaks if needed ──
	for cb in [
		{"fieldname": "custom_column_break_calc_3", "insert_after": "custom_transport_value"},
	]:
		if not frappe.db.exists("Custom Field", {"dt": dt, "fieldname": cb["fieldname"]}):
			doc = frappe.new_doc("Custom Field")
			doc.dt = dt
			doc.fieldname = cb["fieldname"]
			doc.fieldtype = "Column Break"
			doc.insert_after = cb["insert_after"]
			doc.hidden = 0
			doc.insert()

	# ── Hide legacy fields and stale column breaks ──
	legacy = [
		"levee_per", "levee", "total_levee", "base_levee",
		"processing_charges_per", "processing_charges",
		"total_processing_charges", "base_processing_charges",
		"std_margin_per", "std_margin", "total_std_margin", "base_std_margin",
		"total_shipping", "total_reward", "base_shipping", "base_reward",
		"column_break_37", "column_break_38", "column_break_44",
	]
	for fn in legacy:
		cf = frappe.db.get_value("Custom Field", {"dt": dt, "fieldname": fn}, "name")
		if cf:
			frappe.db.set_value("Custom Field", cf, "hidden", 1)

	# ── Full field chain: pre-calc section + 4-column calc section ──
	#
	# IMPORTANT: Standard Quotation Item fields have section/column breaks
	# at idx 35, 41, 51, 53, 55, 58, 60, 65, 68, 70, 73, 75.
	# If our custom fields use idx values in that range, standard breaks
	# interleave and create extra columns/sections in the layout.
	# Solution: start ALL custom fields at idx 100+, safely after all
	# standard fields (which end at idx ~75).
	#
	chain = [
		# Pre-calc section (Standard Price, Special Price, etc.)
		("custom_section_break_dkbzh", "usd_price_list_rate_with_margin"),
		("custom_standard_price_", "custom_section_break_dkbzh"),
		("custom_special_price", "custom_standard_price_"),
		("custom_special_price_note", "custom_special_price"),
		("custom_shipping_mode", "custom_special_price_note"),
		# Calc section: Col 1 — percentages
		("section_break_26", "custom_shipping_mode"),
		("shipping_per", "section_break_26"),
		("reward_per", "shipping_per"),
		("custom_finance_", "reward_per"),
		("custom_transport_", "custom_finance_"),
		# Calc section: Col 2 — values
		("shipping", "custom_transport_"),
		("reward", "shipping"),
		("custom_finance_value", "reward"),
		("custom_transport_value", "custom_finance_value"),
		# Calc section: Col 3 — calculation percentages
		("custom_column_break_calc_3", "custom_transport_value"),
		("custom_incentive_", "custom_column_break_calc_3"),
		("custom_customs_", "custom_incentive_"),
		("custom_markup_", "custom_customs_"),
		("custom_margin_", "custom_markup_"),
		("custom_special_rate", "custom_margin_"),
		("custom_discount_amount_value", "custom_special_rate"),
		("custom_discount_amount_qty", "custom_discount_amount_value"),
		# Calc section: Col 4 — calculation values
		("custom_incentive_value", "custom_discount_amount_qty"),
		("custom_customs_value", "custom_incentive_value"),
		("custom_markup_value", "custom_customs_value"),
		("custom_margin_value", "custom_markup_value"),
		("custom_selling_price", "custom_margin_value"),
		("custom_total_", "custom_selling_price"),
		("custom_cogs", "custom_total_"),
		("custom_addl_discount_amount", "custom_cogs"),
	]

	# Start at idx 100 — safely after ALL standard Quotation Item fields
	# (standard fields end at idx ~75)
	start_idx = 100

	for i, (fieldname, after) in enumerate(chain):
		cf = frappe.db.get_value("Custom Field", {"dt": dt, "fieldname": fieldname}, "name")
		if cf:
			frappe.db.set_value("Custom Field", cf, {"idx": start_idx + i, "insert_after": after})

	# Also move hidden legacy fields to idx 200+ so they don't interfere
	legacy_start = 200
	legacy_fields = frappe.db.get_all(
		"Custom Field",
		filters={"dt": dt, "hidden": 1, "fieldname": ["not in", [
			"usd_price_list_rate_with_margin", "tax_rate", "tax_amount", "total_amount",
		]]},
		fields=["name", "fieldname"],
		order_by="idx",
	)
	for j, lf in enumerate(legacy_fields):
		frappe.db.set_value("Custom Field", lf["name"], "idx", legacy_start + j)

	frappe.db.commit()


def _fix_global_field_settings():
	"""Fix field settings that must persist across all servers.

	Runs on every migrate to ensure these settings are always correct,
	regardless of DB state or which server is being migrated.
	"""
	# 1. Hide fields on Quotation / Quotation Item
	hide_fields = [
		("Quotation", "is_reverse_charge"),
		("Quotation Item", "discount_and_margin"),
	]
	for dt, fn in hide_fields:
		has_field = (
			frappe.db.exists("Custom Field", {"dt": dt, "fieldname": fn})
			or frappe.get_meta(dt).has_field(fn)
		)
		if has_field and not frappe.db.exists("Property Setter", {
			"doc_type": dt, "field_name": fn, "property": "hidden"
		}):
			make_property_setter(dt, fn, "hidden", "1", "Check")

	# 2. Make custom_quote_type optional on Sales Invoice and Sales Order
	for dt in ["Sales Invoice", "Sales Order"]:
		cf = frappe.db.exists("Custom Field", f"{dt}-custom_quote_type")
		if cf:
			frappe.db.set_value("Custom Field", cf, "reqd", 0)

	# 3. Set ignore_user_permissions on ALL Quotation custom child tables
	# Prevents "Not permitted" errors for users with Company restrictions
	for fn in ["custom_stock", "custom_brand_summary", "custom_history",
			   "custom_quotation_brand_summary", "custom_service_items",
			   "custom_shipment_and_margin", "optional_items"]:
		cf = frappe.db.exists("Custom Field", f"Quotation-{fn}")
		if cf:
			frappe.db.set_value("Custom Field", cf, "ignore_user_permissions", 1)

	# 3b. Also set ignore_user_permissions on Company Link field INSIDE child DocTypes
	# The parent table field's ignore_user_permissions alone is not enough —
	# Frappe also checks the Link field inside the child table row
	frappe.db.sql("""
		UPDATE tabDocField SET ignore_user_permissions=1
		WHERE parent='Quotation Stock' AND fieldname='company' AND options='Company'
	""")

	# 4. Delete stale column breaks from Quotation Item (permanent cleanup)
	for fn in ["column_break_32", "column_break_38", "custom_column_break_calc_4", "custom_column_break_9d6lj"]:
		cf_name = f"Quotation Item-{fn}"
		if frappe.db.exists("Custom Field", cf_name):
			frappe.delete_doc("Custom Field", cf_name, force=True)

	frappe.db.commit()


def _enforce_custom_role_permissions():
	"""Ensure custom role permissions stay as intended after every migrate.

	Reads the baseline from `avientek/data/role_perm_baseline.json` instead
	of using a hardcoded dict, so client-edited values that need to be
	preserved can flow into the repo via `tools/sync_fixtures.py` and
	become the new baseline on the next deploy. Avoids the trap where
	migrate silently reverts client UI changes (Sridhar 2026-05-04).

	For each row in the baseline:
	  - cleans up duplicate Custom DocPerm rows (legacy bug, keep oldest)
	  - sets every perm flag listed under `perms` on the kept row
	  - if no row exists and `create_if_missing` is true, inserts one
	  - if no row exists and `create_if_missing` is false, skips silently
	    (used for built-in roles whose row only exists on production)
	"""
	baseline = _load_role_perm_baseline()
	if not baseline:
		return
	for row in baseline.get("rows", []):
		dt = row.get("parent")
		role = row.get("role")
		permlevel = row.get("permlevel", 0)
		perms = row.get("perms") or {}
		create_if_missing = bool(row.get("create_if_missing"))
		if not (dt and role and perms):
			continue
		all_rows = frappe.db.get_all(
			"Custom DocPerm",
			filters={"parent": dt, "role": role, "permlevel": permlevel},
			pluck="name",
			order_by="creation",
		)
		if all_rows:
			keep = all_rows[0]
			for dup in all_rows[1:]:
				frappe.db.sql("DELETE FROM `tabCustom DocPerm` WHERE name=%s", dup)
			frappe.db.set_value("Custom DocPerm", keep, perms)
		elif create_if_missing:
			doc = frappe.new_doc("Custom DocPerm")
			doc.parent = dt
			doc.role = role
			doc.permlevel = permlevel
			doc.update(perms)
			doc.insert(ignore_permissions=True)
	frappe.db.commit()


def _enforce_export_permissions():
	"""Deprecated — kept as a stub so any external caller doesn't break.
	Logic merged into `_enforce_custom_role_permissions` which now reads
	all role baselines from `data/role_perm_baseline.json`."""
	return


def _load_role_perm_baseline():
	"""Load `avientek/data/role_perm_baseline.json`. Returns dict or None
	if the file is missing/unreadable — in which case migrate skips role
	enforcement rather than failing (intentional: lets us land the JSON
	migration in a safe order)."""
	import json as _json
	import os as _os
	try:
		path = _os.path.join(
			frappe.get_app_path("avientek"), "data", "role_perm_baseline.json"
		)
		if not _os.path.isfile(path):
			return None
		with open(path) as fh:
			return _json.load(fh)
	except Exception:
		frappe.log_error(
			title="role_perm_baseline.json load failed",
			message=frappe.get_traceback(),
		)
		return None


def _deactivate_old_quotation_workflows():
	"""Deactivate old Quotation workflows when Quotation Final exists."""
	if not frappe.db.exists("Workflow", "Quotation Final"):
		return
	old_workflows = ["Quotation Margin Approval", "Quotation DocFlow", "Quotation"]
	for wf_name in old_workflows:
		if frappe.db.exists("Workflow", wf_name):
			wf = frappe.get_doc("Workflow", wf_name)
			if wf.is_active:
				wf.is_active = 0
				wf.save(ignore_permissions=True)
				frappe.logger().info(f"Deactivated old workflow: {wf_name}")


@frappe.whitelist()
def retry_failed_repost_item_valuation(company=None):
	"""Retry all failed Repost Item Valuation entries for a company.
	Sets status back to Queued so the scheduler picks them up."""
	if frappe.session.user != "Administrator":
		frappe.throw(_("Only Administrator can retry repost entries."))

	filters = {"status": "Failed", "docstatus": 1}
	if company:
		filters["company"] = company

	failed = frappe.get_all(
		"Repost Item Valuation",
		filters=filters,
		fields=["name"],
		pluck="name",
	)

	if not failed:
		return {"message": "No failed entries found", "count": 0}

	for name in failed:
		frappe.db.set_value(
			"Repost Item Valuation", name, "status", "Queued",
			update_modified=False,
		)

	frappe.db.commit()
	return {"message": f"Queued {len(failed)} entries for retry", "count": len(failed)}


# ══════════════════════════════════════════════════════════════════════
# Client meeting 2026-09-08 (Rahul) — Lead: one Lead Type, no Show field
# ══════════════════════════════════════════════════════════════════════

# The four values that replace BOTH the custom Party Type and the standard
# ERPNext Lead Type list. Leading "" keeps the field optional.
_LEAD_TYPE_OPTIONS = "\n".join(["", "Partner", "End User", "Consultant", "Contractor"])

# How the OLD standard Lead Type values map onto the new list when there is no
# Party Type to fall back on. "Client" is the generic one; the other two carry
# information the merge must not throw away.
_OLD_LEAD_TYPE_MAP = {
	"Channel Partner": "Partner",
	"Consultant": "Consultant",
	"Client": "End User",
}


def _merged_lead_type(party_type, old_type):
	"""Collapse (Party Type, old Lead Type) into ONE new Lead Type value.

	Party Type is the primary axis — it is the field the sales team actually
	maintained (304 of 311 leads carried one on the 2026-09-08 prod snapshot,
	against a standard Lead Type that was blank on 222 of them).

	The single exception is "Consultant": it exists ONLY on the old Lead Type,
	it is a target option in its own right, and flattening it into Partner
	would destroy the distinction Rahul asked us to keep. "Channel Partner"
	needs no exception — it maps to Partner, which is what Party Type says too.
	"""
	party_type = (party_type or "").strip()
	old_type = (old_type or "").strip()

	if old_type == "Consultant":
		return "Consultant"
	if party_type in ("Partner", "End User"):
		return party_type
	return _OLD_LEAD_TYPE_MAP.get(old_type, "")


def _lead_type_consolidation():
	"""Rahul 2026-09-08 — Lead cleanup:

	  * Party Type (custom_party_type) and the standard Lead Type (`type`)
	    become ONE field: the standard `type`, carrying the client's option
	    list (Partner / End User / Consultant / Contractor) and sitting where
	    Party Type used to sit.
	  * `custom_show` — an unused Data field labelled "Show" — is deleted
	    permanently, column included.

	Idempotent. The data merge is gated on custom_party_type still existing, so
	a rerun after the field is gone is a no-op rather than a re-merge.
	"""
	# ── 1. The client's option list on the standard field ──
	make_property_setter("Lead", "type", "options", _LEAD_TYPE_OPTIONS, "Text")
	make_property_setter("Lead", "type", "label", "Lead Type", "Data")

	# ── 2. Merge the two fields' data, once ──
	if frappe.db.exists("Custom Field", "Lead-custom_party_type"):
		_merge_lead_party_type_into_type()
		frappe.delete_doc("Custom Field", "Lead-custom_party_type",
		                  ignore_permissions=True, force=True)
		# NOTE: the tabLead.custom_party_type COLUMN is deliberately left in
		# place. It is the only remaining copy of the pre-merge values besides
		# the JSON snapshot written above, and the field is already invisible
		# once the Custom Field is gone. Reclaim it with `bench --site <site>
		# trim-tables --doctype Lead` once Rahul has signed off on the merge.

	# ── 3. Delete the unused "Show" field, permanently ──
	_drop_unused_lead_show_field()

	# ── 4. Put Lead Type where Party Type used to sit ──
	_move_lead_type_field()

	frappe.clear_cache(doctype="Lead")


def _merge_lead_party_type_into_type():
	"""Write the merged value into `type` for every Lead, after snapshotting the
	originals to a JSON file so the merge can be audited or undone."""
	import json
	import os

	rows = frappe.db.sql(
		"""SELECT name, IFNULL(custom_party_type, '') AS party_type,
		          IFNULL(type, '') AS old_type
		   FROM `tabLead`""",
		as_dict=True,
	)
	if not rows:
		return

	changes = []
	for r in rows:
		new_type = _merged_lead_type(r.party_type, r.old_type)
		if new_type != r.old_type:
			frappe.db.set_value("Lead", r.name, "type", new_type,
			                    update_modified=False)
		changes.append({
			"lead": r.name,
			"party_type": r.party_type,
			"old_lead_type": r.old_type,
			"new_lead_type": new_type,
			# Flagged for review: the two fields disagreed, so the merge rule
			# actually had to choose between them.
			"conflicted": bool(
				r.party_type and r.old_type
				and _OLD_LEAD_TYPE_MAP.get(r.old_type) != r.party_type
			),
		})

	# Snapshot: every lead's before/after, so this is reversible.
	path = frappe.get_site_path("private", "files")
	os.makedirs(path, exist_ok=True)
	snapshot = os.path.join(path, "lead_type_merge_2026_09_08.json")
	with open(snapshot, "w", encoding="utf-8") as fh:
		json.dump(changes, fh, indent=1)

	conflicts = sum(1 for c in changes if c["conflicted"])
	moved = sum(1 for c in changes if c["new_lead_type"] != c["old_lead_type"])
	print(f"[after_migrate] Lead Type merge: {len(changes)} lead(s), "
	      f"{moved} value(s) rewritten, {conflicts} where Party Type and the "
	      f"old Lead Type disagreed")
	print(f"[after_migrate] pre-merge snapshot written to {snapshot}")


def _drop_unused_lead_show_field():
	"""Delete Lead.custom_show — an unused Data field labelled "Show" — and drop
	its column. Guarded: if ANY lead has a value in it the column is kept and a
	warning is logged, because dropping a column cannot be undone."""
	filled = 0
	if frappe.db.has_column("Lead", "custom_show"):
		filled = frappe.db.sql(
			"""SELECT COUNT(*) FROM `tabLead`
			   WHERE IFNULL(TRIM(custom_show), '') != ''"""
		)[0][0]

	if frappe.db.exists("Custom Field", "Lead-custom_show"):
		frappe.delete_doc("Custom Field", "Lead-custom_show",
		                  ignore_permissions=True, force=True)

	if not frappe.db.has_column("Lead", "custom_show"):
		return

	if filled:
		# Never destroy data on the strength of a stale assumption — the local
		# check said 0/311, but prod is a different database.
		frappe.log_error(
			title="Lead custom_show not dropped — column has data",
			message=(f"{filled} Lead row(s) have a non-empty custom_show. The "
			         "Custom Field was removed but the column was KEPT. Review "
			         "the data, then drop it manually."),
		)
		print(f"[after_migrate] WARNING: Lead.custom_show has {filled} non-empty "
		      f"row(s) — column KEPT, see Error Log")
		return

	frappe.db.sql_ddl("ALTER TABLE `tabLead` DROP COLUMN `custom_show`")
	print("[after_migrate] dropped empty column tabLead.custom_show")


def _move_lead_type_field():
	"""Move the standard `type` field to where custom_party_type used to sit
	(right after `previous_year`).

	Same mechanic as _move_project_company_to_top: a standard field is only
	reordered through a DocType `field_order` Property Setter. Lead ALREADY has
	one (written by Customize Form), so the order is edited IN PLACE — rebuilt
	from the current meta, which already reflects that stored order — rather
	than regenerated from the raw DocType, which would silently discard
	whatever else Customize Form put there.
	"""
	import json

	frappe.clear_cache(doctype="Lead")
	meta = frappe.get_meta("Lead")
	order = [df.fieldname for df in meta.fields]

	anchor = "previous_year"
	if "type" not in order or anchor not in order:
		return

	order.remove("type")
	order.insert(order.index(anchor) + 1, "type")

	frappe.make_property_setter(
		{
			"doctype": "Lead",
			"doctype_or_field": "DocType",
			"property": "field_order",
			"value": json.dumps(order),
		},
		is_system_generated=False,
	)
	frappe.clear_cache(doctype="Lead")


# ══════════════════════════════════════════════════════════════════════
# Client meeting 2026-09-08 (Rahul) — Contact CRM tracking fields
# ══════════════════════════════════════════════════════════════════════

# Our own fields, in the order they must appear. Kept as a tuple so the anchor
# lookup below can skip them and stay idempotent across reruns.
_CONTACT_TRACKING_FIELDS = ("custom_date", "custom_created_by", "custom_sales_person")


def _contact_anchor_above_status():
	"""The field our block must be inserted AFTER so that it lands directly
	above the standard `status` field (Sridhar 2026-09-09).

	Resolved from the live meta instead of hardcoded: the Contact layout is a
	standard Frappe doctype and the field sitting before `status` differs
	between versions. Our own fields are skipped, so a SECOND run resolves the
	same anchor as the first rather than walking the block one slot further
	down each time. Returns None when there is no `status` field at all.
	"""
	frappe.clear_cache(doctype="Contact")
	order = [df.fieldname for df in frappe.get_meta("Contact").fields]
	if "status" not in order:
		return None
	i = order.index("status") - 1
	while i >= 0 and order[i] in _CONTACT_TRACKING_FIELDS:
		i -= 1
	return order[i] if i >= 0 else None


def _create_contact_crm_fields():
	"""Rahul 2026-09-08 — Contact CRM tracking fields.

	The contact-details sections on Lead and Customer are being hidden so that
	all contact entry funnels into the Contact CRM; that only works if Contact
	itself records who entered a contact and when.

	  * Date         — defaults to today, EDITABLE. Sridhar 2026-09-08: it
					   stays editable for now, and may become read-only later.
	  * Created By   — READ-ONLY, stamped on insert by
					   avientek.events.contact.set_created_by. A Data field
					   rather than Link → User; see the note on the field.
	  * Sales Person — Link → Sales Person, keyed in by hand.

	All three sit together directly above the standard `status` field.
	Idempotent.
	"""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	anchor = _contact_anchor_above_status()
	if not anchor:
		# No `status` field on this site's Contact — create the fields anyway
		# (they are wanted regardless of where they land) and say so, rather
		# than silently skipping the whole step.
		order = [df.fieldname for df in frappe.get_meta("Contact").fields]
		anchor = order[-1] if order else None
		print("[after_migrate] WARNING: Contact has no `status` field — "
			  "tracking fields appended at the end instead of above it")

	fields = [
		{"fieldname": "custom_date", "fieldtype": "Date", "label": "Date",
		 "default": "Today", "insert_after": anchor,
		 "description": "Defaults to today. Change it if the contact was made on another date."},
		# Data, NOT Link -> User, on purpose (Sridhar 2026-09-09). Contact has
		# a hidden `full_name` field, and Frappe's User link formatter reads
		# `doc.full_name` off the CONTAINING document:
		#     link_formatters["User"] = (value, doc, docfield) =>
		#         doc.full_name || doc[`${docfield.fieldname}_full_name`] || value
		# so on a Contact every Link -> User renders the CONTACT's name instead
		# of the user id — the standard "User Id" field has the same problem.
		# A plain Data field shows the id that is actually stored. We lose
		# click-through to the User record, which an audit stamp does not need.
		{"fieldname": "custom_created_by", "fieldtype": "Data",
		 "label": "Created By", "options": "", "read_only": 1,
		 "insert_after": "custom_date",
		 "description": "The user who created this contact. Set automatically."},
		{"fieldname": "custom_sales_person", "fieldtype": "Link",
		 "label": "Sales Person", "options": "Sales Person",
		 "insert_after": "custom_created_by", "ignore_user_permissions": 1},
	]

	for f in fields:
		cf_name = "Contact-" + f["fieldname"]
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field("Contact", f)
		else:
			upd = {k: f[k] for k in
				   ("fieldtype", "label", "options", "insert_after", "read_only",
					"ignore_user_permissions", "default", "description")
				   if k in f}
			if upd:
				frappe.db.set_value("Custom Field", cf_name, upd)

	frappe.clear_cache(doctype="Contact")
	_reorder_contact_fields_if_pinned()


def _reorder_contact_fields_if_pinned():
	"""Honour an existing DocType `field_order` Property Setter on Contact.

	If Customize Form has ever been used on Contact, such a Property Setter
	exists and PINS every field's slot — Meta.sort_fields then honours it over
	a custom field's own insert_after, so the three fields would appear
	wherever the stored order puts them (this is exactly how Budget Value
	stayed stranded in column 2 on Project — see _move_project_company_to_top).
	So when one exists, edit it in place to move the block above `status`.

	When there is NO such Property Setter we deliberately do not create one:
	insert_after already produces the right order, and freezing today's layout
	would fight every future ERPNext upgrade of the standard Contact form.
	"""
	import json

	ps_name = frappe.db.get_value(
		"Property Setter",
		{"doc_type": "Contact", "property": "field_order",
		 "doctype_or_field": "DocType"},
		"name",
	)
	if not ps_name:
		return

	frappe.clear_cache(doctype="Contact")
	order = [df.fieldname for df in frappe.get_meta("Contact").fields]
	if "status" not in order:
		return

	block = [f for f in _CONTACT_TRACKING_FIELDS if f in order]
	for f in block:
		order.remove(f)
	at = order.index("status")
	order[at:at] = block

	frappe.db.set_value("Property Setter", ps_name, "value", json.dumps(order))
	frappe.clear_cache(doctype="Contact")
	print("[after_migrate] Contact field_order updated: tracking fields "
	      "moved above `status`")


# ══════════════════════════════════════════════════════════════════════
# Contacts on the Project, Customer-style — Sridhar 2026-09-11
# ══════════════════════════════════════════════════════════════════════

# Superseded layouts, deleted on migrate:
#   * 2026-09-10 — one Contact link + Email/Mobile/Designation written back
#     to the Contact;
#   * 2026-09-11 (first cut) — the contact list in its own "Contacts" section
#     (custom_contacts_sb) under Project Details.
_OLD_PROJECT_CONTACT_FIELDS = (
	"custom_contact_sb", "custom_contact", "custom_contact_email",
	"custom_contact_cb", "custom_contact_mobile", "custom_contact_designation",
	"custom_contacts_sb",
)


def _create_project_edit_lock_fields():
	"""Rahul 2026-10-13 (point 13): hidden state for the Project edit lock —
	who asked to edit a locked project and why, and whose one-save approval
	is open until when. Written only by avientek.events.project
	(request / allow / decline), never from the form. Idempotent."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	common = {"hidden": 1, "read_only": 1, "no_copy": 1, "print_hide": 1,
	          "report_hide": 1}
	fields = [
		{"fieldname": "custom_edit_requested_by", "fieldtype": "Link",
		 "label": "Edit Requested By", "options": "User",
		 "ignore_user_permissions": 1, "insert_after": "custom_focused_brands"},
		{"fieldname": "custom_edit_request_reason", "fieldtype": "Small Text",
		 "label": "Edit Request Reason", "insert_after": "custom_edit_requested_by"},
		{"fieldname": "custom_edit_unlocked_for", "fieldtype": "Link",
		 "label": "Edit Allowed For", "options": "User",
		 "ignore_user_permissions": 1, "insert_after": "custom_edit_request_reason"},
		{"fieldname": "custom_edit_unlocked_until", "fieldtype": "Datetime",
		 "label": "Edit Allowed Until", "insert_after": "custom_edit_unlocked_for"},
	]
	for f in fields:
		f.update(common)
		cf_name = "Project-" + f["fieldname"]
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field("Project", f)
		else:
			frappe.db.set_value("Custom Field", cf_name,
			                    {k: v for k, v in f.items() if k != "fieldname"})
	frappe.clear_cache(doctype="Project")


def _create_project_contact_fields():
	"""Contacts on Project that work like Customer's: every linked Contact
	listed with an Edit link, plus a "New Contact" button that opens a Contact
	already linked back to this project.

	Sits in the standard Customer Details section, directly under the Customer
	field (Sridhar 2026-09-11, after testing).

	The HTML field MUST be named exactly `contact_html`: Frappe's
	render_address_and_contact draws into that fieldname, and the Contact
	form's Link Document Type picker only lists doctypes that have it. Frappe
	keeps a fieldname given explicitly, so no `custom_` prefix is added.
	Hidden on an unsaved project, like Customer — a contact can only link to a
	project that exists. The contacts are loaded by
	avientek.events.project.load_contacts.

	Runs BEFORE create_project_enhancement_fields in after_migrate: that step
	rebuilds the Project `field_order` Property Setter, which pins every
	field's slot. Creating or moving this field after the rebuild would leave
	it in its old slot until the following migrate. Idempotent."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	for fn in _OLD_PROJECT_CONTACT_FIELDS:
		if frappe.db.exists("Custom Field", "Project-" + fn):
			frappe.delete_doc("Custom Field", "Project-" + fn,
			                  ignore_permissions=True, force=True)

	fields = [
		{"fieldname": "contact_html", "fieldtype": "HTML",
		 "label": "Contact HTML", "read_only": 1,
		 "insert_after": "customer",
		 "depends_on": "eval:!doc.__islocal"},
	]

	for f in fields:
		cf_name = "Project-" + f["fieldname"]
		if not frappe.db.exists("Custom Field", cf_name):
			create_custom_field("Project", f)
		else:
			upd = {k: f[k] for k in
			       ("fieldtype", "label", "insert_after", "read_only", "depends_on")
			       if k in f}
			frappe.db.set_value("Custom Field", cf_name, upd)

	frappe.clear_cache(doctype="Project")
