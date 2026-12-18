"""#0641: show the filter row under the item table headings on every document.

Frappe only shows a child table's filter row once the table has at least
`rows_threshold_for_grid_search` rows (default 20; Sales Order / Quotation
were set to 10). Most documents have fewer lines, so users lost the filter.
Set the threshold to 1 on the main transaction item tables.
"""

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

THRESHOLD = 1
ITEM_TABLES = (
	"Quotation Item",
	"Sales Order Item",
	"Delivery Note Item",
	"Sales Invoice Item",
	"Material Request Item",
	"Supplier Quotation Item",
	"Purchase Order Item",
	"Purchase Receipt Item",
	"Purchase Invoice Item",
	"Stock Entry Detail",
)


def execute():
	for doctype in ITEM_TABLES:
		if not frappe.db.exists("DocType", doctype):
			continue
		make_property_setter(
			doctype,
			None,
			"rows_threshold_for_grid_search",
			THRESHOLD,
			"Int",
			for_doctype=True,
			validate_fields_for_doctype=False,
		)
		frappe.clear_cache(doctype=doctype)
