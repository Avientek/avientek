"""#0611: fill End User / Project Name on existing Sales Orders from the
Quotation they were made from, so reprinting an older order shows them.
Only blank values are filled; the order's modified date is left alone.
Idempotent."""
import frappe


def execute():
	from avientek.migrate import _create_so_end_user_project_fields

	_create_so_end_user_project_fields()
	frappe.db.sql(
		"""
		UPDATE `tabSales Order` so
		JOIN (
			SELECT soi.parent so_name, MIN(soi.prevdoc_docname) qn
			FROM `tabSales Order Item` soi
			WHERE IFNULL(soi.prevdoc_docname, '') != ''
			GROUP BY soi.parent
		) l ON l.so_name = so.name
		JOIN `tabQuotation` q ON q.name = l.qn
		SET so.custom_end_user = IF(IFNULL(so.custom_end_user, '') = '', q.custom_end_user, so.custom_end_user),
		    so.project_name = IF(IFNULL(so.project_name, '') = '', q.project_name, so.project_name)
		WHERE (IFNULL(so.custom_end_user, '') = '' AND IFNULL(q.custom_end_user, '') != '')
		   OR (IFNULL(so.project_name, '') = '' AND IFNULL(q.project_name, '') != '')
		"""
	)
