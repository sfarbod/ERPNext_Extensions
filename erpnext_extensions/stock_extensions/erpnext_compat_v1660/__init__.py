# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Temporary ERPNext 16.60.x compatibility fixes (extension-only).

TEMPORARY ERPNext COMPATIBILITY FIXES
=====================================

These modules temporarily backport official manufacturing fixes that are
merged on ``version-16-hotfix`` but not yet present in installed ERPNext
16.60.0. They must be removed once the installed ERPNext release includes
the official fixes and regression tests confirm equivalent behaviour.

| Issue   | Upstream PR | Extension module                         | Obsolete when |
|---------|-------------|------------------------------------------|---------------|
| #70027  | #70192 (+ #67807 component-wise rewrite) | ``process_loss_qty`` | Capability detection skips both wrappers when Core component-wise already calls ``_get_operation_cost_and_qty`` **and** that helper subtracts Job Card ``process_loss_qty`` (true on ERPNext 16.62.0–16.64.0; costing bodies identical) |
| #69519  | #69885      | ``zero_hour_rate``                       | Capability detection skips both wrappers when Core ``WorkOrder.get_job_card_operating_costs`` already contains the ``legacy_rate`` Case (true on ERPNext 16.62.0–16.64.0) |

Registration
------------
``apply_all()`` is invoked from
``erpnext_extensions.iran_accounting.integration.monkey_patches``
(idempotent, alongside the permanent #68700 corrective-cost patch).

Do not mix permanent business logic into these modules.
"""

from __future__ import annotations

from erpnext_extensions.stock_extensions.erpnext_compat_v1660.process_loss_qty import (
	apply_patch as apply_process_loss_qty_patch,
)
from erpnext_extensions.stock_extensions.erpnext_compat_v1660.zero_hour_rate import (
	apply_patch as apply_zero_hour_rate_patch,
)


def apply_all() -> None:
	"""Idempotently install every temporary 16.60 manufacturing compat patch."""
	apply_process_loss_qty_patch()
	apply_zero_hour_rate_patch()
