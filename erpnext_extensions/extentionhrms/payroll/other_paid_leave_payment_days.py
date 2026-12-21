# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Payment-day adjustment for other paid leave.

``custom_other_paid_leave_days`` reduces payable days independently of
``leave_without_pay``. It must never be added to or converted into LWP.
"""

from __future__ import annotations


def _as_float(value) -> float:
	if value is None or value == "":
		return 0.0
	return float(value)


def payment_days_after_other_paid_leave(payment_days, other_paid_leave_days) -> float:
	"""Subtract other paid leave days from an already computed payment_days.

	``None`` / empty other-paid-leave is treated as zero. Result is never negative.
	"""
	return max(0.0, _as_float(payment_days) - _as_float(other_paid_leave_days))
