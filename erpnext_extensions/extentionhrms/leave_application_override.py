# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Hourly leave support for the HRMS ``Leave Application``.

Frappe HR only knows full-day and half-day leave. Iranian labor law also
grants *hourly* leave (مرخصی ساعتی) taken out of the same yearly entitlement.
This override models hourly leave as a **fraction of a day** on the standard
Leave Application, so the deduction hits the same Leave Ledger / allocation
and no separate Leave Type is needed:

* ``custom_is_hourly`` (Check) switches the application into hourly mode.
* ``custom_from_time`` / ``custom_to_time`` (Time) bound the absence within a
  single day; ``custom_leave_hours`` (Float, read-only) stores the duration.
* ``total_leave_days`` becomes ``hours / daily working hours`` (3 decimals).
  The divisor comes from ``Employee.custom_daily_working_hours`` (default
  8.75 — the scheduled 08:30-17:15 day, i.e. the hours a full leave day
  covers; not the 7.33 legal average used for overtime rates). Leave Ledger
  Entry accepts fractional leaves, so submit/cancel bookkeeping works
  unchanged.

Behavior changes in hourly mode (each method falls through to the parent when
``custom_is_hourly`` is unchecked):

* ``validate_balance_leaves`` — the parent recomputes ``total_leave_days``
  via ``get_number_of_leave_days`` (1.0 for a single day) and rejects the
  application when the balance is below that. The override runs the same
  check against the *fractional* value, so an employee with e.g. 0.4 days
  left can still take a 2-hour leave.
* ``validate_attendance`` — skipped: the employee is present most of the
  day, so an existing submitted Present attendance must not block the leave.
* ``update_attendance`` / ``cancel_attendance`` — skipped: the checkin-based
  attendance (working hours → overtime pipeline) owns the day; hourly leave
  must not convert it to "On Leave".
* ``validate_leave_overlap`` (v5.8.23) — replaces HRMS same-day exclusivity
  with hourly capacity + mutual exclusion vs full-day leave. Cancelled and
  Rejected applications never participate.
"""

from __future__ import annotations

import frappe
from erpnext.buying.doctype.supplier_scorecard.supplier_scorecard import daterange
from frappe import _
from frappe.utils import cint, flt, formatdate, get_link_to_form, get_time, getdate
from hrms.hr.doctype.leave_application.leave_application import (
	LeaveApplication,
	OverlapError,
	get_leave_balance_on,
	get_number_of_leave_days,
	is_lwp,
)

from erpnext_extensions.extentionhrms.hourly_leave_calc import (
	DEFAULT_DAILY_WORKING_HOURS,
	compute_leave_hours,
	convert_hours_to_days,
)
from erpnext_extensions.extentionhrms.leave_day_capacity import (
	validate_full_day_against_existing,
	validate_hourly_capacity,
)

DAILY_WORKING_HOURS_FIELD = "custom_daily_working_hours"


class LeaveApplicationWithHourlyLeave(LeaveApplication):
	"""Leave Application that can be filed for a few hours of a single day."""

	def is_hourly(self) -> bool:
		return cint(self.get("custom_is_hourly")) == 1

	# ------------------------------------------------------------------ #
	# validation                                                          #
	# ------------------------------------------------------------------ #

	def validate(self):
		if self.is_hourly():
			self.normalize_hourly_leave()
		elif cint(self.half_day):
			# This product policy supports only hourly and full-day leave.
			frappe.throw(
				_("Half-day leave is not supported. Use hourly leave or a full-day leave."),
				title=_("Half-Day Leave Not Supported"),
			)
		super().validate()

	def normalize_hourly_leave(self) -> None:
		"""Coerce the document into a consistent single-day hourly shape."""
		if not self.from_date:
			frappe.throw(_("From Date is mandatory for hourly leave"))

		if is_lwp(self.leave_type):
			frappe.throw(
				_(
					"Hourly leave is not supported for Leave Without Pay type {0}: "
					"payroll Loss of Pay only understands half and full days"
				).format(frappe.bold(self.leave_type))
			)

		# Hourly leave is single-day only and never a half day.
		self.to_date = self.from_date
		self.half_day = 0
		self.half_day_date = None

		if not self.custom_from_time or not self.custom_to_time:
			frappe.throw(_("From Time and To Time are mandatory for hourly leave"))

		try:
			self.custom_leave_hours = compute_leave_hours(
				get_time(self.custom_from_time), get_time(self.custom_to_time)
			)
		except ValueError:
			frappe.throw(_("To Time must be after From Time"))

		daily_hours = self.get_daily_working_hours()
		if flt(self.custom_leave_hours) >= daily_hours:
			frappe.throw(
				_(
					"Hourly leave of {0} hours reaches the daily working hours "
					"({1}). Apply for a normal full-day leave instead."
				).format(self.custom_leave_hours, daily_hours)
			)

	def get_daily_working_hours(self) -> float:
		hours = 0.0
		if self.employee:
			hours = flt(
				frappe.db.get_value("Employee", self.employee, DAILY_WORKING_HOURS_FIELD)
			)
		return hours or DEFAULT_DAILY_WORKING_HOURS

	# ------------------------------------------------------------------ #
	# same-day / multi-day capacity (v5.8.23)                             #
	# ------------------------------------------------------------------ #

	def validate_leave_overlap(self):
		"""Allow multiple hourly leaves within daily capacity; exclude cancelled/rejected.

		Full-day and hourly leaves are mutually exclusive per calendar date.
		Each date in a multi-day full-day application is validated independently.
		"""
		if not self.name:
			self.name = "New Leave Application"

		if not self.employee or not self.from_date or not self.to_date:
			return

		# Serialize concurrent leave applications for the same employee.
		frappe.db.get_value("Employee", self.employee, "name", for_update=True)

		for day in daterange(getdate(self.from_date), getdate(self.to_date)):
			self._validate_leave_capacity_for_date(day.date() if hasattr(day, "date") else getdate(day))

	def _validate_leave_capacity_for_date(self, day):
		day = getdate(day)
		existing = self._get_active_leave_applications_on_date(day)

		if self.is_hourly():
			try:
				validate_hourly_capacity(
					existing=existing,
					new_hours=flt(self.custom_leave_hours),
					daily_capacity_hours=self.get_daily_working_hours(),
					new_from_time=get_time(self.custom_from_time) if self.custom_from_time else None,
					new_to_time=get_time(self.custom_to_time) if self.custom_to_time else None,
				)
			except ValueError as exc:
				self._raise_capacity_error(str(exc), day, existing)
			return

		try:
			validate_full_day_against_existing(existing)
		except ValueError as exc:
			self._raise_capacity_error(str(exc), day, existing)

	def _get_active_leave_applications_on_date(self, day) -> list[dict]:
		"""Open/Approved applications covering ``day``; never Cancelled/Rejected."""
		day = getdate(day)
		LeaveApplication = frappe.qb.DocType("Leave Application")
		rows = (
			frappe.qb.from_(LeaveApplication)
			.select(
				LeaveApplication.name,
				LeaveApplication.leave_type,
				LeaveApplication.from_date,
				LeaveApplication.to_date,
				LeaveApplication.total_leave_days,
				LeaveApplication.half_day,
				LeaveApplication.status,
				LeaveApplication.docstatus,
				LeaveApplication.custom_is_hourly,
				LeaveApplication.custom_from_time,
				LeaveApplication.custom_to_time,
				LeaveApplication.custom_leave_hours,
			)
			.where(
				(LeaveApplication.employee == self.employee)
				& (LeaveApplication.docstatus < 2)
				& (LeaveApplication.status.isin(["Open", "Approved"]))
				& (LeaveApplication.from_date <= day)
				& (LeaveApplication.to_date >= day)
				& (LeaveApplication.name != self.name)
			)
		).run(as_dict=True)
		return rows or []

	def _raise_capacity_error(self, raw: str, day, existing: list[dict]) -> None:
		code = raw.split(":", 1)[0].strip()
		other = existing[0] if existing else None
		other_link = (
			get_link_to_form("Leave Application", other["name"]) if other and other.get("name") else ""
		)

		if code == "full_day_blocks_hourly":
			msg = _(
				"Cannot create hourly leave on {0}: employee {1} already has a full-day Leave Application {2}."
			).format(formatdate(day), self.employee, other_link)
		elif code == "full_day_conflict":
			msg = _(
				"Cannot create full-day leave on {0}: employee {1} already has an active Leave Application {2}."
			).format(formatdate(day), self.employee, other_link)
		elif code == "hourly_time_overlap":
			msg = _(
				"Hourly leave time range on {0} overlaps an existing hourly Leave Application {1}."
			).format(formatdate(day), other_link)
		elif code == "hourly_capacity_exceeded":
			detail = raw.split(":", 1)[1].strip() if ":" in raw else raw
			msg = _(
				"Hourly leave on {0} exceeds daily working hours for employee {1} ({2})."
			).format(formatdate(day), self.employee, detail)
		else:
			msg = raw

		frappe.throw(msg, OverlapError, title=_("Leave Capacity Exceeded"))

	# ------------------------------------------------------------------ #
	# balance                                                             #
	# ------------------------------------------------------------------ #

	def validate_balance_leaves(self):
		"""Parent balance check, but against the fractional day value."""
		if not self.is_hourly():
			return super().validate_balance_leaves()

		# Same guard as the parent: a zero day count means the chosen date is
		# a holiday / non-working day.
		day_count = get_number_of_leave_days(
			self.employee, self.leave_type, self.from_date, self.to_date, 0, None
		)
		if day_count <= 0:
			frappe.throw(
				_(
					"The day(s) on which you are applying for leave are holidays. "
					"You need not apply for leave."
				)
			)

		self.total_leave_days = convert_hours_to_days(
			flt(self.custom_leave_hours), self.get_daily_working_hours()
		)

		precision = (
			cint(frappe.db.get_single_value("System Settings", "float_precision")) or 2
		)
		leave_balance = get_leave_balance_on(
			self.employee,
			self.leave_type,
			self.from_date,
			self.to_date,
			consider_all_leaves_in_the_allocation_period=True,
			for_consumption=True,
		)
		leave_balance_for_consumption = flt(
			leave_balance.get("leave_balance_for_consumption"), precision
		)
		if self.status != "Rejected" and (
			leave_balance_for_consumption < self.total_leave_days
			or not leave_balance_for_consumption
		):
			self.show_insufficient_balance_message(leave_balance_for_consumption)

	# ------------------------------------------------------------------ #
	# attendance                                                          #
	# ------------------------------------------------------------------ #

	def validate_attendance(self):
		if self.is_hourly():
			return
		super().validate_attendance()

	def update_attendance(self):
		if self.is_hourly():
			return
		super().update_attendance()

	def cancel_attendance(self):
		if self.is_hourly():
			return
		super().cancel_attendance()
