# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""ERPNext 16.64.2 manufacturing capability checks.

The 16.60.x manufacturing backport wrappers were removed. ERPNext 16.64.2
Core already contains the official process-loss and zero-hour fixes.
``apply_all()`` records that Core capability and does not install wrappers.


| Issue   | Upstream PR | Extension module                         | Obsolete when |
|---------|-------------|------------------------------------------|---------------|
| #70027  | #70192 (+ #67807 component-wise rewrite) | ``process_loss_qty`` | Capability detection skips both wrappers when Core component-wise already calls ``_get_operation_cost_and_qty`` **and** that helper subtracts Job Card ``process_loss_qty`` (true on ERPNext 16.62.0–16.64.2; costing bodies identical) |
| #69519  | #69885      | ``zero_hour_rate``                       | Capability detection skips both wrappers when Core ``WorkOrder.get_job_card_operating_costs`` already contains the ``legacy_rate`` Case (true on ERPNext 16.62.0–16.64.2) |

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
	"""Record 16.64.2 Core manufacturing capability. Do not install 16.60 wrappers."""
	apply_process_loss_qty_patch()
	apply_zero_hour_rate_patch()
