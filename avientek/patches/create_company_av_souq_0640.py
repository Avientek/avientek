"""#0640 (Jithin): add the group company AV SOUQ ELECTRONICS TRADING FZCO.

Set up like Avientek FZCO (same country, free-zone VAT, same group chart):
1. Company AVSQ under Avientek Group: chart of accounts, departments,
   warehouses and cost centres come from ERPNext; default accounts are
   copied from Avientek FZCO.
2. Sales / Purchase / Item tax templates copied from Avientek FZCO.
3. Document Naming Rules: FZCO's current rules copied with "AVSQ" in
   place of "FZCO" (PRF: AVSQ-), plus a Proforma Invoice rule.
4. Intercompany: internal Customer INT-C008 and Supplier INT-S006 for
   AVSQ, allowed with every group company, USD receivable / payable
   accounts per company; AVSQ added to the existing internal parties.

Every step is idempotent and checks for existing records, so a re-run
changes nothing.
"""

import frappe

COMPANY = "AV SOUQ ELECTRONICS TRADING FZCO"
ABBR = "AVSQ"
TEMPLATE = "Avientek FZCO"
TEMPLATE_ABBR = "A"
INT_CUSTOMER = "INT-C008"
INT_SUPPLIER = "INT-S006"
INT_CUSTOMER_TEMPLATE = "INT-C002"  # Avientek FZCO as internal customer
INT_SUPPLIER_TEMPLATE = "INT-S004"  # Avientek FZCO as internal supplier
RECEIVABLE_USD = "1-03-04-05-02 - Trade Receivables USD"
PAYABLE_USD = "2-05-03-02-02 - Trade Payable USD"
DEFAULT_RECEIVABLE = f"1-03-04-05-04 - Trade Receivables AED - {ABBR}"
DEFAULT_PAYABLE = f"2-05-03-02-01 - Trade Payable - {ABBR}"

_COMPANY_ACCOUNT_FIELDS = (
	"default_cash_account", "default_receivable_account", "default_payable_account",
	"default_expense_account", "default_income_account", "round_off_account",
	"write_off_account", "exchange_gain_loss_account", "default_inventory_account",
	"stock_adjustment_account", "stock_received_but_not_billed",
	"expenses_included_in_valuation", "depreciation_expense_account",
	"expenses_included_in_asset_valuation", "disposal_account",
	"asset_received_but_not_billed", "default_payroll_payable_account",
	"unrealized_exchange_gain_loss_account", "accumulated_depreciation_account",
	"default_discount_account", "default_deferred_revenue_account",
	"default_deferred_expense_account", "default_advance_received_account",
	"default_advance_paid_account", "round_off_for_opening",
	"unrealized_profit_loss_account", "default_provisional_account",
)
_COMPANY_COST_CENTER_FIELDS = ("cost_center", "round_off_cost_center", "depreciation_cost_center")


def execute():
	if not frappe.db.exists("Company", TEMPLATE):
		return  # fresh install (CI): the group companies do not exist
	_create_company()
	_align_accounts_with_template()
	_ensure_trade_receivable_aed()
	_set_company_defaults()
	_copy_tax_templates()
	_copy_naming_rules()
	_create_internal_parties()
	_allow_on_existing_internal_parties()
	frappe.db.commit()


def _map(name):
	"""'X - A' (Avientek FZCO) -> 'X - AVSQ' if that record exists."""
	if not name:
		return None
	suffix = f" - {TEMPLATE_ABBR}"
	if not name.endswith(suffix):
		return None
	return name[: -len(suffix)] + f" - {ABBR}"


def _create_company():
	if frappe.db.exists("Company", COMPANY):
		return
	tpl = frappe.get_doc("Company", TEMPLATE)
	company = frappe.get_doc({
		"doctype": "Company",
		"company_name": COMPANY,
		"abbr": ABBR,
		"default_currency": "AED",
		"country": "United Arab Emirates",
		"parent_company": "Avientek Group",
		"create_chart_of_accounts_based_on": "Existing Company",
		"existing_company": "Avientek Group",
		"tax_id": "100560254300003",
		"tl_no": "DMCC-747592",
		"tl_exp": "2026-12-25",
		"date_of_establishment": "2019-12-26",
		"date_of_incorporation": "2019-12-26",
		"phone_no": "+971 55 777 7329",
		"default_holiday_list": tpl.default_holiday_list,
		"default_buying_terms": tpl.default_buying_terms,
		"enable_perpetual_inventory": tpl.enable_perpetual_inventory,
		"reconciliation_takes_effect_on": tpl.reconciliation_takes_effect_on,
		"exception_budget_approver_role": tpl.exception_budget_approver_role,
		"gst_category": tpl.get("gst_category"),
	})
	# The sales-return warehouse is mandatory but cannot exist before the
	# company does; _set_company_defaults() fills it right after.
	company.flags.ignore_mandatory = True
	company.insert(ignore_permissions=True)


def _align_accounts_with_template():
	"""The group chart has some accounts without currency / type (e.g. the
	USD trade receivable is AED with no type). Avientek FZCO has them fixed,
	so give AVSQ's leaf accounts the same currency and type. Only while
	AVSQ has no ledger entries."""
	if frappe.db.exists("GL Entry", {"company": COMPANY}):
		return
	tpl = {
		r.name[: -len(f" - {TEMPLATE_ABBR}")]: r
		for r in frappe.get_all(
			"Account",
			filters={"company": TEMPLATE, "is_group": 0},
			fields=["name", "account_currency", "account_type"],
		)
	}
	for acc in frappe.get_all(
		"Account",
		filters={"company": COMPANY, "is_group": 0},
		fields=["name", "account_currency", "account_type"],
	):
		src = tpl.get(acc.name[: -len(f" - {ABBR}")])
		if not src:
			continue
		update = {}
		if src.account_currency and src.account_currency != acc.account_currency:
			update["account_currency"] = src.account_currency
		if (src.account_type or "") != (acc.account_type or ""):
			update["account_type"] = src.account_type or ""
		if update:
			frappe.db.set_value("Account", acc.name, update, update_modified=False)


def _ensure_trade_receivable_aed():
	"""Avientek FZCO and L.L.C post AED receivables to 1-03-04-05-04 (the
	group chart only has the old 1-03-04-05-01 copy). Same account here."""
	if frappe.db.exists("Account", DEFAULT_RECEIVABLE):
		return
	parent = f"1-03-04-05 - Trade Receivables - {ABBR}"
	if not frappe.db.exists("Account", parent):
		return
	frappe.get_doc({
		"doctype": "Account",
		"company": COMPANY,
		"account_name": "Trade Receivables AED",
		"account_number": "1-03-04-05-04",
		"parent_account": parent,
		"account_type": "Receivable",
		"account_currency": "AED",
		"root_type": "Asset",
		"report_type": "Balance Sheet",
	}).insert(ignore_permissions=True)


def _set_company_defaults():
	tpl = frappe.get_doc("Company", TEMPLATE)
	company = frappe.get_doc("Company", COMPANY)
	changed = False
	# ERPNext picks the first Receivable / Payable account of the copied
	# chart (Share Capital Receivable, Due to Related Parties USD). Use the
	# trade accounts the operating companies use, while nothing is posted.
	if not frappe.db.exists("GL Entry", {"company": COMPANY}):
		for field, acc in (
			("default_receivable_account", DEFAULT_RECEIVABLE),
			("default_payable_account", DEFAULT_PAYABLE),
		):
			if frappe.db.exists("Account", acc) and company.get(field) != acc:
				company.set(field, acc)
				changed = True
	for field in _COMPANY_ACCOUNT_FIELDS:
		if not company.meta.has_field(field) or company.get(field):
			continue
		target = _map(tpl.get(field))
		if target and frappe.db.exists("Account", target):
			company.set(field, target)
			changed = True
	for field in _COMPANY_COST_CENTER_FIELDS:
		if company.meta.has_field(field) and not company.get(field):
			target = _map(tpl.get(field))
			if target and frappe.db.exists("Cost Center", target):
				company.set(field, target)
				changed = True
	for field in ("default_in_transit_warehouse", "default_warehouse_for_sales_return"):
		if company.meta.has_field(field) and not company.get(field):
			target = _map(tpl.get(field))
			if target and frappe.db.exists("Warehouse", target):
				company.set(field, target)
				changed = True
	if changed:
		company.save(ignore_permissions=True)


def _copy_tax_templates():
	for doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
		for name in frappe.get_all(doctype, filters={"company": TEMPLATE}, pluck="name"):
			src = frappe.get_doc(doctype, name)
			if frappe.db.exists(doctype, {"company": COMPANY, "title": src.title}):
				continue
			new = frappe.copy_doc(src)
			new.company = COMPANY
			new.is_default = src.is_default
			ok = True
			for row in new.taxes:
				row.account_head = _map(row.account_head)
				row.cost_center = _map(row.cost_center) if row.cost_center else None
				if not row.account_head or not frappe.db.exists("Account", row.account_head):
					ok = False
			if new.get("tax_category") is None:
				new.tax_category = src.tax_category
			if ok:
				new.insert(ignore_permissions=True)

	for name in frappe.get_all("Item Tax Template", filters={"company": TEMPLATE}, pluck="name"):
		src = frappe.get_doc("Item Tax Template", name)
		if frappe.db.exists("Item Tax Template", {"company": COMPANY, "title": src.title}):
			continue
		new = frappe.copy_doc(src)
		new.company = COMPANY
		rows = []
		for row in new.taxes:
			acc = _map(row.tax_type)
			if acc and frappe.db.exists("Account", acc):
				row.tax_type = acc
				rows.append(row)
		new.set("taxes", rows)
		# Copied as stored on Avientek FZCO. India Compliance rejects a
		# "Taxable" template at 0% GST (UAE Zero / Exempted / Excise rows
		# carry that default); GST fields do nothing for a UAE company.
		new.flags.ignore_validate = True
		new.insert(ignore_permissions=True)


def _copy_naming_rules():
	rules = frappe.get_all(
		"Document Naming Rule",
		filters={"disabled": 0},
		fields=["name", "document_type", "prefix"],
	)
	for r in rules:
		conds = frappe.get_all(
			"Document Naming Rule Condition",
			filters={"parent": r.name},
			fields=["field", "condition", "value"],
			order_by="idx",
		)
		if not any(c.field == "company" and c.value == TEMPLATE for c in conds):
			continue
		if any(c.field == "previous_year" and str(c.value) == "1" for c in conds):
			continue  # 2025 back-dating rules: not needed for a new company
		if r.prefix.startswith("AVFZC"):
			prefix = "AVSQ-"
		elif "FZCO" in r.prefix:
			prefix = r.prefix.replace("FZCO", ABBR)
		else:
			continue
		_ensure_rule(r.document_type, prefix, conds, src=r.name)

	# Proforma Invoice has no Avientek FZCO rule; follow the other companies.
	_ensure_rule(
		"Avientek Proforma Invoice",
		f"PI-{ABBR}-.YY.-",
		[frappe._dict(field="company", condition="=", value=TEMPLATE)],
	)


def _ensure_rule(document_type, prefix, conds, src=None):
	if not frappe.db.exists("DocType", document_type):
		return
	if frappe.db.exists("Document Naming Rule", {"document_type": document_type, "prefix": prefix}):
		return
	base = frappe.get_doc("Document Naming Rule", src) if src else None
	rule = frappe.get_doc({
		"doctype": "Document Naming Rule",
		"document_type": document_type,
		"prefix": prefix,
		"prefix_digits": base.prefix_digits if base else 5,
		"priority": base.priority if base else 0,
		"conditions": [
			{
				"field": c.field,
				"condition": c.condition,
				"value": COMPANY if (c.field == "company" and c.value == TEMPLATE) else c.value,
			}
			for c in conds
		],
	})
	rule.insert(ignore_permissions=True)


def _group_companies():
	return [
		c for c in frappe.get_all("Company", filters={"is_group": 0}, pluck="name")
		if c != COMPANY
	]


def _party_account(base, company):
	"""The company's USD trade account, only if it is typed as Receivable /
	Payable (not every company's copy is; those fall back to the company
	default account)."""
	abbr = frappe.get_cached_value("Company", company, "abbr")
	acc = f"{base} - {abbr}"
	wanted = "Receivable" if base == RECEIVABLE_USD else "Payable"
	if frappe.db.get_value("Account", acc, "account_type") == wanted:
		return acc
	return None


def _create_internal_parties():
	partners = _group_companies()

	if not frappe.db.exists("Customer", INT_CUSTOMER):
		tpl = frappe.get_doc("Customer", INT_CUSTOMER_TEMPLATE)
		cust = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": COMPANY,
			"customer_type": tpl.customer_type,
			"customer_group": tpl.customer_group,
			"territory": tpl.territory,
			"default_currency": "USD",
			"is_internal_customer": 1,
			"represents_company": COMPANY,
			"tax_id": "100560254300003",
			"companies": [{"company": c} for c in partners],
			"accounts": [
				{"company": c, "account": _party_account(RECEIVABLE_USD, c)}
				for c in partners if _party_account(RECEIVABLE_USD, c)
			],
		})
		cust.insert(ignore_permissions=True, set_name=INT_CUSTOMER)

	if not frappe.db.exists("Supplier", INT_SUPPLIER):
		tpl = frappe.get_doc("Supplier", INT_SUPPLIER_TEMPLATE)
		supp = frappe.get_doc({
			"doctype": "Supplier",
			"supplier_name": COMPANY,
			"supplier_type": tpl.supplier_type,
			# INT-S004 still sits in "All Supplier Groups" (a group, no longer
			# allowed since #0598); the other internal suppliers use this leaf.
			"supplier_group": "Trade Supplier",
			"country": "United Arab Emirates",
			"default_currency": "USD",
			"is_internal_supplier": 1,
			"represents_company": COMPANY,
			"tax_id": "100560254300003",
			"companies": [{"company": c} for c in partners],
			"accounts": [
				{"company": c, "account": _party_account(PAYABLE_USD, c)}
				for c in partners if _party_account(PAYABLE_USD, c)
			],
		})
		supp.insert(ignore_permissions=True, set_name=INT_SUPPLIER)


def _allow_on_existing_internal_parties():
	"""Let AVSQ trade with every existing group company: add AVSQ to the
	Allowed To Transact With list (and its USD account) of each internal
	customer / supplier. Direct child inserts, so a stale field on an old
	party record cannot block it."""
	for doctype, flag, base in (
		("Customer", "is_internal_customer", RECEIVABLE_USD),
		("Supplier", "is_internal_supplier", PAYABLE_USD),
	):
		account = _party_account(base, COMPANY)
		for party in frappe.get_all(doctype, filters={flag: 1, "disabled": 0}, pluck="name"):
			if frappe.db.get_value(doctype, party, "represents_company") == COMPANY:
				continue
			doc = frappe.get_doc(doctype, party)
			if not any(r.company == COMPANY for r in doc.get("companies") or []):
				doc.append("companies", {"company": COMPANY}).db_insert()
			if account and not any(r.company == COMPANY for r in doc.get("accounts") or []):
				doc.append("accounts", {"company": COMPANY, "account": account}).db_insert()
