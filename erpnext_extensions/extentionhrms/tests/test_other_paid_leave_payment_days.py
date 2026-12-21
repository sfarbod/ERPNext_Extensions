# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Unit tests: other paid leave reduces payment_days without touching LWP.

Plain pytest (no Frappe)::

    pytest erpnext_extensions/extentionhrms/tests/test_other_paid_leave_payment_days.py
"""

from __future__ import annotations

from erpnext_extensions.extentionhrms.payroll.other_paid_leave_payment_days import (
	payment_days_after_other_paid_leave,
)
from erpnext_extensions.extentionhrms.payroll.salary_slip_relieving import (
	SalarySlipExclusiveRelieving,
)


def standard_payment_days(total_working_days, leave_without_pay=0, absent_days=0):
	return max(0.0, float(total_working_days) - float(leave_without_pay) - float(absent_days))


class TestPaymentDaysAfterOtherPaidLeave:
	def test_no_other_paid_leave_keeps_standard(self):
		standard = standard_payment_days(30, leave_without_pay=2, absent_days=1)
		assert payment_days_after_other_paid_leave(standard, 0) == standard
		assert standard == 27

	def test_other_paid_leave_two_days(self):
		standard = standard_payment_days(30)
		assert payment_days_after_other_paid_leave(standard, 2) == 28

	def test_other_paid_leave_zero_unchanged(self):
		assert payment_days_after_other_paid_leave(26, 0) == 26

	def test_other_paid_leave_none_unchanged(self):
		assert payment_days_after_other_paid_leave(26, None) == 26
		assert payment_days_after_other_paid_leave(26, "") == 26

	def test_other_paid_leave_exceeds_remaining_days(self):
		assert payment_days_after_other_paid_leave(5, 9) == 0
		assert payment_days_after_other_paid_leave(0, 3) == 0

	def test_lwp_and_other_paid_leave_both_deducted(self):
		# LWP is already removed from ``standard``; other paid leave is independent.
		standard = standard_payment_days(30, leave_without_pay=3, absent_days=1)
		assert standard == 26
		assert payment_days_after_other_paid_leave(standard, 2) == 24

	def test_leave_without_pay_value_is_not_an_output(self):
		lwp = 4.0
		payment_days_after_other_paid_leave(20, 3)
		assert lwp == 4.0


class TestSalarySlipMixinDoesNotTouchLwp:
	def test_mixin_subtracts_other_paid_leave_and_keeps_lwp(self):
		class Parent:
			def get_working_days_details(self, lwp=None, for_preview=0, lwp_days_corrected=None):
				self.payment_days = 27.5
				self.leave_without_pay = 2.5

		class Combined(SalarySlipExclusiveRelieving, Parent):
			def get(self, fieldname, default=None):
				return getattr(self, fieldname, default)

		doc = Combined()
		doc.custom_other_paid_leave_days = 4
		doc.leave_without_pay = 2.5
		doc.payment_days = 30
		doc.get_working_days_details()
		assert doc.leave_without_pay == 2.5
		assert doc.payment_days == 23.5

	def test_mixin_none_other_paid_leave_keeps_standard(self):
		class Parent:
			def get_working_days_details(self, lwp=None, for_preview=0, lwp_days_corrected=None):
				self.payment_days = 30
				self.leave_without_pay = 0

		class Combined(SalarySlipExclusiveRelieving, Parent):
			def get(self, fieldname, default=None):
				return getattr(self, fieldname, default)

		doc = Combined()
		doc.custom_other_paid_leave_days = None
		doc.leave_without_pay = 0
		doc.get_working_days_details()
		assert doc.leave_without_pay == 0
		assert doc.payment_days == 30

	def test_preview_does_not_apply_other_paid_leave(self):
		class Parent:
			def get_working_days_details(self, lwp=None, for_preview=0, lwp_days_corrected=None):
				self.payment_days = 30
				self.leave_without_pay = 0

		class Combined(SalarySlipExclusiveRelieving, Parent):
			def get(self, fieldname, default=None):
				return getattr(self, fieldname, default)

		doc = Combined()
		doc.custom_other_paid_leave_days = 10
		doc.get_working_days_details(for_preview=1)
		assert doc.payment_days == 30
