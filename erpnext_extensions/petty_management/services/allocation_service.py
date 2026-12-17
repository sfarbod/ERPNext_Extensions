from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

from erpnext_extensions.petty_management.services.clearance_reservation import (
	clearance_reserves_pm_request_balance_sql,
	lock_pm_opening_advances_for_allocation,
	lock_pm_requests_for_allocation,
	pm_request_allocation_sql_filter,
)
from erpnext_extensions.petty_management.services.constants import (
	FUNDING_SOURCE_OPENING_ADVANCE,
	FUNDING_SOURCE_PM_REQUEST,
)
from erpnext_extensions.petty_management.services.holder_service import (
	clearance_petty_cash_account,
	get_holder_petty_cash_account,
	request_petty_cash_account,
)
from erpnext_extensions.petty_management.services.opening_advance_service import (
	allocation_row_funding_source_type,
	get_opening_advance_allocation_context,
	get_opening_advance_available_amount,
	opening_advance_passes_clearance_filters,
	pm_request_allocation_sql_filter,
	stamp_opening_advance_display_balances,
	sum_prior_opening_allocations,
)
from erpnext_extensions.petty_management.services.request_api_guard import get_pm_request_doc_for_read
from erpnext_extensions.petty_management.utils import get_pm_holder_name

_EPS = 1e-6

# Clearance eligibility: payment_status × request status (matrix below).
# Closed+Paid / Closed+Partially Paid / Open+Paid → eligible (when available > 0).
# Open+Partially Paid / Unpaid / Rejected / Cancelled → not eligible.
CLEARANCE_ELIGIBLE_PAYMENT_STATUSES = frozenset({"Paid", "Partially Paid"})
# Kept for diagnostics / older callers; gate logic uses evaluate_clearance_eligibility_matrix.
CLEARANCE_ELIGIBLE_REQUEST_STATUSES = frozenset({"Closed", "Paid"})
CLEARANCE_BLOCKED_REQUEST_STATUSES = frozenset({"Rejected", "Cancelled"})


def evaluate_clearance_eligibility_matrix(
	*,
	payment_status: str | None,
	status: str | None,
	is_closed: int | bool | None = 0,
	docstatus: int | None = 1,
) -> tuple[bool, str]:
	"""Authoritative PM Request × Payment status gate for *new* Clearance allocation.

	Matrix:
	- Closed + Paid → eligible
	- Closed + Partially Paid → eligible
	- Open (non-Closed) + Paid → eligible
	- Open (non-Closed) + Partially Paid → not eligible
	- Any + Not Paid / unpaid → not eligible
	- Rejected / Cancelled + any → not eligible

	Does not check funded available amount (caller applies that separately).
	"""
	if cint(docstatus) == 2:
		return False, _("Cancelled PM Requests cannot be selected for clearance.")
	if cint(docstatus) != 1:
		return False, _("PM Request must be submitted")

	payment = (payment_status or "").strip()
	req_status = (status or "").strip()
	closed = bool(cint(is_closed)) or req_status == "Closed"

	if req_status in CLEARANCE_BLOCKED_REQUEST_STATUSES:
		return False, _("PM Request status {0} is not eligible for clearance.").format(req_status)

	if payment not in CLEARANCE_ELIGIBLE_PAYMENT_STATUSES:
		return False, _(
			"PM Request payment status must be Paid or Partially Paid (got {0})."
		).format(payment or _("empty"))

	if payment == "Paid":
		return True, ""

	# Partially Paid: Closed only
	if payment == "Partially Paid":
		if closed:
			return True, ""
		return False, _(
			"Open Partially Paid PM Requests cannot be selected for clearance. "
			"Close the request first, or complete payment."
		)

	return False, _("PM Request is not eligible for clearance.")


def clearance_eligibility_sql(pr_alias: str = "pr") -> str:
	"""SQL twin of ``evaluate_clearance_eligibility_matrix`` (status/payment only)."""
	p = pr_alias
	return f"""
		IFNULL({p}.docstatus, 0) = 1
		AND IFNULL({p}.status, '') NOT IN ('Rejected', 'Cancelled')
		AND IFNULL({p}.payment_status, '') IN ('Paid', 'Partially Paid')
		AND (
			IFNULL({p}.payment_status, '') = 'Paid'
			OR IFNULL({p}.status, '') = 'Closed'
			OR IFNULL({p}.is_closed, 0) = 1
		)
	"""


def _skip_funding_availability_over_allocation_gate(doc: Document) -> bool:
	"""v5.2.11 — skip ONLY allocated > live available funding headroom.

	Still stamps live available / previously_allocated. Never skips company /
	employee / holder / duplicate / required-link / zero-allocation checks.
	Finance Approve and ordinary Draft saves remain strict.

	Allowed skip paths (same class as v5.1.4 PI outstanding Return deadlock):
	1. PM Clearance Return for Correction (``pm_return_for_correction``).
	2. Pending remark-only save confirmed by ``only_remark_changed_while_pending``.
	"""
	if getattr(frappe.flags, "pm_return_for_correction", False):
		return True
	if getattr(frappe.flags, "in_pm_workflow_apply", False):
		return False
	from erpnext_extensions.petty_management.services.draft_approval_guards import (
		is_pending_approval_workflow,
		only_remark_changed_while_pending,
	)

	return bool(is_pending_approval_workflow(doc) and only_remark_changed_while_pending(doc))


def get_pm_request_paid_amount(pm_request: str) -> float:
	from erpnext_extensions.petty_management.services.funding_queries import sum_submitted_pe_amount

	return flt(sum_submitted_pe_amount(pm_request))


def sum_prior_pm_request_allocations(pm_request: str, exclude_clearance_name: str | None) -> float:
	"""Sum active reservations for a PM Request (excluding optional clearance).

	Must be called only after ``lock_pm_requests_for_allocation`` in the same
	transaction so the parent ``FOR UPDATE`` serializes allocators. The first
	consistent read then runs after the lock is held and sees latest committed
	sibling allocations (InnoDB REPEATABLE READ snapshot starts at first
	consistent read — keep that read after the parent lock).
	"""
	params: list[Any] = [pm_request]
	excl_sql = ""
	if exclude_clearance_name:
		excl_sql = " AND p.name != %s "
		params.append(exclude_clearance_name)

	res_clause = clearance_reserves_pm_request_balance_sql("p")

	# Locking read (latest committed). Safe under GET_LOCK serialization — allocators
	# do not overlap writes to these rows, avoiding MariaDB 1020 snapshot conflicts.
	return flt(
		frappe.db.sql(
			f"""
			SELECT COALESCE(SUM(c.allocated_amount), 0)
			FROM `tabPM Clearance Request Allocation` c
			INNER JOIN `tabPM Clearance` p ON p.name = c.parent AND c.parenttype = 'PM Clearance'
			WHERE c.parentfield = 'request_allocations'
				AND IFNULL(c.is_legacy_row, 0) = 0
				AND c.pm_request = %s
				AND {pm_request_allocation_sql_filter("c")}
				AND {res_clause}
				{excl_sql}
			LOCK IN SHARE MODE
			""",
			tuple(params),
		)[0][0]
	)


def get_pm_request_available_amount(pm_request: str, exclude_clearance_name: str | None = None) -> float:
	"""Internal availability math: aggregate submitted PE minus reserved allocations (SQL only)."""
	return flt(get_pm_request_paid_amount(pm_request)) - flt(
		sum_prior_pm_request_allocations(pm_request, exclude_clearance_name)
	)


def pm_request_passes_clearance_filters(
	pm_request_name: str,
	*,
	employee: str,
	company: str,
	holder: str,
	clearance_petty: str,
	exclude_clearance_name: str | None = None,
	skip_zero_available: bool = False,
) -> tuple[bool, str]:
	if not pm_request_name:
		return False, _("PM Request is empty")
	# User-facing clearance validation: enforce PM Request read permission.
	req = get_pm_request_doc_for_read(pm_request_name)
	if req.docstatus != 1:
		return False, _("PM Request must be submitted")
	if req.company != company:
		return False, _("PM Request belongs to another company")
	if req.employee != employee:
		return False, _("PM Request belongs to another employee")
	if (req.holder or "") != (holder or ""):
		return False, _("PM Request belongs to another PM Holder")
	if request_petty_cash_account(req) != (clearance_petty or "").strip():
		return False, _("PM Request petty cash account does not match this clearance holder")
	# payment_status × status matrix (Closed+Partial OK; Open+Partial blocked; Open+Paid OK).
	ok_matrix, matrix_reason = evaluate_clearance_eligibility_matrix(
		payment_status=getattr(req, "payment_status", None),
		status=getattr(req, "status", None),
		is_closed=getattr(req, "is_closed", 0),
		docstatus=getattr(req, "docstatus", 0),
	)
	if not ok_matrix:
		return False, matrix_reason
	paid = get_pm_request_paid_amount(pm_request_name)
	if paid <= 0:
		return False, _(
			"PM Request {0} has no submitted Payment Entry. Please create/submit Payment Entry first."
		).format(pm_request_name)
	available = get_pm_request_available_amount(pm_request_name, exclude_clearance_name)
	# v5.5.5: zero-available is a funding-headroom gate. Skip ONLY for corrective
	# Return / remark-only paths (same scope as v5.2.11 over-allocation skip).
	# Structural checks above always run. Finance Approve / Draft remain strict.
	if not skip_zero_available and available <= _EPS:
		return False, _("PM Request {0} has no available balance for clearance.").format(pm_request_name)
	return True, ""


def validate_request_allocations(doc: Document) -> None:
	clr_petty = clearance_petty_cash_account(doc)
	if not clr_petty and doc.holder:
		clr_petty = get_holder_petty_cash_account(doc.holder)
		doc.petty_cash_account = clr_petty

	legacy_rows = [r for r in doc.request_allocations if r.is_legacy_row]
	non_legacy = [r for r in doc.request_allocations if not r.is_legacy_row]
	if legacy_rows and non_legacy:
		frappe.throw(
			_("Cannot mix legacy PM Request allocation rows with standard allocation rows."),
			title=_("PM Request allocation"),
		)
	if legacy_rows:
		validate_legacy_allocation_rows(doc, legacy_rows)
		return

	# v5.5.5 — lock funding parents in deterministic order before reading reservation
	# aggregates so concurrent Clearance saves cannot both over-reserve.
	req_names = []
	opening_names = []
	for row in non_legacy:
		source_type = allocation_row_funding_source_type(row)
		if source_type == FUNDING_SOURCE_OPENING_ADVANCE:
			oa = (getattr(row, "pm_opening_advance", None) or "").strip()
			if oa:
				opening_names.append(oa)
		else:
			req = (getattr(row, "pm_request", None) or "").strip()
			if req:
				req_names.append(req)
	lock_pm_requests_for_allocation(req_names)
	lock_pm_opening_advances_for_allocation(opening_names)

	seen_req = set()
	seen_opening = set()
	sum_alloc = 0.0
	for row in doc.request_allocations:
		if getattr(row, "is_legacy_row", 0):
			continue
		source_type = allocation_row_funding_source_type(row)
		has_opening = bool((getattr(row, "pm_opening_advance", None) or "").strip())
		has_req = bool((row.pm_request or "").strip())
		has_amt = flt(row.allocated_amount) > 0

		if source_type == FUNDING_SOURCE_OPENING_ADVANCE:
			if has_req:
				frappe.throw(
					_("Row {0}: PM Request must be empty for Opening Advance allocation.").format(row.idx),
					title=_("Funding allocation"),
				)
			if not has_opening and not has_amt:
				continue
			if has_opening != has_amt:
				frappe.throw(
					_("Row {0}: Select PM Opening Advance and Allocated Amount, or remove the row.").format(
						row.idx
					),
					title=_("Funding allocation"),
				)
			row.funding_source_type = FUNDING_SOURCE_OPENING_ADVANCE
			if row.pm_opening_advance in seen_opening:
				frappe.throw(
					_("PM Opening Advance {0} cannot appear on more than one line.").format(
						row.pm_opening_advance
					),
					title=_("Duplicate opening advance"),
				)
			seen_opening.add(row.pm_opening_advance)
			validate_opening_advance_matches_clearance(row, doc, clr_petty)
			stamp_opening_allocation_snapshot(row, doc, clr_petty)
			sum_alloc += flt(row.allocated_amount)
			continue

		row.funding_source_type = FUNDING_SOURCE_PM_REQUEST
		if has_opening:
			frappe.throw(
				_("Row {0}: PM Opening Advance must be empty for PM Request allocation.").format(row.idx),
				title=_("Funding allocation"),
			)
		if not has_req and not has_amt:
			continue
		if has_req != has_amt:
			frappe.throw(
				_(
					"Row {0}: Please select PM Request and Allocated Amount, or remove the empty allocation row."
				).format(row.idx),
				title=_("PM Request allocation"),
			)
		if row.pm_request in seen_req:
			frappe.throw(
				_("PM Request {0} cannot appear on more than one line.").format(row.pm_request),
				title=_("Duplicate PM Request"),
			)
		seen_req.add(row.pm_request)

		validate_pm_request_matches_clearance(row, doc, clr_petty)
		stamp_allocation_snapshot(row, doc, clr_petty)
		sum_alloc += flt(row.allocated_amount)

	if abs(sum_alloc - flt(doc.total_expense_amount)) > _EPS:
		frappe.throw(
			_("Total funding allocation ({0}) must equal total settlement lines amount ({1}).").format(
				sum_alloc, doc.total_expense_amount
			),
			title=_("Settlement totals"),
		)


def validate_legacy_allocation_rows(doc: Document, legacy_rows: list[Document]) -> None:
	if not doc.name:
		frappe.throw(_("Save the document before using legacy allocation data."))
	had_legacy_in_db = frappe.db.sql(
		"""
		select count(*) from `tabPM Clearance Request Allocation`
		where parent = %s
			and parenttype = 'PM Clearance'
			and parentfield = 'request_allocations'
			and ifnull(is_legacy_row, 0) = 1
		""",
		(doc.name,),
	)[0][0]
	if not had_legacy_in_db:
		frappe.throw(
			_("Legacy PM Request allocation rows are created only during data migration."),
			title=_("PM Request allocation"),
		)
	if len(doc.request_allocations) != 1 or len(legacy_rows) != 1:
		frappe.throw(
			_("Legacy clearance must have exactly one legacy PM Request allocation row."),
			title=_("PM Request allocation"),
		)
	lr = legacy_rows[0]
	if lr.pm_request:
		frappe.throw(_("Legacy allocation row must not reference a PM Request."))
	if abs(flt(lr.allocated_amount) - flt(doc.total_expense_amount)) > _EPS:
		frappe.throw(
			_("Legacy allocated amount must equal total settlement amount ({0}).").format(
				doc.total_expense_amount
			)
		)
	lr.request_amount = 0.0
	lr.paid_amount = 0.0
	lr.previously_allocated_amount = 0.0
	lr.available_amount = 0.0


def validate_opening_advance_matches_clearance(row: Document, doc: Document, clr_petty: str) -> None:
	oa_name = (row.pm_opening_advance or "").strip()
	ok, reason = opening_advance_passes_clearance_filters(
		oa_name,
		employee=doc.employee,
		company=doc.company,
		holder=doc.holder or "",
		clearance_petty=clr_petty,
		exclude_clearance_name=doc.name if getattr(doc, "name", None) else None,
		require_available=False,
	)
	if not ok:
		frappe.throw(_("Row {0}: {1}").format(row.idx, reason))


def stamp_opening_allocation_snapshot(row: Document, doc: Document, clr_petty: str) -> None:
	ctx = get_opening_advance_allocation_context(
		row.pm_opening_advance,
		pm_clearance=doc.name if getattr(doc, "name", None) else None,
		company=doc.company,
		employee=doc.employee,
		holder=doc.holder or "",
		petty_cash_account=clr_petty,
	)
	row.request_amount = flt(ctx.get("request_amount"))
	row.paid_amount = flt(ctx.get("paid_amount"))
	row.previously_allocated_amount = flt(ctx.get("previously_allocated_amount"))
	row.available_amount = flt(ctx.get("available_amount"))
	if flt(row.allocated_amount) <= 0:
		frappe.throw(_("Row {0}: Allocated Amount must be greater than zero.").format(row.idx))
	if (
		not _skip_funding_availability_over_allocation_gate(doc)
		and flt(row.allocated_amount) > flt(row.available_amount) + _EPS
	):
		frappe.throw(
			_("Row {0}: allocated {1} exceeds available opening balance {2} for {3}.").format(
				row.idx, row.allocated_amount, row.available_amount, row.pm_opening_advance
			)
		)
	if row.pm_opening_advance:
		try:
			oa_doc = frappe.get_doc("PM Opening Advance", row.pm_opening_advance)
			stamp_opening_advance_display_balances(oa_doc)
		except Exception:
			pass


def validate_pm_request_matches_clearance(row: Document, doc: Document, clr_petty: str) -> None:
	# During workflow apply (esp. Finance Approve submit at docstatus 0→1), finance
	# reviewers may lack PM Request read; allocation checks are system integrity.
	if getattr(frappe.flags, "in_pm_workflow_apply", False):
		from erpnext_extensions.petty_management.services.request_api_guard import (
			get_pm_request_doc_internal,
		)

		req = get_pm_request_doc_internal(row.pm_request)
	else:
		req = get_pm_request_doc_for_read(row.pm_request)
	req_petty = request_petty_cash_account(req)
	if req.employee != doc.employee:
		frappe.throw(
			_("Row {0}: PM Request {1} is for employee {2}; this clearance is for employee {3}.").format(
				row.idx, row.pm_request, req.employee, doc.employee
			),
			title=_("PM Request mismatch"),
		)
	if req.company != doc.company:
		frappe.throw(
			_("Row {0}: PM Request {1} belongs to company {2}; clearance company is {3}.").format(
				row.idx, row.pm_request, req.company, doc.company
			),
			title=_("PM Request mismatch"),
		)
	if (req.holder or "") != (doc.holder or ""):
		frappe.throw(
			_("Row {0}: PM Request {1} holder {2} does not match clearance holder {3}.").format(
				row.idx, row.pm_request, req.holder or "-", doc.holder or "-"
			),
			title=_("PM Request mismatch"),
		)
	if (req_petty or "").strip() != (clr_petty or "").strip():
		frappe.throw(
			_(
				"Row {0}: PM Request {1} advances petty cash account {2}, but this clearance uses {3}. "
				"Select a PM Request for the same employee and holder."
			).format(row.idx, row.pm_request, req_petty or _("(empty)"), clr_petty or _("(empty)")),
			title=_("Petty cash account mismatch"),
		)

	ok, reason = pm_request_passes_clearance_filters(
		row.pm_request,
		employee=doc.employee,
		company=doc.company,
		holder=doc.holder or "",
		clearance_petty=clr_petty,
		exclude_clearance_name=doc.name if getattr(doc, "name", None) else None,
		skip_zero_available=_skip_funding_availability_over_allocation_gate(doc),
	)
	if not ok:
		frappe.throw(_("Row {0}: {1}").format(row.idx, reason))


def stamp_allocation_snapshot(row: Document, doc: Document, clr_petty: str) -> None:
	ctx = get_pm_request_allocation_context(
		row.pm_request,
		pm_clearance=doc.name if getattr(doc, "name", None) else None,
		company=doc.company,
		employee=doc.employee,
		holder=doc.holder or "",
		petty_cash_account=clr_petty,
		skip_zero_available=_skip_funding_availability_over_allocation_gate(doc),
	)
	row.request_amount = flt(ctx.get("request_amount"))
	row.paid_amount = flt(ctx.get("paid_amount"))
	if row.paid_amount <= 0:
		frappe.throw(
			_(
				"Row {0}: PM Request {1} has no submitted Payment Entry. Please create/submit Payment Entry first."
			).format(row.idx, row.pm_request)
		)
	row.previously_allocated_amount = flt(ctx.get("previously_allocated_amount"))
	row.available_amount = flt(ctx.get("available_amount"))
	if flt(row.allocated_amount) <= 0:
		frappe.throw(_("Row {0}: Allocated Amount must be greater than zero.").format(row.idx))
	if (
		not _skip_funding_availability_over_allocation_gate(doc)
		and flt(row.allocated_amount) > flt(row.available_amount) + _EPS
	):
		frappe.throw(
			_("Row {0}: allocated {1} exceeds available PM Request balance {2} for {3}.").format(
				row.idx, row.allocated_amount, row.available_amount, row.pm_request
			)
		)


@frappe.whitelist()
def get_pm_request_allocation_context(
	pm_request: str,
	pm_clearance: str | None = None,
	company: str | None = None,
	employee: str | None = None,
	holder: str | None = None,
	petty_cash_account: str | None = None,
	skip_zero_available: bool | None = None,
) -> dict[str, Any]:
	"""Public UI API for stamping one PM Request allocation row.

	PM Clearance uses this from the grid when a PM Request is selected. Keep the
	signature aligned with ``pm_clearance.js`` and validation server-side.

	Authoritative availability is live paid − other active reservations (not child snapshots).
	"""
	if not pm_request:
		return {}

	exclude_clearance = (
		pm_clearance if pm_clearance and frappe.db.exists("PM Clearance", pm_clearance) else None
	)
	cl_doc = None
	if exclude_clearance:
		cl_doc = frappe.get_doc("PM Clearance", pm_clearance)
		if not frappe.has_permission("PM Clearance", "read", doc=cl_doc):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		company = cl_doc.company
		employee = cl_doc.employee
		holder = cl_doc.holder or get_pm_holder_name(cl_doc.employee, cl_doc.company) or ""
		petty_cash_account = clearance_petty_cash_account(cl_doc) or get_holder_petty_cash_account(
			holder
		)

	if skip_zero_available is None and cl_doc is not None:
		skip_zero_available = _skip_funding_availability_over_allocation_gate(cl_doc)
	skip_zero_available = bool(skip_zero_available)

	req = get_pm_request_doc_for_read(pm_request)
	req_holder = req.holder or get_pm_holder_name(req.employee, req.company) or ""
	req_petty = get_holder_petty_cash_account(req_holder)

	if company and req.company != company:
		frappe.throw(_("PM Request belongs to another company"), title=_("Invalid PM Request"))
	if employee and req.employee != employee:
		frappe.throw(_("PM Request belongs to another employee"), title=_("Invalid PM Request"))
	if holder and req_holder != holder:
		frappe.throw(_("PM Request belongs to another PM Holder"), title=_("Invalid PM Request"))
	if petty_cash_account and req_petty != (petty_cash_account or "").strip():
		frappe.throw(
			_("PM Request petty cash account does not match this clearance holder"),
			title=_("Invalid PM Request"),
		)

	ok, msg = pm_request_passes_clearance_filters(
		pm_request,
		employee=employee or req.employee,
		company=company or req.company,
		holder=holder or req_holder,
		clearance_petty=(petty_cash_account or req_petty or "").strip(),
		exclude_clearance_name=exclude_clearance,
		skip_zero_available=skip_zero_available,
	)
	if not ok:
		frappe.throw(msg, title=_("Invalid PM Request"))

	paid = get_pm_request_paid_amount(pm_request)
	prev = sum_prior_pm_request_allocations(pm_request, exclude_clearance)
	return {
		"pm_request": pm_request,
		"request_amount": flt(req.total_requested_amount),
		"paid_amount": paid,
		"previously_allocated_amount": prev,
		"available_amount": flt(paid) - flt(prev),
		"employee": req.employee,
		"holder": req_holder,
		"petty_cash_account": req_petty,
		"company": req.company,
	}


def pm_request_query_for_pm_clearance(doctype, txt, searchfield, start, page_len, filters):
	if doctype != "PM Request":
		return []
	if isinstance(filters, str):
		filters = frappe.parse_json(filters) if filters else {}
	filters = filters or {}
	employee = filters.get("employee")
	company = filters.get("company")
	holder = filters.get("holder")
	petty = (filters.get("petty_cash_account") or "").strip()
	if not employee or not company or not holder or not petty:
		return []

	txt_cond = ""
	values: dict[str, Any] = {
		"employee": employee,
		"company": company,
		"holder": holder,
		"petty": petty,
		"txt": f"%{txt}%",
		"start": cint(start),
		"page_len": cint(page_len),
	}
	if txt:
		txt_cond = """
			AND (
				pr.name LIKE %(txt)s
				OR pr.employee_name LIKE %(txt)s
				OR pr.holder LIKE %(txt)s
			)
		"""

	elig = clearance_eligibility_sql("pr")
	rows = frappe.db.sql(
		f"""
		SELECT pr.name
		FROM `tabPM Request` pr
		INNER JOIN `tabPM Holder` h ON h.name = pr.holder
		WHERE {elig}
			AND IFNULL(h.is_blocked, 0) = 0
			AND pr.company = %(company)s
			AND pr.employee = %(employee)s
			AND pr.holder = %(holder)s
			AND IFNULL(h.petty_cash_account, '') = %(petty)s
			AND IFNULL(pr.payment_entry, '') != ''
			AND EXISTS (
				SELECT 1 FROM `tabPayment Entry` pe
				WHERE pe.name = pr.payment_entry AND pe.docstatus = 1
			)
			{txt_cond}
		ORDER BY pr.modified DESC
		LIMIT %(page_len)s OFFSET %(start)s
		""",
		values,
		as_dict=False,
	)
	out = []
	for (name,) in rows:
		if get_pm_request_available_amount(name, filters.get("pm_clearance") or None) > _EPS:
			out.append([name])
	return out
