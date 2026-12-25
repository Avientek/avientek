from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from avientek.stock import batch_negative_guard as guard


class TestBatchOverlappingSubmit(FrappeTestCase):
	"""BN20904: two documents submitted at the same moment took the same unit."""

	def _run(self, seen, latest, locked, qty=-1, doctype="Stock Entry", **doc):
		used = [frappe._dict(item_code="I", warehouse="W", batch_no="B", qty=qty)]

		def balance(item_code, warehouse, batch_no, exclude_voucher=None, db=None, lock=False):
			return locked if lock else latest if db else seen

		connection = MagicMock()
		with (
			patch.object(guard, "_get_submitted_outward_batches", return_value=used),
			patch.object(guard, "_open_second_connection", return_value=connection) as opened,
			patch.object(guard, "_get_current_batch_balance", side_effect=balance),
		):
			try:
				guard.check_batches_after_overlapping_submit(frappe._dict(doctype=doctype, name="X", **doc))
			finally:
				if opened.called:
					connection.close.assert_called_once()
			return opened.called

	def test_blocks_when_another_document_took_the_stock(self):
		self.assertRaises(frappe.ValidationError, self._run, seen=1, latest=0, locked=-1)

	def test_allows_overlap_with_enough_stock(self):
		self._run(seen=5, latest=4, locked=3)

	def test_allows_stock_received_in_the_same_transaction(self):
		self._run(seen=2, latest=0, locked=0, qty=-2)

	def test_leaves_older_negatives_alone(self):
		self._run(seen=-1, latest=-1, locked=-2)

	def test_skips_invoice_without_stock_update(self):
		self.assertFalse(self._run(seen=1, latest=0, locked=-1, doctype="Sales Invoice", update_stock=0))
