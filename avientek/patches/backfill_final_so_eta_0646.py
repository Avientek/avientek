"""#0646 backfill: give the customer's final Sales Order the ETA its supplier
PO line already has.

Before #0646, "Set SO ETA" stopped at the first inter-company PO, so the
customer's Sales Order line (and any further inter-company hop) never got the
ETA. Agreed scope (Sammish, 2026-12-19): fill only lines whose ETA Date is
BLANK, on open orders. A date the local team typed (e.g. "ETA KSA 17
December") is never overwritten.

Chain: supplier PO line -> SO line -> its inter-company PO line (already has
the ETA) -> that line's SO line (filled here) -> ... further hops the same way.
"""

import json

import frappe

from avientek.events.purchase_order import append_to_eta_list, set_history

_MAX_HOPS = 6
_CLOSED_SO_STATUSES = ("Closed", "Completed", "On Hold", "Cancelled")


def _fill(doctype, row_name, note, eta_date, current):
	values = {"eta": eta_date}
	if note and not current.avientek_eta:
		values["avientek_eta"] = note
	history = append_to_eta_list(values.get("avientek_eta") or current.avientek_eta, current.eta_history, eta_date)
	values["eta_history"] = json.dumps(history)
	values["eta_history_text"] = set_history(history)
	frappe.db.set_value(doctype, row_name, values, update_modified=False)


def _so_line_open(so_line):
	parent = frappe.db.get_value("Sales Order", so_line.parent, ["docstatus", "status"], as_dict=True)
	return (
		parent
		and parent.docstatus == 1
		and parent.status not in _CLOSED_SO_STATUSES
		and (so_line.delivered_qty or 0) < (so_line.qty or 0)
	)


def execute():
	# Supplier POs first so the supplier's date is the one carried forward.
	starts = frappe.db.sql(
		"""SELECT poi.name, poi.eta, poi.avientek_eta, poi.sales_order_item
		   FROM `tabPurchase Order Item` poi
		   JOIN `tabPurchase Order` po ON po.name = poi.parent
		   WHERE poi.docstatus = 1 AND poi.eta IS NOT NULL
		     AND IFNULL(poi.sales_order_item, '') != ''
		   ORDER BY IFNULL(po.is_internal_supplier, 0), poi.creation""",
		as_dict=True,
	)

	filled_so, filled_po = 0, 0
	for start in starts:
		first_so = frappe.db.get_value("Sales Order Item", start.sales_order_item, "purchase_order_item")
		if not first_so:
			continue
		# The first inter-company PO line was already updated by the old code;
		# continue from it.
		visited = {start.name, start.sales_order_item}
		po_item = first_so
		for _ in range(_MAX_HOPS):
			if not po_item or po_item in visited:
				break
			visited.add(po_item)
			so_item = frappe.db.get_value("Purchase Order Item", po_item, "sales_order_item")
			if not so_item or so_item in visited:
				break
			visited.add(so_item)

			so_line = frappe.db.get_value(
				"Sales Order Item", so_item,
				["parent", "eta", "avientek_eta", "eta_history", "qty", "delivered_qty", "purchase_order_item"],
				as_dict=True,
			)
			if not so_line:
				break
			if not so_line.eta and _so_line_open(so_line):
				_fill("Sales Order Item", so_item, start.avientek_eta, start.eta, so_line)
				filled_so += 1

			next_po = so_line.purchase_order_item
			if not next_po or next_po in visited:
				break
			po_line = frappe.db.get_value(
				"Purchase Order Item", next_po,
				["parent", "docstatus", "eta", "avientek_eta", "eta_history"], as_dict=True,
			)
			if not po_line or po_line.docstatus != 1:
				break
			if not po_line.eta:
				_fill("Purchase Order Item", next_po, start.avientek_eta, start.eta, po_line)
				filled_po += 1
			po_item = next_po

	print(f"[#0646] final Sales Order ETA filled on {filled_so} SO lines and {filled_po} PO lines")
