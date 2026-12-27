# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Adapt two JobCard methods to rework and disassembly cards. Every other card runs core's own code.

``set_required_items`` fills a card with its share of the Work Order's materials and drops rows that were
not transferred yet. Core calls it when For Quantity changes: on save through ``reset_required_items``
and from the form through the whitelisted ``get_required_items``. A linked corrective or disassembly card
lists its own materials, so both would replace them. Wrapping the method both paths share covers them.

``get_previous_operations`` feeds the sequence check and the form's completable quantity. Correcting its
result is enough for both, so ``sequence_id`` never has to be blanked and restored around core's check.
"""

from __future__ import annotations

from functools import wraps

from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import is_linked_corrective
from erpnext_extensions.manufacturing_extension.registry import is_enabled

_WRAPPED = "_mfg_rework_wrapped"


def apply_patch() -> None:
	"""Idempotent. Each call reads the feature switches, so turning a feature off needs no restart."""
	from erpnext.manufacturing.doctype.job_card.job_card import JobCard

	for name, wrap in (
		("set_required_items", _wrap_set_required_items),
		("get_previous_operations", _wrap_get_previous_operations),
	):
		current = getattr(JobCard, name)
		if not getattr(current, _WRAPPED, False):
			wrapper = wraps(current)(wrap(current))
			setattr(wrapper, _WRAPPED, True)
			setattr(JobCard, name, wrapper)


def _wrap_set_required_items(original):
	def set_required_items(self):
		feature = own_materials_feature(self)
		if not feature or not is_enabled(feature):
			return original(self)
		if feature == "corrective":
			align_main_input(self)

	return set_required_items


def _wrap_get_previous_operations(original):
	def get_previous_operations(self):
		operations = original(self)
		if (
			operations
			and cint(self.track_semi_finished_goods)
			and not cint(self.is_corrective_job_card)
			and is_enabled("corrective")
		):
			from erpnext_extensions.manufacturing_extension.corrective.previous_operations import (
				add_rework_output,
			)

			add_rework_output(self, operations)
		return operations

	return get_previous_operations


def own_materials_feature(card) -> str | None:
	"""Feature that owns the card's material list, or None when core does."""
	if not is_linked_corrective(card):
		return None
	return "disassembly" if cint(card.get("custom_disassembly_job_card")) else "corrective"


def align_main_input(card) -> None:
	"""The reworked item's Required Qty always equals For Quantity; helper materials stay as entered."""
	from erpnext_extensions.manufacturing_extension.corrective.cards import operation_outputs

	if not card.items or not card.work_order:
		return
	outputs = operation_outputs(card.work_order)
	rows = [row for row in card.items if row.item_code in outputs]
	if len(rows) == 1:
		rows[0].required_qty = flt(card.for_quantity)
