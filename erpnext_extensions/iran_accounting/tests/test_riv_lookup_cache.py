# Copyright (c) 2026, ERPNext Extensions contributors
"""RIV-only cached reads: on during a repost, plain reads everywhere else."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from erpnext_extensions.iran_accounting import scrap_costing
from erpnext_extensions.iran_accounting.domain import riv_lookup_cache


def _frappe(**flags):
	return SimpleNamespace(flags=flags)


class TestRivLookupCache(unittest.TestCase):
	def test_only_active_during_repost(self):
		for flags, expected in (
			({"through_repost_item_valuation": True}, {"cache": True}),
			({"through_repost_item_valuation": False}, {}),
			({"through_repost_item_valuation": None}, {}),
			({}, {}),
		):
			with patch.object(riv_lookup_cache, "frappe", _frappe(**flags)):
				self.assertEqual(riv_lookup_cache.riv_read_cache(), expected)

	def test_unbound_site_context_is_plain_read(self):
		flags = MagicMock()
		flags.get.side_effect = RuntimeError("object is not bound")
		with patch.object(riv_lookup_cache, "frappe", SimpleNamespace(flags=flags)):
			self.assertEqual(riv_lookup_cache.riv_read_cache(), {})

	def test_item_main_code_requests_cache_only_in_repost(self):
		for through_riv, kwargs in ((True, {"cache": True}), (False, {})):
			db = MagicMock()
			db.get_value.return_value = "MAIN"
			with (
				patch.object(riv_lookup_cache, "frappe", _frappe(through_repost_item_valuation=through_riv)),
				patch.object(scrap_costing, "frappe", SimpleNamespace(db=db)),
			):
				self.assertEqual(scrap_costing._item_main_code("ITEM"), "MAIN")
			db.get_value.assert_called_once_with("Item", "ITEM", "custom_main_item_code", **kwargs)
