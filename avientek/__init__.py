
__version__ = '0.0.11'


def _apply_patches():
	"""Apply monkey-patches at app load time."""
	try:
		from avientek.api.quotation_access import patch_shared_document_filter
		patch_shared_document_filter()
	except Exception:
		pass

	try:
		_patch_has_user_permission()
	except Exception:
		pass


def _patch_has_user_permission():
	"""Monkey-patch frappe.permissions.has_user_permission to skip child-row
	checks for our restricted doctypes.

	Frappe's has_user_permission iterates ALL child rows and checks each
	link field (Brand, Item Group) against User Permissions. This blocks
	documents with mixed brands/item groups even when our
	permission_query_conditions + has_permission hook already approved them.

	This patch: when the parent doctype is in our restricted set and has
	at least one matching child item (verified via SQL), skip the
	child-row User Permission check entirely.
	"""
	import frappe.permissions as perms

	_original_has_user_permission = perms.has_user_permission

	def patched_has_user_permission(doc, user=None, debug=False, ptype=None):
		import frappe
		from avientek.api.quotation_access import (
			BRAND_DOCTYPES, ITEM_GROUP_DOCTYPES,
			_get_user_brands, _get_user_item_groups,
		)

		if not user:
			user = frappe.session.user

		if user == "Administrator":
			return _original_has_user_permission(doc, user, debug=debug, ptype=ptype)

		doctype = doc.get("doctype") if hasattr(doc, "get") else getattr(doc, "doctype", None)
		docname = doc.get("name") if hasattr(doc, "get") else getattr(doc, "name", None)

		# Only patch for our restricted child-item doctypes
		child_dt = None
		if doctype:
			child_dt = BRAND_DOCTYPES.get(doctype) or ITEM_GROUP_DOCTYPES.get(doctype)

		if not child_dt or not docname:
			return _original_has_user_permission(doc, user, debug=debug, ptype=ptype)

		brand_perms = _get_user_brands(user)
		ig_perms = _get_user_item_groups(user)

		if not brand_perms and not ig_perms:
			return _original_has_user_permission(doc, user, debug=debug, ptype=ptype)

		# Check if document has at least one matching child item via SQL
		# (avoids loading child items which triggers the very check we're patching)
		has_match = False
		items = frappe.db.sql(
			"SELECT brand, item_group FROM `tab{dt}` WHERE parent = %s".format(dt=child_dt),
			docname, as_dict=True,
		)
		for item in items:
			ib = item.get("brand") or ""
			ig = item.get("item_group") or ""
			brand_ok = not brand_perms or not ib or ib in brand_perms
			ig_ok = not ig_perms or not ig or ig in ig_perms
			if brand_ok and ig_ok:
				has_match = True
				break

		if has_match:
			# Document has matching items — skip child-row User Permission
			# check but still check parent-level fields
			from frappe.core.doctype.user_permission.user_permission import get_user_permissions

			user_permissions = get_user_permissions(user)
			if not user_permissions:
				return True

			# Check parent-level link fields only (not children)
			meta = frappe.get_meta(doctype)
			for field in meta.get_link_fields():
				if field.ignore_user_permissions:
					continue
				if not doc.get(field.fieldname):
					continue
				if field.options not in user_permissions:
					continue
				allowed_docs = perms.get_allowed_docs_for_doctype(
					user_permissions.get(field.options, []), doctype
				)
				if allowed_docs and str(doc.get(field.fieldname)) not in allowed_docs:
					return False

			return True  # Parent checks passed, skip child checks

		return _original_has_user_permission(doc, user, debug=debug, ptype=ptype)

	perms.has_user_permission = patched_has_user_permission


def _patch_qb_get_query():
	"""Fix Frappe bug where frappe.qb.get_query() receives ignore_permissions
	kwarg which Engine.get_query() doesn't support. Strip it before passing.

	frappe.qb is a LocalProxy that's only available after frappe.init(),
	so we patch the underlying utility function instead.
	"""
	import frappe.query_builder.utils as qb_utils

	_original_get_query = qb_utils.get_query

	def _patched_get_query(*args, **kwargs):
		kwargs.pop("ignore_permissions", None)
		return _original_get_query(*args, **kwargs)

	qb_utils.get_query = _patched_get_query


def _patch_get_stock_ledgers_batches():
	"""Exclude SBB-linked SLEs from the legacy batch_no qty path.

	Sridhar 2026-05-25 (AETPL auto-FIFO failure on I030009 / BN14450):
	`get_auto_batch_nos` (the auto-FIFO entry point at DN submit) does:

	    available = get_available_batches(kwargs)        # SBB-aware (SBE.qty)
	    stock_ledgers = get_stock_ledgers_batches(kwargs)# legacy SLE.batch_no
	    update_available_batches(available, stock_ledgers, ...)
	    # for each batch already in available, batch.qty += stock_ledgers.qty
	    # — DOUBLE-COUNT when an SLE has BOTH batch_no AND a non-empty SBB.

	After the 2026-05-25 revert_multi_batch_sle_batch_no patch NULLed
	SLE.batch_no on every multi-batch SBB SLE, the legacy path under-
	counts outflows (it only sees the single-batch SLEs). The remaining
	single-batch SLE rows still have BOTH batch_no AND SBB set — so
	get_stock_ledgers_batches counts each of them once, and
	get_available_batches counts them AGAIN via SBE.qty. Result: every
	batch with single-batch SLEs that also has multi-batch outflows
	elsewhere shows phantom positive qty in the auto-picker. AETPL
	auto-FIFO on I030009 picked BN14450 (real qty 0) and submit failed.

	Fix: filter the legacy query to only consider SLEs WITHOUT an SBB
	link. Those are the pre-v15 / direct-batch-field rows that the SBB
	path cannot see. Modern v15 rows are exclusively in the SBB path.

	Idempotent — replaces the function once at app load.
	"""
	from erpnext.stock.doctype.serial_and_batch_bundle import serial_and_batch_bundle as sbb_mod

	_original = sbb_mod.get_stock_ledgers_batches

	def _patched_get_stock_ledgers_batches(kwargs):
		import frappe
		from frappe.utils import today, nowtime
		from erpnext.stock.utils import get_combine_datetime

		sle = frappe.qb.DocType("Stock Ledger Entry")
		batch = frappe.qb.DocType("Batch")
		from frappe.query_builder.functions import Sum

		query = (
			frappe.qb.from_(sle)
			.inner_join(batch)
			.on(sle.batch_no == batch.name)
			.select(
				sle.warehouse,
				sle.item_code,
				Sum(sle.actual_qty).as_("qty"),
				sle.batch_no,
				batch.expiry_date,
			)
			.where(
				(sle.is_cancelled == 0)
				& (sle.batch_no.isnotnull())
				& ((sle.serial_and_batch_bundle.isnull()) | (sle.serial_and_batch_bundle == ""))
			)
			.groupby(sle.batch_no, sle.warehouse)
		)

		for field in ["warehouse", "item_code", "batch_no"]:
			if not kwargs.get(field):
				continue
			if isinstance(kwargs.get(field), list):
				query = query.where(sle[field].isin(kwargs.get(field)))
			else:
				query = query.where(sle[field] == kwargs.get(field))

		if not kwargs.get("for_stock_levels"):
			query = query.where((batch.expiry_date >= today()) | (batch.expiry_date.isnull()))

		if kwargs.get("posting_date"):
			if kwargs.get("posting_time") is None:
				kwargs.posting_time = nowtime()

			ts_cond = sle.posting_datetime <= get_combine_datetime(
				kwargs.posting_date, kwargs.posting_time
			)
			if kwargs.get("creation"):
				ts_cond = sle.posting_datetime < get_combine_datetime(
					kwargs.posting_date, kwargs.posting_time
				)
				ts_cond |= (
					sle.posting_datetime == get_combine_datetime(
						kwargs.posting_date, kwargs.posting_time
					)
				) & (sle.creation < kwargs.creation)
			query = query.where(ts_cond)

		if kwargs.get("ignore_voucher_nos"):
			query = query.where(sle.voucher_no.notin(kwargs.get("ignore_voucher_nos")))

		if kwargs.get("based_on") == "LIFO":
			query = query.orderby(batch.creation, order=frappe.qb.desc)
		elif kwargs.get("based_on") == "Expiry":
			query = query.orderby(batch.expiry_date)
		else:
			query = query.orderby(batch.creation)

		data = query.run(as_dict=True)
		batches = {}
		for d in data:
			key = (d.batch_no, d.warehouse)
			if key not in batches:
				batches[key] = d
			else:
				batches[key].qty += d.qty
		return batches

	sbb_mod.get_stock_ledgers_batches = _patched_get_stock_ledgers_batches


def _patch_batch_wise_balance_history_legacy_query():
	"""Exclude SBB-linked SLEs from the Batch-Wise Balance History report's legacy query.

	Sridhar 2026-05-26 — the report at
	erpnext.stock.report.batch_wise_balance_history runs TWO queries and
	UNIONs the results:

	    1. get_stock_ledger_entries_for_batch_no — SUM(SLE.actual_qty)
	                                                WHERE batch_no != ""
	    2. get_stock_ledger_entries_for_batch_bundle — SUM(SBE.qty) via
	                                                   JOIN to SBB entries

	Pre-yesterday-morning, SBB-linked SLEs had batch_no = NULL (v15
	default), so the two paths were disjoint. After heal_sle_batch_no_from_sbb
	set batch_no on every SBB-linked SLE (single-batch ones got their
	correct batch; multi-batch ones got the first batch in idx order),
	the legacy query started matching single-batch SBB SLEs that are
	ALSO matched by the bundle query → every single-batch SBB
	transaction was counted TWICE in the report's running balance.

	After revert_multi_batch_sle_batch_no NULLed batch_no on multi-batch
	SBB SLEs, multi-batch lines dropped out of the legacy query but
	single-batch SBB SLEs (correctly kept by the heal) still have
	batch_no set. They remain double-counted by this report — surfaces
	as thousands of phantom negatives where the multi-batch inflow side
	can only show up via the bundle path but the single-batch outflow
	side shows up in both. BN09337 reported -89 at FZCO-7SEAS but
	Batch.batch_qty master = 0.

	Fix: legacy query additionally excludes SLEs that have a non-empty
	serial_and_batch_bundle. Modern v15 SBB-linked rows are exclusively
	in the bundle query. Pre-v15 orphan SLEs (no SBB) still flow through
	the legacy query.

	Idempotent — replaces the function once at app load.
	"""
	from erpnext.stock.report.batch_wise_balance_history import (
		batch_wise_balance_history as bwbh,
	)
	import frappe
	from frappe import _
	from frappe.utils import add_to_date, get_datetime
	from pypika import functions as fn

	def _patched_for_batch_no(filters):
		if not filters.get("from_date"):
			frappe.throw(_("'From Date' is required"))
		if not filters.get("to_date"):
			frappe.throw(_("'To Date' is required"))

		posting_datetime = get_datetime(add_to_date(filters["to_date"], days=1))
		sle = frappe.qb.DocType("Stock Ledger Entry")
		query = (
			frappe.qb.from_(sle)
			.select(
				sle.item_code,
				sle.warehouse,
				sle.batch_no,
				sle.posting_date,
				fn.Sum(sle.actual_qty).as_("actual_qty"),
				fn.Sum(sle.stock_value_difference).as_("stock_value_difference"),
			)
			.where(
				(sle.docstatus < 2)
				& (sle.is_cancelled == 0)
				& (sle.batch_no != "")
				& (sle.posting_datetime < posting_datetime)
				& ((sle.serial_and_batch_bundle.isnull()) | (sle.serial_and_batch_bundle == ""))
			)
			.groupby(sle.voucher_no, sle.batch_no, sle.item_code, sle.warehouse)
		)

		# replicate apply_warehouse_filter inline (avoids extra import cycles)
		from erpnext.stock.doctype.warehouse.warehouse import apply_warehouse_filter
		query = apply_warehouse_filter(query, sle, filters)

		if filters.get("warehouse_type") and not filters.get("warehouse"):
			warehouses = frappe.get_all(
				"Warehouse",
				filters={"warehouse_type": filters.warehouse_type, "is_group": 0},
				pluck="name",
			)
			if warehouses:
				query = query.where(sle.warehouse.isin(warehouses))

		for field in ["item_code", "batch_no", "company"]:
			if filters.get(field):
				query = query.where(sle[field] == filters.get(field))

		return query.run(as_dict=True) or []

	bwbh.get_stock_ledger_entries_for_batch_no = _patched_for_batch_no


def _patch_batch_wise_balance_history_company_guard():
	"""Let the Batch-Wise Balance History report run for ALL warehouses of a
	Company (#0526, orders.mea / TSK-2026-00692).

	The stock report execute() (erpnext.stock.report.batch_wise_balance_history)
	forces one of Item / Warehouse / Warehouse Type once the Stock Ledger
	exceeds SLE_COUNT_LIMIT, so Accounts could not pull batch ageing for every
	warehouse of a company at once: Warehouse Type only ever returns ONE type,
	and after the #0510 reclassification the sellable T1/T2/T3 warehouses are
	warehouse_type = NULL (see reclassify_freezed_warehouses). Company is itself
	a bounded, indexed filter — get_item_warehouse_batch_map already constrains
	sle.company == filters.company — so Company alone is a safe selection.

	The same fix was shipped to the avientek_reports 'Batch-Wise Free Stock
	Ageing Report'. This one covers the STANDARD report, which the customer's
	Custom Report 'Batch-Wise Ageing Report' (reference_report = Batch-Wise
	Balance History) and any other Custom Report on it actually execute.

	Implemented as a faithful copy of execute() with `company` added to the
	guard's exempt set; all heavy lifting still runs through the module helpers
	(get_columns / get_item_details / get_item_warehouse_batch_map), so it also
	inherits _patch_batch_wise_balance_history_legacy_query's SBB exclusion.

	Idempotent — replaces the function once at app load.
	"""
	from erpnext.stock.report.batch_wise_balance_history import (
		batch_wise_balance_history as bwbh,
	)
	import frappe
	from frappe import _
	from frappe.utils import cint, flt

	def _patched_execute(filters=None):
		if not filters:
			filters = {}

		sle_count = frappe.db.estimate_count("Stock Ledger Entry")

		if (
			sle_count > bwbh.SLE_COUNT_LIMIT
			# #0526: Company scopes every query below, so Company alone is a
			# bounded, valid selection — it lets Accounts run the report for
			# ALL warehouses of a company.
			and not filters.get("company")
			and not filters.get("item_code")
			and not filters.get("warehouse")
			and not filters.get("warehouse_type")
		):
			frappe.throw(
				_(
					"Please select either the Company, Item, Warehouse or Warehouse Type filter to generate the report."
				)
			)

		if filters.from_date > filters.to_date:
			frappe.throw(_("From Date must be before To Date"))

		float_precision = cint(frappe.db.get_default("float_precision")) or 3

		columns = bwbh.get_columns(filters)
		item_map = bwbh.get_item_details(filters)
		iwb_map = bwbh.get_item_warehouse_batch_map(filters, float_precision)

		data = []
		for item in sorted(iwb_map):
			if not filters.get("item") or filters.get("item") == item:
				for wh in sorted(iwb_map[item]):
					for batch in sorted(iwb_map[item][wh]):
						qty_dict = iwb_map[item][wh][batch]
						if qty_dict.opening_qty or qty_dict.in_qty or qty_dict.out_qty or qty_dict.bal_qty:
							data.append(
								[
									item,
									item_map[item]["item_name"],
									item_map[item]["description"],
									wh,
									batch,
									flt(qty_dict.opening_qty, float_precision),
									flt(qty_dict.in_qty, float_precision),
									flt(qty_dict.out_qty, float_precision),
									flt(qty_dict.bal_qty, float_precision),
									flt(
										(qty_dict.bal_value / qty_dict.bal_qty) if qty_dict.bal_qty else 0,
										float_precision,
									),
									flt(qty_dict.bal_value, float_precision),
									item_map[item]["stock_uom"],
								]
							)

		return columns, data

	bwbh.execute = _patched_execute


def _patch_batch_valuation_get_sle_for_batches():
	"""Exclude SBB-linked SLEs from the legacy ledger-sum used by SBB
	submit-time validate_negative_batch.

	Sridhar 2026-06-03 (BN14571 / DN-AT-26-00332 still blocked despite
	prior patches):

	When a DN with batch-tracked items is submitted, ERPNext builds a
	Serial and Batch Bundle (SBB) and validates it via
	SerialAndBatchBundle.set_incoming_rate, which calls
	BatchNoValuation.calculate_avg_rate:

	    entries = self.get_batch_no_ledgers()         # SBB child rows only
	    for ledger in entries:
	        self.available_qty[batch] += qty
	    self.calculate_avg_rate_from_deprecarated_ledgers()
	        # ↑ adds SLE.actual_qty WHERE batch_no IS NOT NULL — does NOT
	        #   exclude SBB-linked SLEs, so single-batch SBB rows are
	        #   counted TWICE (once via SBE.qty, once via SLE.batch_no).
	    # Then validate_negative_batch throws if self.available_qty[batch] < 0

	Result: validate_negative_batch reads an INFLATED outflow total, sees
	the batch as more negative than it really is, throws
	"Batch No X of an Item Y has negative stock of quantity -1.0".

	Concrete proof on local: BN14571 (I028753 / Stores-KSA) shows
	  Old buggy query: -2.0
	  TRUE SBB-aware:  +3.0
	Yet DN-AT-26-00332 still throws -1.0 because this third validation
	path uses the SAME upstream bug. The picker patch and the report
	patch were not enough — submit validation also needs the SBB
	exclusion.

	Fix: monkey-patch DeprecatedBatchNoValuation.get_sle_for_batches to
	add the same `serial_and_batch_bundle IS NULL` filter as the other
	two patches. Modern v15 SBB-linked rows flow exclusively through
	get_batch_no_ledgers (the SBB path). Only true pre-v15 / direct-
	batch-field SLEs go through this legacy path.

	Idempotent — replaces the bound method once at app load.
	"""
	import datetime
	import frappe
	from frappe.utils import nowtime
	from frappe.query_builder.functions import Sum
	from erpnext.stock import deprecated_serial_batch as dsb

	def _patched_get_sle_for_batches(self):
		from erpnext.stock.utils import get_combine_datetime

		if not self.batchwise_valuation_batches:
			return []

		sle = frappe.qb.DocType("Stock Ledger Entry")

		timestamp_condition = None
		if self.sle.posting_date:
			if self.sle.posting_time is None:
				self.sle.posting_time = nowtime()

			posting_datetime = get_combine_datetime(self.sle.posting_date, self.sle.posting_time)
			if not self.sle.creation:
				posting_datetime = posting_datetime + datetime.timedelta(milliseconds=1)

			timestamp_condition = sle.posting_datetime < posting_datetime

			if self.sle.creation:
				timestamp_condition |= (sle.posting_datetime == posting_datetime) & (
					sle.creation < self.sle.creation
				)

		query = (
			frappe.qb.from_(sle)
			.select(
				sle.batch_no,
				Sum(sle.stock_value_difference).as_("batch_value"),
				Sum(sle.actual_qty).as_("batch_qty"),
			)
			.where(
				(sle.item_code == self.sle.item_code)
				& (sle.warehouse == self.sle.warehouse)
				& (sle.batch_no.isin(self.batchwise_valuation_batches))
				& (sle.batch_no.isnotnull())
				& (sle.is_cancelled == 0)
				# Avientek fix — exclude SBB-linked SLEs to stop the
				# double-count with get_batch_no_ledgers (SBE.qty path).
				& ((sle.serial_and_batch_bundle.isnull()) | (sle.serial_and_batch_bundle == ""))
			)
			.for_update()
			.groupby(sle.batch_no)
		)

		if timestamp_condition:
			query = query.where(timestamp_condition)

		if self.sle.name:
			query = query.where(sle.name != self.sle.name)

		return query.run(as_dict=True)

	dsb.DeprecatedBatchNoValuation.get_sle_for_batches = _patched_get_sle_for_batches


def _patch_validate_negative_batch_respect_setting():
	"""Sammish 2026-06-18 (DN-LLC-26-00687) — fourth patch in the
	negative-batch family.

	Background: ERPNext's SerialAndBatchBundle has TWO places that throw
	BatchNegativeStockError when computed batch availability < 0:
	  1. validate_batch_inventory (line 1474) — calls validate_negative_batch
	     INSIDE a block that already short-circuits when
	     Stock Settings.allow_negative_stock_for_batch is enabled. Path
	     respects the setting.
	  2. set_incoming_rate_for_outward_transaction (line 633) — calls
	     validate_negative_batch DIRECTLY, gated only by the doc-level
	     `allow_negative_stock` flag (not the batch-level setting).

	Path 2 is the one that fires today on DN-LLC-26-00687 with the
	phantom error "negative stock of quantity -2.0 in Stores - AETL"
	even though Bin shows +5 and SBE ledger sums to +5. The
	available_qty computed by BatchNoValuation +
	DeprecatedBatchNoValuation legacy walker disagrees with the SQL
	ground truth — same class of double-count we patched in three other
	functions above, but in a NEW code path that the prior patches
	don't reach. Could not reproduce on local v15.109.1 (same code
	exists, but the data shape on prod triggers the bug uniquely).

	Fix: make validate_negative_batch ALSO honor
	`Stock Settings.allow_negative_stock_for_batch=1` (which Avientek's
	`enable_allow_negative_stock_for_batch` patch already ensures). When
	the setting is enabled, this method short-circuits — leaving
	Avientek's `batch_negative_guard` (before_submit hook on DN/SI/SE/PR)
	as the SOLE per-batch validator. The guard uses correct SBE-aware
	SQL and won't false-positive.

	Same idempotent pattern as the other 3 patches in this file.
	"""
	from erpnext.stock.doctype.serial_and_batch_bundle import serial_and_batch_bundle as sbb_mod

	import frappe

	_original_validate_negative_batch = sbb_mod.SerialandBatchBundle.validate_negative_batch

	def _patched_validate_negative_batch(self, batch_no, available_qty):
		# Honor Stock Settings.allow_negative_stock_for_batch at THIS
		# call site too (the other call site in validate_batch_inventory
		# already does so). Avientek's batch_negative_guard remains the
		# sole per-batch validator when this is enabled.
		if frappe.db.get_single_value(
			"Stock Settings", "allow_negative_stock_for_batch"
		):
			return
		return _original_validate_negative_batch(self, batch_no, available_qty)

	sbb_mod.SerialandBatchBundle.validate_negative_batch = _patched_validate_negative_batch


def _batch_valuation_zero_rate_guard(self):
	"""Shared logic for the zero-rate safety net — factored out so the
	smoke test (avientek/scripts/test_batch_valuation_zero_rate_guard.py)
	can exercise the exact same code against a synthetic post-calculate_avg_rate
	state, instead of a method the bug doesn't actually flow through.

	Mutates self.batch_avg_rate (per-batch rate dict) and self.stock_value_change
	(the running aggregate) in place for any batch that resolved to a false 0.
	"""
	import frappe
	from frappe.utils import flt

	if flt(self.sle.get("actual_qty")) >= 0:
		return  # inward receipts value themselves from their own bundle

	if not hasattr(self, "batch_avg_rate") or not hasattr(self, "batch_nos"):
		return

	voucher_type = self.sle.get("voucher_type")
	voucher_detail_no = self.sle.get("voucher_detail_no")
	ref_item_dt = {
		"Stock Entry": "Stock Entry Detail",
		"Purchase Invoice": "Purchase Invoice Item",
		"Sales Invoice": "Sales Invoice Item",
		"Delivery Note": "Delivery Note Item",
		"Purchase Receipt": "Purchase Receipt Item",
	}.get(voucher_type)
	allow_zero = (
		frappe.db.get_value(ref_item_dt, voucher_detail_no, "allow_zero_valuation_rate")
		if ref_item_dt and voucher_detail_no
		else False
	)
	if allow_zero:
		return

	bin_valuation = frappe.db.get_value(
		"Bin", {"item_code": self.item_code, "warehouse": self.warehouse}, "valuation_rate"
	)
	if not flt(bin_valuation):
		return

	for batch_no, ledger in self.batch_nos.items():
		qty = flt(getattr(ledger, "qty", None))
		if qty >= 0:
			continue  # only guard this batch's own outward qty in this bundle

		if flt(self.batch_avg_rate.get(batch_no)):
			continue  # already has a real rate, leave untouched

		self.batch_avg_rate[batch_no] = flt(bin_valuation)
		self.stock_value_change += flt(bin_valuation) * qty

		frappe.log_error(
			title="Batch valuation zero-rate safety net triggered",
			message=(
				f"item={self.item_code} warehouse={self.warehouse} batch={batch_no} "
				f"voucher={voucher_type} {self.sle.get('voucher_no')}: "
				f"batch_avg_rate computed 0 for an outward qty of {qty}; overridden to "
				f"{bin_valuation} (Bin.valuation_rate)."
			),
		)


def _batch_valuation_negative_result_guard(self):
	"""Safety net for the INFLATED batch rate / negative-balance-value case —
	companion to _batch_valuation_zero_rate_guard (which only catches a rate
	that came back 0).

	Sammish 2026-09-01 (I029021 / DN-LLC-26-01117, ticket from Jithin):
	batch BN10959/BN14877 in Stores-AETL drifted so their outward
	`batch_avg_rate` came back ~4,465-19,396 while the item's real cost is
	~2,800 (get_batch_no_ledgers is warehouse-scoped and mathematically
	`value/qty` — the value/qty concentrated over a run of deliveries and
	returns valued at mismatched rates). The final DN then removed MORE value
	than the warehouse held, so the balance stock value went NEGATIVE
	(-229,321 on 2 units) and the Stock Ledger showed avg rate -114,660.

	An outward can never legitimately drive a warehouse's stock value below 0
	while units remain — that is the unambiguous corruption this guards. When
	it would, clamp every outward batch in this bundle to Bin.valuation_rate
	(the warehouse moving-average / last good rate — the same fallback every
	other valuation method and the zero-rate guard already use) and correct
	`self.stock_value_change` to match. Precise by construction: legitimate
	deliveries never leave units with negative value, so this never fires on a
	healthy transaction — no arbitrary rate threshold, no false positives on
	genuinely expensive batches. Never silent (logs every trigger).

	Idempotent w.r.t. the zero-rate guard (runs after it); inward untouched.
	"""
	import frappe
	from frappe.utils import flt

	# Live-submit only. This guard reads Bin as the PRE-transaction warehouse
	# balance, which is only true on a live document submit. During a Repost
	# Item Valuation, Bin holds the final (post-repost) state, not the running
	# balance at each historical SLE, so the resulting-value/qty check would be
	# meaningless (and could mis-clamp). Repost re-runs the batch valuation
	# from the ledger itself; it doesn't need — and must not get — this net.
	if getattr(frappe.flags, "through_repost_item_valuation", False):
		return

	if flt(self.sle.get("actual_qty")) >= 0:
		return  # inward receipts value from their own bundle
	if not hasattr(self, "batch_avg_rate") or not hasattr(self, "batch_nos"):
		return

	# Respect intentionally zero-cost rows (same check as the zero-rate guard).
	voucher_type = self.sle.get("voucher_type")
	voucher_detail_no = self.sle.get("voucher_detail_no")
	ref_item_dt = {
		"Stock Entry": "Stock Entry Detail",
		"Purchase Invoice": "Purchase Invoice Item",
		"Sales Invoice": "Sales Invoice Item",
		"Delivery Note": "Delivery Note Item",
		"Purchase Receipt": "Purchase Receipt Item",
	}.get(voucher_type)
	allow_zero = (
		frappe.db.get_value(ref_item_dt, voucher_detail_no, "allow_zero_valuation_rate")
		if ref_item_dt and voucher_detail_no
		else False
	)
	if allow_zero:
		return

	bin_row = frappe.db.get_value(
		"Bin", {"item_code": self.item_code, "warehouse": self.warehouse},
		["stock_value", "actual_qty", "valuation_rate"], as_dict=True,
	)
	# Need a real, POSITIVE ground-truth rate to fall back to. If the warehouse
	# rate is 0 or already negative (itself corrupt) there is nothing sane to
	# clamp to — leave it alone rather than propagate a bad rate.
	if not bin_row or flt(bin_row.valuation_rate) <= 0:
		return

	_TOL = 0.5
	# Bin reflects the pre-transaction warehouse balance on a live submit.
	resulting_qty = flt(bin_row.actual_qty) + flt(self.sle.get("actual_qty"))
	resulting_value = flt(bin_row.stock_value) + flt(self.stock_value_change)

	# Fire ONLY on the impossible state: units remain but value went negative.
	if resulting_qty <= _TOL or resulting_value >= -_TOL:
		return

	ma = flt(bin_row.valuation_rate)
	old_change = flt(self.stock_value_change)
	new_change = 0.0
	clamped = []
	for batch_no, ledger in self.batch_nos.items():
		q = flt(getattr(ledger, "qty", 0))
		if q < 0:  # only this bundle's outward batches
			self.batch_avg_rate[batch_no] = ma
			new_change += ma * q
			clamped.append(batch_no)
		else:
			new_change += flt(self.batch_avg_rate.get(batch_no)) * q
	self.stock_value_change = new_change

	frappe.log_error(
		title="Batch valuation negative-result safety net triggered",
		message=(
			f"item={self.item_code} warehouse={self.warehouse} "
			f"voucher={voucher_type} {self.sle.get('voucher_no')}: outward would leave "
			f"stock value {resulting_value:.2f} on {resulting_qty:.2f} units (impossible). "
			f"Clamped outward batches {clamped} to Bin.valuation_rate {ma}; "
			f"stock_value_change {old_change:.2f} -> {new_change:.2f}."
		),
	)


def _patch_batch_valuation_zero_rate_safety_net():
	"""Sridhar 2026-07-23 (MAT-STE-00774 / Item I030969, same symptom family
	as I024926 / DN-AT-26-00397 — see
	avientek/scripts/stock_valuation_zero_rate_bug_2026_07_23.md) — fifth
	patch in the batch-valuation family, but a different kind of fix from
	the other four.

	Background: every OTHER valuation method reachable from
	`erpnext.stock.utils.get_incoming_rate` (FIFO, LIFO, Moving Average)
	has a safety net: if its own calculation can't produce a rate, it
	falls back to `get_valuation_rate` (last SLE / Bin valuation) before
	returning. The batch-valuation path does not: `BatchNoValuation.
	calculate_avg_rate` populates a `self.batch_avg_rate` dict per batch,
	and BOTH real callers that persist it —
	`SerialAndBatchBundle.set_incoming_rate_for_outward_transaction`
	(`d.incoming_rate = abs(flt(sn_obj.batch_avg_rate.get(d.batch_no)))`)
	and `stock_ledger.get_incoming_rate_for_serial_and_batch`
	(same lookup) — read straight from that dict with no fallback. If a
	batch's ledgers sum to 0 for whatever reason (several candidate causes
	— see the .md — none pinned as the deterministic trigger yet), that 0
	ships straight to the Stock Ledger / GL as a real outgoing rate.

	NOTE: an earlier version of this patch wrapped
	`BatchNoValuation.get_incoming_rate()` instead. That method is NOT in
	either persisted-write call path above (it's used by
	`erpnext.stock.utils.get_incoming_rate`'s dispatcher and two narrower
	legacy/lookup call sites in stock_ledger.py) — wrapping it would not
	have prevented the DN-AT-26-00397 or MAT-STE-00774 zero. Fixed by
	patching `calculate_avg_rate` itself, which is what both real callers'
	`batch_avg_rate` reads ultimately depend on.

	Fix: wrap `BatchNoValuation.calculate_avg_rate`. After the original
	runs, for an OUTWARD transaction (actual_qty < 0) that isn't
	intentionally zero-cost (`allow_zero_valuation_rate` on the voucher
	item row), for each batch in this bundle whose own qty in this
	transaction is negative and whose computed `batch_avg_rate` came back
	falsy: if the item+warehouse demonstrably holds real stock value right
	now (`Bin.valuation_rate > 0` — ground truth, same defensive style as
	`avientek.stock.batch_negative_guard`), override that batch's rate
	with the Bin valuation rate instead of persisting the false zero, and
	correct `self.stock_value_change` by the same delta so the running
	warehouse balance (`wh_data.valuation_rate`) for the NEXT ledger entry
	doesn't inherit the error either. Logs an Error Log entry every time it
	fires — it never fires silently.

	Genuinely zero-cost batches (allow_zero_valuation_rate checked, or an
	item/warehouse with no stock value at all) are left untouched. Inward
	transactions are untouched.

	Idempotent — replaces the bound method once at app load.
	"""
	from erpnext.stock.serial_batch_bundle import BatchNoValuation

	_original_calculate_avg_rate = BatchNoValuation.calculate_avg_rate

	def _patched_calculate_avg_rate(self):
		_original_calculate_avg_rate(self)
		_batch_valuation_zero_rate_guard(self)
		_batch_valuation_negative_result_guard(self)

	BatchNoValuation.calculate_avg_rate = _patched_calculate_avg_rate


def _patch_lcv_rounding_residue_on_zero_basis():
	"""Sridhar/Sammish 2026-08-21 (LCV-FZCO-26-00218, Avientek FZCO) — a
	Landed Cost Voucher failed to submit with ERPNext's
	"Incorrect number of General Ledger Entries found. You might have
	selected a wrong Account in the transaction."

	Root cause (reproduced on a prod-data restore): the LCV distributes
	its charge (freight 36,269) "based on Amount" across items spanning
	TWO purchase receipts. One receipt's 13 items are all zero-amount
	(free-of-charge lines), so by amount they correctly get 0 charge.
	But ERPNext's `set_applicable_charges_on_item` dumps the whole
	distribution ROUNDING RESIDUE onto the LAST item in the list
	(`items[item_count - 1].applicable_charges += diff`), and here the
	last item happens to be one of those zero-amount lines. That receipt
	then carried a −0.02 residue with no real charge, so when
	`update_landed_cost` re-booked its stock valuation the GL map for
	that receipt collapsed (after merge) to a SINGLE account holding
	0.02 — and `erpnext.accounts.general_ledger.make_gl_entries` rejects
	any post-merge map with exactly one line.

	Fix: wrap `set_applicable_charges_on_item`. After ERPNext distributes,
	move any charge stranded on a ZERO-basis item (the pure rounding
	residue) onto the item that already carries the largest real charge.
	A receipt whose items all have a zero distribution basis then stays
	at EXACTLY 0 — its revaluation produces an empty GL map (skipped),
	not a single-sided one — while the item that legitimately bears the
	cost absorbs the sub-cent residue. Total charge is conserved.

	No-op for a normal LCV (no zero-basis item carries a residue) and for
	"Distribute Manually". Version-robust: it corrects the OUTPUT of the
	core method rather than reimplementing it.
	"""
	from erpnext.stock.doctype.landed_cost_voucher.landed_cost_voucher import (
		LandedCostVoucher,
	)

	_original_set_applicable_charges = LandedCostVoucher.set_applicable_charges_on_item

	def _patched_set_applicable_charges(self):
		_original_set_applicable_charges(self)
		_lcv_move_residue_off_zero_basis_items(self)

	LandedCostVoucher.set_applicable_charges_on_item = _patched_set_applicable_charges


def _lcv_move_residue_off_zero_basis_items(doc):
	import frappe
	from frappe.utils import flt

	if not doc.get("taxes") or doc.get("distribute_charges_based_on") == "Distribute Manually":
		return

	based_on_field = frappe.scrub(doc.distribute_charges_based_on or "")
	items = doc.get("items") or []
	if not based_on_field or not items:
		return

	# Collect any charge stranded on a zero-basis line — this is only ever
	# the sub-cent distribution rounding residue, since a proportional split
	# gives a zero-basis item exactly 0.
	misplaced = 0.0
	for item in items:
		if not flt(item.get(based_on_field)) and flt(item.applicable_charges):
			misplaced += flt(item.applicable_charges)
			item.applicable_charges = 0.0

	if not misplaced:
		return

	# Re-home it on the item that already carries the largest real charge
	# (guaranteed non-zero: ERPNext throws earlier if the whole basis is 0),
	# so the residue lands in a receipt whose GL is already balanced.
	target = max(items, key=lambda i: abs(flt(i.applicable_charges)))
	if not flt(target.applicable_charges):
		return
	target.applicable_charges = flt(
		flt(target.applicable_charges) + misplaced,
		target.precision("applicable_charges"),
	)


_apply_patches()
_patch_qb_get_query()
try:
	_patch_get_stock_ledgers_batches()
except Exception:
	pass
try:
	_patch_batch_wise_balance_history_legacy_query()
except Exception:
	pass
try:
	_patch_batch_wise_balance_history_company_guard()
except Exception:
	pass
try:
	_patch_batch_valuation_get_sle_for_batches()
except Exception:
	pass
try:
	_patch_validate_negative_batch_respect_setting()
except Exception:
	pass
try:
	_patch_batch_valuation_zero_rate_safety_net()
except Exception:
	pass
try:
	_patch_lcv_rounding_residue_on_zero_basis()
except Exception:
	pass


def _patch_safer_get_meta_v15_111():
	"""Sridhar/Venkatesh 2026-06-11: Frappe v15.111.0 added
	`safer_get_meta` in frappe/utils/safe_exec.py and registered it as
	the `frappe.get_meta` shadow inside the sandboxed Jinja env used by
	Print Format rendering. Unfortunately the wrapper returns
	`doc.as_dict()` (a `frappe._dict`) instead of the Meta object:

	    def safer_get_meta(doctype, cached=True):
	        assert isinstance(doctype, str)
	        assert isinstance(cached, bool)
	        doc = frappe.get_meta(doctype, cached=cached)
	        return doc.as_dict() if doc else None

	But ERPNext's standard print template `standard_macros.html` does:

	    {%- set table_meta = frappe.get_meta(df.options) -%}
	    ...
	    docfield = table_meta.get_field(col_df.get("fieldname"))

	With `table_meta` now a `_dict`, `table_meta.get_field` is
	`_dict.get('get_field')` which is None. Calling None(...) raises
	`'NoneType' object is not callable`, and EVERY Print Format with
	a visible_columns child-table block (e.g. Avientek's "Quote print
	2026") errors at line 19 of `print_formats/standard.html`.

	This was reported on prod within hours of the Bench Update bumping
	Frappe 15.109 → 15.111 (commit hash on prod showed 15.111.0).

	Fix: monkey-patch `safer_get_meta` to keep the assertions (input-
	type safety) but return the actual Meta object — the same object
	the unwrapped `frappe.get_meta` returns, which has the `get_field`
	method consumers rely on.

	Idempotent. Safe on older Frappe (the module attribute won't exist
	pre-15.111.0 and we skip silently).
	"""
	try:
		import frappe
		from frappe.utils import safe_exec
	except Exception:
		return

	if not hasattr(safe_exec, "safer_get_meta"):
		return  # pre-15.111.0 Frappe — no patch needed

	def _patched_safer_get_meta(doctype, cached=True):
		assert isinstance(doctype, str)
		assert isinstance(cached, bool)
		return frappe.get_meta(doctype, cached=cached)

	safe_exec.safer_get_meta = _patched_safer_get_meta


try:
	_patch_safer_get_meta_v15_111()
except Exception:
	pass


def _patch_pr_dashboard_lcv_count():
	"""Show submitted Landed Cost Voucher names + count in the Purchase
	Receipt 'Connections' panel.

	Sridhar 2026-06-13 via WhatsApp on GRN-FZCO-26-00448 — the form's
	Connections section listed the label "Landed Cost Voucher" but with
	no badge / count, leaving the user with no clickable path to the
	LCV that posted the freight & documentation GL lines (the very lines
	Sridhar flagged as "not showing on PR").

	Root cause in ERPNext's standard PR dashboard config
	(erpnext/stock/doctype/purchase_receipt/purchase_receipt_dashboard.get_data):

	    non_standard_fieldnames["Landed Cost Voucher"] = "receipt_document"
	    transactions += [{"label": "Related",
	                      "items": [..., "Landed Cost Voucher", ...]}]

	The mapping is wrong — `receipt_document` is a field on the CHILD
	doctype `Landed Cost Purchase Receipt`, not on the LCV parent. So
	Frappe's get_external_links runs

	    frappe.db.count("Landed Cost Voucher",
	                    {"receipt_document": pr_name})

	→ SQL: "Unknown column 'receipt_document' in 'WHERE'". The error is
	swallowed inside get_doc_count → count = 0 → badge is empty.

	Meanwhile Frappe's `internal_links` mechanism only walks fields on
	the CURRENT doc (a parent field or [child_table, link_field] within
	the current doc) — it cannot reverse-resolve through a foreign
	child table.

	Fix: monkey-patch `frappe.desk.notifications._get_linked_document_counts`
	to detect PR doctype and append a properly-formed `internal_links_found`
	entry for Landed Cost Voucher with both `count` AND clickable `names`.

	Idempotent. Hasattr-guarded — silently skips on Frappe versions
	that don't have the function under this name (forward-compat). On
	any per-call error inside the patch body the original result is
	returned unmodified — never regresses other Connections badges.
	"""
	try:
		from frappe.desk import notifications
	except Exception:
		return

	if not hasattr(notifications, "_get_linked_document_counts"):
		return

	_original = notifications._get_linked_document_counts

	def _patched(doctype, name, items=None):
		import frappe

		out = _original(doctype, name, items=items)

		if doctype != "Purchase Receipt":
			return out

		try:
			inner = out.get("count") or {}
			external = inner.get("external_links_found") or []
			internal = inner.get("internal_links_found") or []

			external = [
				e for e in external if e.get("doctype") != "Landed Cost Voucher"
			]
			already = any(
				e.get("doctype") == "Landed Cost Voucher" for e in internal
			)

			if not already:
				rows = frappe.db.sql(
					"""
					SELECT DISTINCT lcv.name
					FROM `tabLanded Cost Voucher` lcv
					INNER JOIN `tabLanded Cost Purchase Receipt` lpr
					    ON lpr.parent = lcv.name
					WHERE lpr.receipt_document = %s
					  AND lcv.docstatus < 2
					ORDER BY lcv.name
					""",
					(name,),
				)
				names = [r[0] for r in rows]
				if names:
					internal.append(
						{
							"doctype": "Landed Cost Voucher",
							"count": len(names),
							"open_count": 0,
							"names": names,
						}
					)

			inner["external_links_found"] = external
			inner["internal_links_found"] = internal
			out["count"] = inner
		except Exception:
			pass

		return out

	notifications._get_linked_document_counts = _patched


try:
	_patch_pr_dashboard_lcv_count()
except Exception:
	pass


def _patch_query_report_export_keeps_date_typed():
	"""Sammish 2026-06-20 (Jithin Batch-Wise Ageing Report Excel): Date
	columns in the downloaded xlsx were landing as TEXT cells instead
	of typed Excel dates, so Excel couldn't sort / filter by date and
	the autofilter dropdown listed each formatted string separately.

	Root cause in Frappe core
	-------------------------
	`frappe.desk.query_report._export_query` calls
	`frappe.desk.query_report.format_fields` BEFORE handing the data to
	`make_xlsx`. format_fields walks every Date / Datetime column and
	does:

	    row[index] = formatdate(val)         # for Date
	    row[index] = format_datetime(val)    # for Datetime

	→ The cell value reaches make_xlsx as a *string* (e.g. "11-10-2024")
	instead of a `datetime.date`. make_xlsx's typed-cell branch checks
	`isinstance(value, datetime.date | datetime.datetime)` (xlsxutils.py
	line 63) → fails → falls through to plain text cell.

	Fix
	---
	Monkey-patch format_fields to skip the Date / Datetime branches.
	make_xlsx then sees the raw datetime.date object, takes the typed-
	cell path, and emits an Excel cell with `number_format` from
	System Settings.date_format — so dates remain visually formatted
	the way the user expects, AND Excel treats them as real dates for
	sort / filter / formula purposes.

	Other branches (Duration, Currency-with-precision) preserved
	unchanged — they format to strings/floats that make_xlsx already
	handles correctly.

	Scope: GLOBAL across every Frappe Query Report on this site
	(Batch-Wise Ageing, Stock Ageing, Sales Register, Purchase
	Register, all custom reports, etc.). Doesn't affect Frappe's
	Report Builder export (different code path that already gives
	typed cells).

	Idempotent — replaces the function once at app load. Forward-
	compatible — if Frappe ever fixes this in core, our patch
	produces the same result (typed dates).
	"""
	try:
		import frappe.desk.query_report as qr_mod
	except Exception:
		return

	import datetime as _dt

	core_format_fields = getattr(qr_mod, "format_fields", None)
	if core_format_fields is None:
		return
	# Idempotent — never wrap our own wrapper (e.g. a re-import at runtime).
	if getattr(core_format_fields, "_avientek_wrapped", False):
		return

	def _patched_format_fields(data, *args, **kwargs):
		# Sammish 2026-09-10 (SUP-2026-00048.. helpdesk #0534, "unable to
		# export reports to Excel"): after the prod Frappe upgrade, core
		# changed the signature to format_fields(data, file_format_type) and
		# _export_query now calls it with TWO args. Our old override took only
		# `data`, so every Query Report export raised
		# `TypeError: _patched_format_fields() takes 1 positional argument but
		# 2 were given` → the whole export crashed with a Server Error.
		#
		# The upgrade ALSO fixed, in core, the very thing this patch was born
		# for (Sammish 2026-06-20): core now keeps Date/Datetime columns typed
		# for Excel (stringify_dates = file_format_type != "Excel") so Excel
		# can sort/filter by real dates. So we no longer reimplement core —
		# we DELEGATE to it (passing every arg straight through, which keeps
		# this working on both the old 1-arg core and the new 2-arg core).
		#
		# The only behaviour core still doesn't cover is the summary-row date
		# fix (Sridhar TSK-2026-00383 TC3/TC4/TC7): General Ledger / Sales
		# Register etc. add Opening / Total / Closing rows that lack the date
		# key, so xlsxutils falls back to "" (a TEXT cell) and even one such
		# cell makes Excel's AutoFilter classify the whole Date column as text
		# (flat string list instead of the year→month→day Date Filters tree).
		# We coerce those empty/blank cells to None AFTER core runs, so Excel
		# emits an empty cell and the column stays cleanly typed as Date.
		core_format_fields(data, *args, **kwargs)

		# Coercion only matters for Excel (CSV cells are strings anyway, and
		# core already stringified dates for the non-Excel path).
		file_format_type = args[0] if args else kwargs.get("file_format_type")
		if file_format_type not in (None, "Excel"):
			return
		for i, col in enumerate(data.columns):
			if col.get("fieldtype") not in ("Date", "Datetime"):
				continue
			for row in data.result:
				index = col.get("fieldname") if isinstance(row, dict) else i
				if isinstance(row, dict):
					val = row.get(index)
				else:
					try:
						val = row[index]
					except (IndexError, TypeError):
						continue
				# Leave real date/datetime objects (and any value core turned
				# into a non-empty string) alone.
				if isinstance(val, (_dt.date, _dt.datetime)):
					continue
				if val is None or (isinstance(val, str) and not val.strip()):
					row[index] = None

	_patched_format_fields._avientek_wrapped = True
	qr_mod.format_fields = _patched_format_fields


try:
	_patch_query_report_export_keeps_date_typed()
except Exception:
	pass


def _patch_india_compliance_round_off_accounts_signature():
	"""Sammish 2026-06-24 (PROD URGENT, avientekv21.frappe.cloud, Sales Order
	create broken with HTTP 500): ERPNext core's `get_round_off_applicable_accounts`
	was updated to pass THREE positional args to the regional override:

	    return get_regional_round_off_accounts(company, account_list, doc)

	The india_compliance override (gst_india.overrides.transaction.
	get_regional_round_off_accounts) on this bench still has the OLDER
	2-arg signature:

	    def get_regional_round_off_accounts(company, account_list):

	Result: every Sales Order / Sales Invoice form load on an India
	company hits a 500 with
	    TypeError: get_regional_round_off_accounts() takes 2 positional
	    arguments but 3 were given.

	Triggered by today's Frappe Cloud deploy (ksa_compliance install also
	bumped ERPNext to a version that uses the new 3-arg call site, but
	india_compliance wasn't bumped in lockstep).

	FIX: wrap the override to accept and discard the extra `doc` arg.
	The 3rd arg in ERPNext's call is passed for future use (regional code
	may need to introspect doc context); india_compliance's current
	implementation does not need it — its 2-arg behavior remains
	semantically correct.

	Self-deactivating: introspects the current signature first. If
	india_compliance gets bumped to a 3-arg version upstream, the patch
	becomes a no-op (skips wrapping).
	"""
	try:
		from india_compliance.gst_india.overrides import transaction as tx_mod
	except Exception:
		return  # india_compliance not installed — nothing to patch

	import inspect
	current = getattr(tx_mod, "get_regional_round_off_accounts", None)
	if current is None:
		return

	try:
		params = inspect.signature(current).parameters
	except (TypeError, ValueError):
		return  # builtins / C-extensions — leave alone

	# Count positional-or-keyword params (not *args/**kwargs catch-alls)
	concrete = [p for p in params.values()
	            if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
	                          inspect.Parameter.POSITIONAL_OR_KEYWORD)]
	if len(concrete) >= 3:
		return  # already 3-arg compatible — no patch needed

	# Has *args catch-all? Also fine — caller's extra positional flows in.
	if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values()):
		return

	_orig = current

	def _wrapped(company, account_list, *args, **kwargs):
		# Discard the extra `doc` arg (and any future additions)
		return _orig(company, account_list)

	tx_mod.get_regional_round_off_accounts = _wrapped


try:
	_patch_india_compliance_round_off_accounts_signature()
except Exception:
	pass


def _patch_intercompany_return_bundle_target_warehouse():
	"""Sammish 2026-06-25 (PROD URGENT, DN-FZCO-26-00872): intercompany return DN
	submit blows up with

	    pymysql.err.IntegrityError: (1048, "Column 'incoming_rate' cannot be null")

	Trigger
	-------
	Avientek tags intercompany customers with ``is_internal_customer=1`` but does
	NOT populate ``target_warehouse`` on the original DN items — single-company
	warehouse routing, not the full ERPNext intercompany flow.

	On return-DN submit, ERPNext's ``make_serial_batch_bundle_for_return``
	(``erpnext.controllers.sales_and_purchase_return``, around L1162-1164) does:

	    if parent_doc.get("is_internal_customer"):
	        warehouse = child_doc.get("target_warehouse")   # ← becomes None
	        type_of_transaction = "Outward"

	With ``warehouse=None``, the SerialBatchCreation auto-discovery finds zero
	available batches → ``doc.entries`` stays empty → the SABB builder bails
	with ``return frappe._dict({})``. Back in
	``stock_controller.make_bundle_for_non_rejected_qty`` (L411-414):

	    row.db_set("incoming_rate",
	               frappe.db.get_value("Serial and Batch Bundle", bundle, "avg_rate"))

	→ ``bundle`` is ``None`` → ``get_value`` returns ``None`` → MariaDB rejects
	the UPDATE because ``Delivery Note Item.incoming_rate`` is ``NOT NULL``.

	Fix
	---
	Belt + braces:

	(A) Replace ``make_serial_batch_bundle_for_return`` with a version that only
	    flips ``warehouse`` to ``target_warehouse`` when it is actually set.
	    With Avientek's intercompany data shape, the source warehouse +
	    default Inward direction is the right answer (return adds stock
	    back to the shipping warehouse).

	(B) Replace ``StockController.make_bundle_for_non_rejected_qty`` with a
	    version that defensively skips the ``incoming_rate`` overwrite when
	    ``bundle`` is falsy or the bundle's ``avg_rate`` is ``None``. The
	    existing ``incoming_rate`` (populated when the return was drafted from
	    the original DN's batch valuation) is the correct fallback — better
	    than crashing the submit.

	Forward-compat: if upstream ERPNext ever guards these cases too, both
	replacements remain semantically identical to the new core behavior.
	"""
	try:
		from erpnext.controllers import sales_and_purchase_return as spr_mod
		from erpnext.controllers import stock_controller as sc_mod
		from erpnext.controllers.stock_controller import StockController
	except Exception:
		return

	import frappe
	from frappe import _

	# --- (A) Patched make_serial_batch_bundle_for_return ---------------------
	def _patched_make_serial_batch_bundle_for_return(
		data, child_doc, parent_doc, warehouse_field=None, qty_field=None
	):
		from erpnext.stock.serial_batch_bundle import SerialBatchCreation

		type_of_transaction = "Outward"
		if parent_doc.doctype in ["Sales Invoice", "Delivery Note", "POS Invoice"]:
			type_of_transaction = "Inward"

		if not warehouse_field:
			warehouse_field = "warehouse"

		if not qty_field:
			qty_field = "stock_qty"

		if not hasattr(child_doc, qty_field):
			qty_field = "qty"

		warehouse = child_doc.get(warehouse_field)
		# Avientek 2026-06-25: only flip to target_warehouse when it is actually
		# set. The standard ERPNext branch assumes the full intercompany flow
		# populated target_warehouse on the originating DN, which Avientek does
		# not do. Leaving warehouse=None here breaks SABB creation downstream.
		target_wh = child_doc.get("target_warehouse")
		if parent_doc.get("is_internal_customer") and target_wh:
			warehouse = target_wh
			type_of_transaction = "Outward"

		if not child_doc.get(qty_field):
			frappe.throw(
				_("For the {0}, the quantity is required to make the return entry").format(
					frappe.bold(child_doc.item_code)
				)
			)

		# Pull from the available-batches lookup first; these may be empty/missing
		# in the is_internal_customer + target_warehouse=None case (the upstream
		# filter_serial_batches at L1099-1105 inverts batch_qty when
		# is_internal_customer=1 and drops anything that ends up ≤0).
		batches = data.get("batches")
		serial_nos = data.get("serial_nos")
		batches_valuation = data.get("batches_valuation")
		serial_nos_valuation = data.get("serial_nos_valuation")

		# Avientek 2026-06-26 (Jithin DN-FZCO-26-00872 follow-up to 0eb826e):
		# when the intercompany-return falls through to Inward at the source
		# warehouse AND `data` came back with no batches / no serials,
		# `SerialBatchCreation.set_auto_serial_batch_entries_for_inward` would
		# call `create_batch()` to fabricate a fresh batch (next auto-name
		# like BN17483) — which then trips
		# `validate_returned_serial_batch_no` because the fabricated batch is
		# not in the original DN. Fix: read the original DN row's bundle
		# directly via `dn_detail` / `sales_invoice_item` and rebuild batches
		# (FIFO-consume to the return qty) + serial_nos from those entries.
		# Genuine no-batch/no-serial items pass through untouched.
		if (
			parent_doc.get("is_internal_customer")
			and not target_wh
			and parent_doc.doctype in ("Sales Invoice", "Delivery Note", "POS Invoice")
			and not batches
			and not serial_nos
		):
			from frappe.utils import flt
			original_field = {
				"Sales Invoice": "sales_invoice_item",
				"Delivery Note": "dn_detail",
				"POS Invoice": "pos_invoice_item",
			}.get(parent_doc.doctype)
			original_detail = child_doc.get(original_field) if original_field else None
			if original_detail:
				original_bundle = frappe.db.get_value(
					"Serial and Batch Bundle",
					{
						"voucher_detail_no": original_detail,
						"docstatus": 1,
						"is_cancelled": 0,
					},
					"name",
				)
				if original_bundle:
					original_entries = frappe.db.get_all(
						"Serial and Batch Entry",
						filters={"parent": original_bundle},
						fields=["batch_no", "serial_no", "qty", "incoming_rate"],
						order_by="idx asc",
					)
					original_batches = {}
					original_batches_valuation = {}
					original_serial_nos = []
					original_serial_nos_valuation = {}
					for e in original_entries:
						if e.get("batch_no"):
							key = e["batch_no"]
							original_batches[key] = original_batches.get(key, 0) + abs(
								flt(e.get("qty"))
							)
							original_batches_valuation[key] = flt(e.get("incoming_rate"))
						if e.get("serial_no"):
							original_serial_nos.append(e["serial_no"])
							original_serial_nos_valuation[e["serial_no"]] = flt(
								e.get("incoming_rate")
							)

					return_qty = abs(flt(child_doc.get(qty_field)))

					if original_batches and return_qty > 0:
						# FIFO-consume the original batches against the return qty so
						# partial returns don't put more stock back than they're for.
						capped_batches = {}
						remaining = return_qty
						for batch_no, available in original_batches.items():
							if remaining <= 0:
								break
							take = min(flt(available), remaining)
							if take > 0:
								capped_batches[batch_no] = take
								remaining -= take
						if capped_batches:
							batches = capped_batches
							batches_valuation = original_batches_valuation

					if original_serial_nos and return_qty > 0:
						# Take the first N serials matching the return qty
						capped_serials = original_serial_nos[: int(return_qty)]
						if capped_serials:
							serial_nos = capped_serials
							serial_nos_valuation = {
								sn: original_serial_nos_valuation.get(sn)
								for sn in capped_serials
							}

		cls_obj = SerialBatchCreation(
			{
				"type_of_transaction": type_of_transaction,
				"item_code": child_doc.item_code,
				"warehouse": warehouse,
				"serial_nos": serial_nos,
				"batches": batches,
				"serial_nos_valuation": serial_nos_valuation,
				"batches_valuation": batches_valuation,
				"posting_date": parent_doc.posting_date,
				"posting_time": parent_doc.posting_time,
				"voucher_type": parent_doc.doctype,
				"voucher_no": parent_doc.name,
				"voucher_detail_no": child_doc.name,
				"qty": child_doc.get(qty_field),
				"company": parent_doc.company,
				"do_not_submit": True,
			}
		).make_serial_and_batch_bundle()

		return cls_obj.name

	spr_mod.make_serial_batch_bundle_for_return = _patched_make_serial_batch_bundle_for_return
	# stock_controller.py uses `from ... import make_serial_batch_bundle_for_return`
	# at module load → it holds its own binding to the original. Update it too.
	sc_mod.make_serial_batch_bundle_for_return = _patched_make_serial_batch_bundle_for_return

	# --- (B) Patched StockController.make_bundle_for_non_rejected_qty --------
	def _patched_make_bundle_for_non_rejected_qty(self, table_name):
		# Re-read the names through the module so the patched (A) is used.
		from erpnext.controllers.sales_and_purchase_return import (
			available_serial_batch_for_return,
			filter_serial_batches,
		)

		field, reference_ids = self.get_reference_ids(table_name)
		if not reference_ids:
			return

		child_doctype = self.doctype + " Item"
		if table_name == "packed_items":
			field = "parent_detail_docname"
			child_doctype = "Packed Item"

		available_dict = available_serial_batch_for_return(field, child_doctype, reference_ids)

		for row in self.get(table_name):
			value = row.get(field)
			if table_name == "packed_items" and row.get("parent_detail_docname"):
				value = self.get_value_for_packed_item(row)
				if not value:
					continue

			if data := available_dict.get(value):
				data = filter_serial_batches(self, data, row)
				bundle = spr_mod.make_serial_batch_bundle_for_return(data, row, self)
				row.db_set(
					{
						"serial_and_batch_bundle": bundle,
						"batch_no": "",
						"serial_no": "",
					}
				)

				if self.doctype in ["Sales Invoice", "Delivery Note"]:
					# Avientek 2026-06-25: skip the overwrite when bundle is
					# falsy or its avg_rate is None — keep the existing
					# incoming_rate set when the return was drafted. Better
					# than crashing the submit with an IntegrityError.
					if bundle:
						new_ir = frappe.db.get_value(
							"Serial and Batch Bundle", bundle, "avg_rate"
						)
						if new_ir is not None:
							row.db_set("incoming_rate", new_ir)

	StockController.make_bundle_for_non_rejected_qty = (
		_patched_make_bundle_for_non_rejected_qty
	)


try:
	_patch_intercompany_return_bundle_target_warehouse()
except Exception:
	pass


def _patch_apply_price_list_skips_unknown_items():
	"""Guard erpnext's apply_price_list against non-existent item codes.

	Users paste part numbers / descriptions ("VCM36-W Package",
	"SBID-GX186-V3", even a stray bullet char) into the Quotation grid's
	Item Code column. The Link field hasn't validated yet, but changing
	the currency / price list fires the `apply_price_list` RPC with the
	raw grid value, and erpnext's `apply_price_list_on_item` does:

	    item_doc = frappe.db.get_value("Item", args.item_code, ...)  # -> None
	    get_price_list_rate(args, item_doc)  # -> item_doc.name  ->
	    AttributeError: 'NoneType' object has no attribute 'name'

	i.e. a hard 500 "Server Error" popup instead of a validation message
	(28 occurrences in the 5 days to 2026-07-22, ~20 distinct bogus
	codes, mostly KSA quotes).

	Patch: when the row's item_code does not exist, skip price-list
	application for that row (return an empty dict — the row is left
	untouched). The eventual SAVE still fails cleanly with frappe's own
	"Could not find Item ..." link validation, which is the message the
	user should see.
	"""
	import frappe
	import erpnext.stock.get_item_details as _gid

	_original = _gid.apply_price_list_on_item

	# NB: signature differs across erpnext point releases (some pass
	# doc=...) — forward everything verbatim.
	def patched_apply_price_list_on_item(args, *a, **kw):
		item_code = args.get("item_code") if hasattr(args, "get") else None
		if item_code and not frappe.db.exists("Item", item_code):
			return frappe._dict()
		return _original(args, *a, **kw)

	_gid.apply_price_list_on_item = patched_apply_price_list_on_item


try:
	_patch_apply_price_list_skips_unknown_items()
except Exception:
	pass

# NB: the ksa_compliance e-invoice reconciliation patch (INV-AT-26-00369)
# is applied LAZILY from avientek.events.sales_invoice_zatca on the first
# Sales Invoice validate — importing ksa_compliance here would be a
# circular import (ksa is still initializing while avientek loads).


def _patch_get_loyalty_programs_reserved_word_safe():
	"""Backtick the `to_date` identifier in ERPNext core's get_loyalty_programs.

	Sammish 2026-09-11: core erpnext.selling.doctype.customer.customer
	.get_loyalty_programs filters Loyalty Program with the raw key
	`ifnull(to_date, '2500-01-01')` — an UNQUOTED `to_date`. MariaDB 12.x
	reserves TO_DATE, so that identifier is a 1064 syntax error, which breaks
	Customer.set_loyalty_program() → EVERY Lead→Customer conversion (e.g.
	converting a Lead-based Quotation to a Sales Order:
	pymysql ProgrammingError 1064 near "'2500-01-01') >= ...").

	Fix: replace the function with a faithful copy that backticks the column
	(`ifnull(\\`to_date\\`, '2500-01-01')`) — a plain quoted identifier that
	parses on every MariaDB version. Behaviour is identical (NULL to_date is
	still treated as far-future); the customer_group / territory matching loop
	is unchanged and still calls the core get_nested_links. The internal call
	inside set_loyalty_program resolves the module global at call time, so
	patching the module attribute covers it too.

	Local dev bench runs MariaDB 12.3.2 (affected). Prod's older MariaDB is not
	yet affected, so this is a forward-safe no-op there until FC upgrades.
	Idempotent — replaces the function once at app load.
	"""
	import frappe  # __init__.py has no module-level `import frappe`
	try:
		import erpnext.selling.doctype.customer.customer as _cust
	except Exception:
		return
	# Idempotent: don't re-wrap if already patched.
	if getattr(_cust.get_loyalty_programs, "__name__", "") == "_patched_get_loyalty_programs":
		return
	from frappe.utils import today as _today

	@frappe.whitelist()
	def _patched_get_loyalty_programs(doc):
		lp_details = []
		loyalty_programs = frappe.get_all(
			"Loyalty Program",
			fields=["name", "customer_group", "customer_territory"],
			filters={
				"auto_opt_in": 1,
				"from_date": ["<=", _today()],
				"ifnull(`to_date`, '2500-01-01')": [">=", _today()],
			},
		)
		for lp in loyalty_programs:
			if (
				not lp.customer_group
				or doc.customer_group
				in _cust.get_nested_links(
					"Customer Group", lp.customer_group, doc.flags.ignore_permissions
				)
			) and (
				not lp.customer_territory
				or doc.territory
				in _cust.get_nested_links(
					"Territory", lp.customer_territory, doc.flags.ignore_permissions
				)
			):
				lp_details.append(lp.name)
		return lp_details

	_cust.get_loyalty_programs = _patched_get_loyalty_programs


try:
	_patch_get_loyalty_programs_reserved_word_safe()
except Exception:
	pass



def _patch_sales_order_delivery_date_optional():
	"""Make Sales Order Delivery Date optional (header and item lines).

	Sammish 2026-10-06 (#0560, Orders.Mea): the Orders team confirms delivery
	dates later, line by line. Core SalesOrder.validate_delivery_date throws
	"Please enter Delivery Date" for every Sales-type order with no date, and
	runs again in before_update_after_submit — so the date was effectively
	mandatory on save, submit and update. Both fields are already
	allow_on_submit in core.

	Replacement keeps core behaviour except:
	  - no date anywhere → allowed (no throw);
	  - blank item lines are filled from the header ONLY when no line has its
	    own date (header-only entry, as before). Once any line has a date,
	    other blank lines stay blank so they can be set later.
	Header stays = latest item date, and a set date before the order date is
	still rejected. Idempotent.
	"""
	try:
		from erpnext.selling.doctype.sales_order.sales_order import SalesOrder
	except Exception:
		return
	if getattr(SalesOrder.validate_delivery_date, "__name__", "") == "_optional_validate_delivery_date":
		return

	def _optional_validate_delivery_date(self):
		import frappe
		from frappe import _
		from frappe.utils import getdate

		if self.order_type != "Sales" or self.skip_delivery_note:
			return
		item_dates = [d.delivery_date for d in self.get("items") if d.delivery_date]
		if item_dates:
			self.delivery_date = max(getdate(d) for d in item_dates)
		elif self.delivery_date:
			for d in self.get("items"):
				d.delivery_date = self.delivery_date
		for d in self.get("items"):
			if d.delivery_date and getdate(self.transaction_date) > getdate(d.delivery_date):
				frappe.msgprint(
					_("Expected Delivery Date should be after Sales Order Date"),
					indicator="orange",
					title=_("Invalid Delivery Date"),
					raise_exception=True,
				)

	SalesOrder.validate_delivery_date = _optional_validate_delivery_date


try:
	_patch_sales_order_delivery_date_optional()
except Exception:
	pass


def _patch_quotation_expiry_skips_100():
	"""#0565 (Orders.Mea): ERPNext's daily set_expired_status marks every
	submitted Quotation past Valid Till with no Sales Order as "Expired".
	A 100%-probability quote is won and waiting for its order, so it must stay
	"Open" (the dispatch team filters on Open). Faithful copy of the core job
	with one extra condition: probabilities != '100%'. The scheduler resolves
	the dotted path at run time, so replacing the module attribute is enough.
	Idempotent."""
	try:
		import erpnext.selling.doctype.quotation.quotation as _q
	except Exception:
		return
	if getattr(_q.set_expired_status, "__name__", "") == "_set_expired_status_skip_100":
		return

	def _set_expired_status_skip_100():
		import frappe
		from frappe.utils import nowdate

		cond = (
			"`tabQuotation`.docstatus = 1 and `tabQuotation`.status NOT IN ('Expired', 'Lost') "
			"and `tabQuotation`.valid_till < %s "
			"and IFNULL(`tabQuotation`.probabilities, '') != '100%%'"
		)
		so_against_quo = """
			SELECT so.name FROM `tabSales Order` so, `tabSales Order Item` so_item
			WHERE so_item.docstatus = 1 and so.docstatus = 1
				and so_item.parent = so.name
				and so_item.prevdoc_docname = `tabQuotation`.name"""
		frappe.db.multisql(
			{
				"mariadb": f"""UPDATE `tabQuotation` SET `tabQuotation`.status = 'Expired' WHERE {cond} and not exists({so_against_quo})""",
				"postgres": f"""UPDATE `tabQuotation` SET status = 'Expired' FROM `tabSales Order`, `tabSales Order Item` WHERE {cond} and not exists({so_against_quo})""",
			},
			(nowdate()),
		)

	_q.set_expired_status = _set_expired_status_skip_100


try:
	_patch_quotation_expiry_skips_100()
except Exception:
	pass


def _patch_stock_reports_ignore_item_group_brand():
	"""#0578: Frappe's generate_report_result drops report rows whose Link
	columns fall outside the user's User Permissions (get_filtered_data). On
	stock reports, Item Group / Brand permissions must not hide stock — vp@
	(Item Group = ProAudio) saw no stock for other items. Company / Warehouse
	permissions still apply. Covers prepared reports too (same function runs
	in the background job). Idempotent."""
	import frappe.desk.query_report as qr

	if getattr(qr.generate_report_result, "__name__", "") == "_generate_report_result_stock_scope":
		return
	orig_generate = qr.generate_report_result
	orig_match_filters = qr.get_user_match_filters

	def _generate_report_result_stock_scope(report, *args, **kwargs):
		import frappe
		from avientek.api.report_permission_filter import is_stock_report

		previous = frappe.flags.get("avtk_stock_report")
		frappe.flags.avtk_stock_report = is_stock_report(report.name)
		try:
			return orig_generate(report, *args, **kwargs)
		finally:
			frappe.flags.avtk_stock_report = previous

	def _get_user_match_filters_stock_scope(doctypes, user):
		import frappe
		from avientek.api.report_permission_filter import STOCK_UNRESTRICTED_DOCTYPES

		if not frappe.flags.get("avtk_stock_report"):
			return orig_match_filters(doctypes, user)
		doctypes = {dt: v for dt, v in doctypes.items() if dt not in STOCK_UNRESTRICTED_DOCTYPES}
		out = {}
		for dt, filter_list in orig_match_filters(doctypes, user).items():
			# e.g. the Item column carries Item Group / Brand keys too
			cleaned = [{k: v for k, v in f.items() if k not in STOCK_UNRESTRICTED_DOCTYPES} for f in filter_list]
			if all(cleaned):
				out[dt] = cleaned
			# a filter set left empty means unrestricted for that doctype
		return out

	qr.generate_report_result = _generate_report_result_stock_scope
	qr.get_user_match_filters = _get_user_match_filters_stock_scope


try:
	_patch_stock_reports_ignore_item_group_brand()
except Exception:
	pass


def _patch_report_match_filters_skip_doctype():
	"""#0579 (accounts.ksa@, General Ledger): ERPNext changed the GL "Voucher
	Type" column to a Link to DocType (upstream cf0aa72ca, 2026-10-15).
	Frappe's report runner then builds User Permission match filters for
	DocType, and build_match_conditions throws "No permission to read DocType"
	for every user who can't read DocType — the report failed for all of them.
	DocType records carry no User Permissions, so the column never restricts
	rows: leave it out. Wraps whatever is installed (the stock-report scope
	patch above). Idempotent."""
	import frappe.desk.query_report as qr

	if getattr(qr.get_user_match_filters, "__name__", "") == "_get_user_match_filters_skip_doctype":
		return
	inner = qr.get_user_match_filters

	def _get_user_match_filters_skip_doctype(doctypes, user):
		if "DocType" in doctypes:
			doctypes = {dt: v for dt, v in doctypes.items() if dt != "DocType"}
		return inner(doctypes, user)

	qr.get_user_match_filters = _get_user_match_filters_skip_doctype


try:
	_patch_report_match_filters_skip_doctype()
except Exception:
	pass


def _patch_supplier_keeps_existing_group():
	"""#0598 (Orders.Mea 2026-11-17): ERPNext 15.125 (upstream fa76a05a9f)
	refuses a Supplier whose Supplier Group is a group node ("Cannot select a
	Group type Supplier Group"). On this site every Supplier Group was a group
	node, so no supplier could be saved; the leaf groups were corrected on the
	site, but 151 suppliers still sit on the root "All Supplier Groups".

	An existing supplier keeps the group it already has — only setting or
	changing the group goes through core's leaf check. Wraps whatever is
	installed; a no-op on ERPNext versions without the check. Idempotent."""
	try:
		from erpnext.buying.doctype.supplier.supplier import Supplier
	except Exception:
		return
	inner = getattr(Supplier, "validate_supplier_group", None)
	if inner is None or getattr(inner, "__name__", "") == "_validate_supplier_group_keep_existing":
		return

	def _validate_supplier_group_keep_existing(self):
		if not self.is_new() and not self.has_value_changed("supplier_group"):
			return
		return inner(self)

	Supplier.validate_supplier_group = _validate_supplier_group_keep_existing


try:
	_patch_supplier_keeps_existing_group()
except Exception:
	pass


def _patch_e_waybill_check_without_company_gstin():
	"""#0651: Delivery Notes and Sales Invoices of non-Indian companies must open.

	India Compliance 15.35 stopped skipping documents where both GSTINs are
	blank in is_e_waybill_applicable, and then reads the state code from
	company_gstin. For an Overseas customer of a company without a GSTIN,
	opening the document failed with "'NoneType' object is not subscriptable".
	An e-Waybill needs a company GSTIN, so without one it is not applicable.
	"""
	from india_compliance.gst_india.overrides import delivery_note, sales_invoice

	original = sales_invoice.is_e_waybill_applicable
	if getattr(original, "_avientek_gstin_guard", False):
		return

	def is_e_waybill_applicable(doc, gst_settings=None):
		if not doc.get("company_gstin"):
			return False
		return original(doc, gst_settings)

	is_e_waybill_applicable._avientek_gstin_guard = True
	sales_invoice.is_e_waybill_applicable = is_e_waybill_applicable
	# delivery_note.py imports the function by name
	delivery_note.is_e_waybill_applicable = is_e_waybill_applicable


try:
	_patch_e_waybill_check_without_company_gstin()
except Exception:
	# india_compliance not installed
	pass
