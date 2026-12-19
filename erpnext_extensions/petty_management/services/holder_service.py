from __future__ import annotations

from dataclasses import dataclass

import frappe
from erpnext.accounts.utils import get_balance_on
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate, today

from erpnext_extensions.petty_management.utils import get_pm_holder_name


@dataclass(frozen=True)
class HolderBalances:
	account_gl_balance: float
	total_paid_amount: float
	total_allocated_amount: float
	funded_available_amount: float
	opening_available_amount: float
	available_amount: float
	pending_clearance_amount: float
	settled_amount: float
	remaining_limit: float | None
	opening_gross_amount: float
	opening_previously_settled_amount: float
	opening_remaining_at_cutover: float
	opening_allocated_amount: float
	# v5.8.22 — presentation helpers (not separate financial concepts)
	holders_sharing_account: int = 1
	account_is_shared: bool = False
	# Commitment / reservation transparency (v5.8.25 report redesign)
	total_requested_amount: float = 0.0
	total_unpaid_amount: float = 0.0
	draft_reservation_amount: float = 0.0
	funded_reserved_amount: float = 0.0
	settled_reservation_amount: float = 0.0
	gl_debit_turnover: float = 0.0
	gl_credit_turnover: float = 0.0
	opening_gl_balance: float = 0.0
	reconciliation_difference: float = 0.0
	limit_utilization: float = 0.0
	limit_excess: float = 0.0


def get_holder(employee: str | None, company: str | None, *, required: bool = True) -> Document | None:
	holder_name = get_pm_holder_name(employee, company)
	if not holder_name:
		if required:
			frappe.throw(
				_("No PM Holder found for this employee and company. Please create PM Holder first.")
			)
		return None
	return frappe.get_doc("PM Holder", holder_name)


def get_holder_petty_cash_account(holder: str | None) -> str:
	"""Resolve petty cash account: Holder first, then PM Settings company default."""
	if not holder:
		return ""
	row = frappe.db.get_value(
		"PM Holder", holder, ["petty_cash_account", "company"], as_dict=True
	)
	if not row:
		return ""
	account = (row.petty_cash_account or "").strip()
	if account:
		return account
	return resolve_default_petty_cash_account(row.company)


def resolve_default_petty_cash_account(company: str | None) -> str:
	"""Company-validated default petty cash account from PM Settings (no hardcoding)."""
	if not company:
		return ""
	from erpnext_extensions.petty_management.utils import get_pm_settings

	settings = get_pm_settings()
	if not settings:
		return ""
	account = (getattr(settings, "default_petty_cash_account", None) or "").strip()
	if not account:
		return ""
	acc_company = frappe.db.get_value("Account", account, "company")
	if acc_company and acc_company != company:
		return ""
	return account


def resolve_holder_petty_cash_account(
	*,
	holder: str | None = None,
	petty_cash_account: str | None = None,
	company: str | None = None,
) -> str:
	"""Prefer explicit account, then Holder, then PM Settings default."""
	explicit = (petty_cash_account or "").strip()
	if explicit:
		return explicit
	if holder:
		return get_holder_petty_cash_account(holder)
	return resolve_default_petty_cash_account(company)


def clearance_petty_cash_account(doc: Document) -> str:
	if getattr(doc, "petty_cash_account", None):
		return (doc.petty_cash_account or "").strip()
	if getattr(doc, "holder", None):
		return get_holder_petty_cash_account(doc.holder)
	return ""


def request_petty_cash_account(pm_request_doc: Document) -> str:
	holder_name = pm_request_doc.holder or get_pm_holder_name(pm_request_doc.employee, pm_request_doc.company)
	return get_holder_petty_cash_account(holder_name)


def validate_holder(doc: Document) -> None:
	if not doc.employee:
		frappe.throw(_("Employee is required"))
	if not doc.company:
		frappe.throw(_("Company is required"))
	if not doc.petty_cash_account:
		frappe.throw(_("Petty Cash Account is required"))

	validate_unique_employee_company(doc)
	validate_petty_cash_account_company(doc.petty_cash_account, doc.company)
	set_holder_balance_fields(doc)


def validate_unique_employee_company(doc: Document) -> None:
	filters = {"employee": doc.employee, "company": doc.company}
	if doc.name:
		filters["name"] = ["!=", doc.name]
	if frappe.db.exists("PM Holder", filters):
		frappe.throw(
			_("A PM Holder already exists for this employee and company."),
			title=_("Duplicate PM Holder"),
		)


def validate_petty_cash_account_company(account: str | None, company: str | None) -> None:
	if not account or not company:
		return
	acc_company = frappe.db.get_value("Account", account, "company")
	if acc_company and acc_company != company:
		frappe.throw(_("Petty Cash Account {0} must belong to company {1}").format(account, company))


def sync_request_holder_fields(doc: Document) -> Document:
	holder = get_holder(doc.employee, doc.company)
	doc.holder = holder.name
	doc.petty_cash_account = holder.petty_cash_account
	doc.max_balance_for_petty_cash = holder.max_balance
	balances = get_holder_balances(holder.name, posting_date=doc.transaction_date or today())
	doc.previous_balance = balances.available_amount
	return holder


def sync_clearance_holder_fields(doc: Document) -> Document:
	holder = get_holder(doc.employee, doc.company)
	doc.holder = holder.name
	doc.petty_cash_account = holder.petty_cash_account
	exclude_clearance = _exclude_clearance_name_for_holder_sync(doc)
	balances = get_holder_balances(
		holder.name,
		posting_date=doc.transaction_date or today(),
		exclude_clearance_name=exclude_clearance,
	)
	doc.funded_available = balances.funded_available_amount
	doc.opening_available = balances.opening_available_amount
	doc.total_available = balances.available_amount
	doc.pending_amount = balances.available_amount
	doc.current_petty_balance = balances.available_amount
	doc.total_funded_amount = balances.total_paid_amount
	doc.total_cleared_amount = balances.settled_amount
	return holder


def clearance_exclude_name_for_validation(doc: Document) -> str | None:
	"""Exclude current Clearance from reservation aggregates during its own validate.

	v5.5.5: Draft / Pending (docstatus 0) also reserve funding, so self-exclusion
	applies to any named document — not only submitted (docstatus 1) rows.
	"""
	name = (getattr(doc, "name", None) or "").strip()
	if not name:
		return None
	return name


def _exclude_clearance_name_for_holder_sync(doc: Document) -> str | None:
	return clearance_exclude_name_for_validation(doc)


def set_holder_balance_fields(holder_doc: Document) -> None:
	balances = get_holder_balances(holder_doc.name)
	holder_doc.account_gl_balance = balances.account_gl_balance
	holder_doc.current_balance = balances.available_amount
	holder_doc.pending_clearance_amount = balances.pending_clearance_amount
	holder_doc.consumed_amount = balances.settled_amount


def count_holders_sharing_petty_account(company: str | None, petty_cash_account: str | None) -> int:
	"""How many PM Holders in the company use this petty cash account."""
	if not company or not petty_cash_account:
		return 0
	return cint(
		frappe.db.count(
			"PM Holder",
			{"company": company, "petty_cash_account": petty_cash_account},
		)
	)


def get_account_level_gl_balance(
	petty_cash_account: str | None, company: str | None, posting_date=None
) -> float:
	"""Full account GL balance (Company + Account only). Used for reconciliation diagnostics."""
	if not petty_cash_account or not company:
		return 0.0
	as_on = getdate(posting_date or today())
	return flt(
		get_balance_on(
			account=petty_cash_account,
			date=as_on,
			company=company,
			ignore_account_permission=True,
		)
	)


def get_employee_party_gl_balance(
	petty_cash_account: str | None,
	company: str | None,
	employee: str | None,
	posting_date=None,
) -> float:
	"""GL balance of petty cash account filtered by Employee Party.

	Uses ERPNext ``get_balance_on`` with ``party_type='Employee'`` and ``party=employee``.
	Does **not** fall back to the shared account total when employee is missing.
	Does **not** attribute blank-party / other-party GL rows to this employee.
	"""
	if not petty_cash_account or not company or not (employee or "").strip():
		return 0.0
	as_on = getdate(posting_date or today())
	return flt(
		get_balance_on(
			account=petty_cash_account,
			date=as_on,
			company=company,
			party_type="Employee",
			party=employee,
			ignore_account_permission=True,
		)
	)


def get_account_gl_balance(
	petty_cash_account: str | None,
	company: str | None,
	posting_date=None,
	*,
	employee: str | None = None,
) -> float:
	"""Holder Account GL Balance: Employee Party filter when ``employee`` is provided.

	v5.8.25: Prefer party-aware balance. Callers that need the shared account total
	must use ``get_account_level_gl_balance`` explicitly.
	"""
	if employee is not None:
		return get_employee_party_gl_balance(petty_cash_account, company, employee, posting_date)
	# Legacy signature without employee — account-level (diagnostics / migration only).
	return get_account_level_gl_balance(petty_cash_account, company, posting_date)


def get_account_gl_party_reconciliation(
	petty_cash_account: str | None, company: str | None, posting_date=None
) -> dict:
	"""Reconcile account-level GL vs Employee Party / other / unassigned buckets.

	Read-only diagnostic. Does not allocate unassigned amounts to holders.
	"""
	if not petty_cash_account or not company:
		return {
			"account_level": 0.0,
			"employee_party_total": 0.0,
			"other_party_total": 0.0,
			"unassigned_total": 0.0,
			"by_employee": {},
			"other_parties": [],
		}
	as_on = getdate(posting_date or today())
	account_level = get_account_level_gl_balance(petty_cash_account, company, as_on)
	rows = frappe.db.sql(
		"""
		select
			ifnull(party_type, '') as party_type,
			ifnull(party, '') as party,
			coalesce(sum(debit) - sum(credit), 0) as balance
		from `tabGL Entry`
		where account = %s
			and company = %s
			and is_cancelled = 0
			and posting_date <= %s
		group by ifnull(party_type, ''), ifnull(party, '')
		""",
		(petty_cash_account, company, as_on),
		as_dict=True,
	)
	by_employee: dict[str, float] = {}
	other_parties: list[dict] = []
	employee_total = 0.0
	other_total = 0.0
	unassigned = 0.0
	for row in rows:
		bal = flt(row.balance)
		pt = (row.party_type or "").strip()
		party = (row.party or "").strip()
		if not pt or not party:
			unassigned += bal
		elif pt == "Employee":
			by_employee[party] = bal
			employee_total += bal
		else:
			other_parties.append({"party_type": pt, "party": party, "balance": bal})
			other_total += bal
	return {
		"account_level": account_level,
		"employee_party_total": employee_total,
		"other_party_total": other_total,
		"unassigned_total": unassigned,
		"by_employee": by_employee,
		"other_parties": other_parties,
		"difference": flt(account_level) - flt(employee_total) - flt(other_total) - flt(unassigned),
	}


def persist_holder_balance_fields(holder: str) -> dict:
	"""Recalculate and write live balance fields onto PM Holder (read-model refresh)."""
	doc = frappe.get_doc("PM Holder", holder)
	set_holder_balance_fields(doc)
	# Persist without re-running full validate (account/company uniqueness already enforced).
	doc.db_set(
		{
			"account_gl_balance": doc.account_gl_balance,
			"current_balance": doc.current_balance,
			"pending_clearance_amount": doc.pending_clearance_amount,
			"consumed_amount": doc.consumed_amount,
		},
		update_modified=False,
	)
	balances = get_holder_balances(holder)
	return {
		"name": holder,
		"account_gl_balance": balances.account_gl_balance,
		"current_balance": balances.available_amount,
		"pending_clearance_amount": balances.pending_clearance_amount,
		"consumed_amount": balances.settled_amount,
		"funded_available_amount": balances.funded_available_amount,
		"opening_available_amount": balances.opening_available_amount,
		"holders_sharing_account": balances.holders_sharing_account,
		"account_is_shared": balances.account_is_shared,
	}


def get_holder_balances(
	holder: str, posting_date=None, exclude_clearance_name: str | None = None
) -> HolderBalances:
	row = frappe.db.get_value(
		"PM Holder",
		holder,
		["employee", "company", "petty_cash_account", "max_balance"],
		as_dict=True,
	)
	if not row:
		return HolderBalances(0, 0, 0, 0, 0, 0, 0, 0, None, 0, 0, 0, 0)

	petty_account = resolve_holder_petty_cash_account(
		holder=holder,
		petty_cash_account=row.petty_cash_account,
		company=row.company,
	)
	# Employee Party GL on the holder's resolved petty account (not account-wide).
	account_gl_balance = get_employee_party_gl_balance(
		petty_account, row.company, row.employee, posting_date
	)
	gl_turnover = get_employee_party_gl_turnover(
		petty_account, row.company, row.employee, posting_date
	)
	share_count = count_holders_sharing_petty_account(row.company, petty_account) or 1
	total_paid = get_holder_paid_amount(holder)
	request_stats = get_holder_request_commitment_stats(holder)
	total_allocated = get_holder_allocated_amount(holder, exclude_clearance_name=exclude_clearance_name)
	funded_reserved = get_holder_funded_reserved_amount(holder, exclude_clearance_name=exclude_clearance_name)
	draft_reservation = get_holder_draft_reservation_amount(
		holder, exclude_clearance_name=exclude_clearance_name
	)
	funded_available = total_paid - funded_reserved
	opening_stats = get_holder_opening_balance_stats(holder, exclude_clearance_name=exclude_clearance_name)
	opening_available = opening_stats["opening_available"]
	total_available = funded_available + opening_available
	pending = get_holder_pending_clearance_amount(holder)
	settled = get_holder_settled_amount(
		holder,
		petty_cash_account=petty_account,
		company=row.company,
		employee=row.employee,
	)
	settled_reservation = get_holder_settled_reservation_amount(
		holder, exclude_clearance_name=exclude_clearance_name
	)
	opening_gl = get_employee_party_opening_gl_balance(
		petty_account, row.company, row.employee, posting_date
	)
	# Required ops↔GL invariant (may fail when external party GL exists):
	# Employee Party GL Outstanding ?= Available for Settlement + Pending Settlement
	recon_diff = flt(account_gl_balance) - (flt(total_available) + flt(pending))
	# Limit gate (request_service): projected = available + new request ≤ max_balance.
	# Utilization = current Available for Settlement; Excess = max(0, utilization − max).
	limit_utilization = total_available
	remaining_limit = (flt(row.max_balance) - limit_utilization) if row.max_balance is not None else None
	limit_excess = (
		max(0.0, flt(limit_utilization) - flt(row.max_balance)) if row.max_balance is not None else 0.0
	)

	return HolderBalances(
		account_gl_balance=account_gl_balance,
		total_paid_amount=total_paid,
		total_allocated_amount=total_allocated,
		funded_available_amount=funded_available,
		opening_available_amount=opening_available,
		available_amount=total_available,
		pending_clearance_amount=pending,
		settled_amount=settled,
		remaining_limit=remaining_limit,
		opening_gross_amount=opening_stats["opening_gross"],
		opening_previously_settled_amount=opening_stats["opening_previously_settled"],
		opening_remaining_at_cutover=opening_stats["opening_remaining_at_cutover"],
		opening_allocated_amount=opening_stats["opening_allocated"],
		holders_sharing_account=share_count,
		account_is_shared=share_count > 1,
		total_requested_amount=request_stats["total_requested"],
		total_unpaid_amount=request_stats["total_unpaid"],
		draft_reservation_amount=draft_reservation,
		funded_reserved_amount=funded_reserved,
		settled_reservation_amount=settled_reservation,
		gl_debit_turnover=gl_turnover["debit"],
		gl_credit_turnover=gl_turnover["credit"],
		opening_gl_balance=opening_gl,
		reconciliation_difference=recon_diff,
		limit_utilization=limit_utilization,
		limit_excess=limit_excess,
	)


def assert_can_read_holder_context(employee: str | None, company: str | None) -> None:
	"""Deny holder balance/GL context to users who cannot see that employee's PM records."""
	from erpnext_extensions.petty_management.permissions import (
		_is_pm_visibility_unrestricted,
		_user_employee,
	)

	if _is_pm_visibility_unrestricted():
		return
	employee = (employee or "").strip()
	company = (company or "").strip()
	if not employee or not company:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	user = frappe.session.user
	if _user_employee(user) == employee:
		return
	holder_name = get_pm_holder_name(employee, company)
	if holder_name and frappe.has_permission("PM Holder", "read", doc=holder_name):
		return
	for doctype, fields in (
		("PM Request", ("manager_approver", "finance_approver", "ceo_approver")),
		("PM Clearance", ("manager_approver", "finance_approver")),
	):
		for field in fields:
			if not frappe.db.has_column(doctype, field):
				continue
			if frappe.db.exists(doctype, {"employee": employee, "company": company, field: user}):
				return
	from erpnext_extensions.petty_management.services.clearance_finance_review import (
		user_has_clearance_finance_review_role,
	)

	if user_has_clearance_finance_review_role(user):
		return
	frappe.throw(_("Not permitted"), frappe.PermissionError)


def get_holder_context(employee: str | None, company: str | None, posting_date=None) -> dict:
	assert_can_read_holder_context(employee, company)
	holder = get_holder(employee, company, required=False)
	if not holder:
		return {}
	balances = get_holder_balances(holder.name, posting_date=posting_date)
	return {
		"name": holder.name,
		"employee": holder.employee,
		"company": holder.company,
		"petty_cash_account": get_holder_petty_cash_account(holder.name) or holder.petty_cash_account,
		"max_balance": holder.max_balance,
		"default_employee_bank_account": holder.default_employee_bank_account,
		"account_gl_balance": balances.account_gl_balance,
		"current_balance": balances.available_amount,
		"funded_available_amount": balances.funded_available_amount,
		"opening_available_amount": balances.opening_available_amount,
		"total_available_amount": balances.available_amount,
		"pending_clearance_amount": balances.pending_clearance_amount,
		"consumed_amount": balances.settled_amount,
		"total_funded_amount": balances.total_paid_amount,
		"total_allocated_amount": balances.total_allocated_amount,
		"remaining_limit": balances.remaining_limit,
		"opening_gross_amount": balances.opening_gross_amount,
		"opening_previously_settled_amount": balances.opening_previously_settled_amount,
		"opening_remaining_at_cutover": balances.opening_remaining_at_cutover,
		"opening_allocated_amount": balances.opening_allocated_amount,
	}


def get_holder_paid_amount(holder: str) -> float:
	if not frappe.db.has_table("PM Request"):
		return 0.0
	from erpnext_extensions.petty_management.services.funding_queries import sum_submitted_pe_amount

	total = 0.0
	for req_name in frappe.get_all(
		"PM Request",
		filters={"holder": holder, "docstatus": 1},
		pluck="name",
	):
		total += flt(sum_submitted_pe_amount(req_name))
	return total


def get_holder_allocated_amount(holder: str, exclude_clearance_name: str | None = None) -> float:
	"""All reserved funding allocations (PM Request + Opening Advance) for holder."""
	return flt(get_holder_funded_reserved_amount(holder, exclude_clearance_name)) + flt(
		get_holder_opening_reserved_amount(holder, exclude_clearance_name)
	)


def get_holder_funded_reserved_amount(holder: str, exclude_clearance_name: str | None = None) -> float:
	if not frappe.db.has_table("PM Clearance Request Allocation"):
		return 0.0
	from erpnext_extensions.petty_management.services.clearance_reservation import (
		clearance_reserves_pm_request_balance_sql,
		pm_request_allocation_sql_filter,
	)

	res = clearance_reserves_pm_request_balance_sql("cl")
	excl_sql = ""
	params: list = [holder]
	if exclude_clearance_name:
		excl_sql = " AND cl.name != %s "
		params.append(exclude_clearance_name)
	return flt(
		frappe.db.sql(
			f"""
			select coalesce(sum(a.allocated_amount), 0)
			from `tabPM Clearance Request Allocation` a
			inner join `tabPM Request` pr on pr.name = a.pm_request
			inner join `tabPM Clearance` cl on cl.name = a.parent and a.parenttype = 'PM Clearance'
			where pr.holder = %s
				and a.parentfield = 'request_allocations'
				and ifnull(a.is_legacy_row, 0) = 0
				and {pm_request_allocation_sql_filter("a")}
				and {res}
				{excl_sql}
			""",
			tuple(params),
		)[0][0]
	)


def get_holder_opening_reserved_amount(holder: str, exclude_clearance_name: str | None = None) -> float:
	if not frappe.db.has_table("PM Opening Advance"):
		return 0.0
	from erpnext_extensions.petty_management.services.clearance_reservation import (
		clearance_reserves_pm_request_balance_sql,
		opening_allocation_sql_filter,
	)

	res = clearance_reserves_pm_request_balance_sql("cl")
	excl_sql = ""
	params: list = [holder]
	if exclude_clearance_name:
		excl_sql = " AND cl.name != %s "
		params.append(exclude_clearance_name)
	return flt(
		frappe.db.sql(
			f"""
			select coalesce(sum(a.allocated_amount), 0)
			from `tabPM Clearance Request Allocation` a
			inner join `tabPM Opening Advance` oa on oa.name = a.pm_opening_advance
			inner join `tabPM Clearance` cl on cl.name = a.parent and a.parenttype = 'PM Clearance'
			where oa.holder = %s
				and oa.docstatus = 1
				and ifnull(oa.status, '') = 'Submitted'
				and a.parentfield = 'request_allocations'
				and ifnull(a.is_legacy_row, 0) = 0
				and {opening_allocation_sql_filter("a")}
				and {res}
				{excl_sql}
			""",
			tuple(params),
		)[0][0]
	)


def get_holder_opening_balance_stats(
	holder: str, exclude_clearance_name: str | None = None
) -> dict[str, float]:
	from erpnext_extensions.petty_management.services.opening_advance_service import (
		get_opening_advance_available_amount,
		remaining_at_cutover_amount,
		sum_prior_opening_allocations,
	)

	if not holder or not frappe.db.has_table("PM Opening Advance"):
		return {
			"opening_gross": 0.0,
			"opening_previously_settled": 0.0,
			"opening_remaining_at_cutover": 0.0,
			"opening_allocated": 0.0,
			"opening_available": 0.0,
		}
	rows = frappe.get_all(
		"PM Opening Advance",
		filters={"holder": holder, "docstatus": 1, "status": "Submitted"},
		fields=[
			"name",
			"opening_advance_amount",
			"previously_settled_before_migration",
		],
	)
	gross = 0.0
	prev_settled = 0.0
	remaining_cutover = 0.0
	allocated = 0.0
	available = 0.0
	for row in rows:
		gross += flt(row.opening_advance_amount)
		prev_settled += flt(row.previously_settled_before_migration)
		rem = remaining_at_cutover_amount(row.opening_advance_amount, row.previously_settled_before_migration)
		remaining_cutover += rem
		alloc = sum_prior_opening_allocations(row.name, exclude_clearance_name)
		allocated += alloc
		available += get_opening_advance_available_amount(row.name, exclude_clearance_name)
	return {
		"opening_gross": gross,
		"opening_previously_settled": prev_settled,
		"opening_remaining_at_cutover": remaining_cutover,
		"opening_allocated": allocated,
		"opening_available": available,
	}


def get_holder_pending_clearance_amount(holder: str) -> float:
	"""Non-draft clearance expense totals awaiting a submitted settlement JE.

	Draft Clearances are excluded here and reported via
	``get_holder_draft_reservation_amount`` so Draft reservation is never silent.
	"""
	if not frappe.db.has_table("PM Clearance"):
		return 0.0
	# v4.7.2: include docstatus 0 Pending* clearances (approval not yet submitted)
	return flt(
		frappe.db.sql(
			"""
			select coalesce(sum(cl.total_expense_amount), 0)
			from `tabPM Clearance` cl
			where cl.holder = %s
				and ifnull(cl.docstatus, 0) < 2
				and ifnull(cl.status, '') not in ('Cancelled', 'Rejected', 'Draft')
				and (
					(
						cl.docstatus = 1
						and (
							ifnull(cl.journal_entry, '') = ''
							or ifnull((
								select je.docstatus from `tabJournal Entry` je
								where je.name = cl.journal_entry limit 1
							), 0) != 1
						)
					)
					or (
						cl.docstatus = 0
						and (
							ifnull(cl.status, '') in (
								'Pending Approval',
								'Pending Manager Approval',
								'Pending Finance Review'
							)
							or cl.workflow_state in (
								select name from `tabWorkflow State`
								where workflow_state_name in (
									'Pending Manager Approval',
									'Pending Finance Review',
									'Pending Approval'
								)
							)
						)
					)
				)
			""",
			holder,
		)[0][0]
	)


def get_holder_settled_reservation_amount(
	holder: str, exclude_clearance_name: str | None = None
) -> float:
	"""Funded allocations still reserved by Settled clearances (submitted settlement JE).

	Settled clearances continue to reserve paid funding so it cannot be re-allocated.
	"""
	if not frappe.db.has_table("PM Clearance Request Allocation"):
		return 0.0
	from erpnext_extensions.petty_management.services.clearance_reservation import (
		clearance_reserves_pm_request_balance_sql,
		pm_request_allocation_sql_filter,
	)

	res = clearance_reserves_pm_request_balance_sql("cl")
	excl_sql = ""
	params: list = [holder]
	if exclude_clearance_name:
		excl_sql = " AND cl.name != %s "
		params.append(exclude_clearance_name)
	return flt(
		frappe.db.sql(
			f"""
			select coalesce(sum(a.allocated_amount), 0)
			from `tabPM Clearance Request Allocation` a
			inner join `tabPM Request` pr on pr.name = a.pm_request
			inner join `tabPM Clearance` cl on cl.name = a.parent and a.parenttype = 'PM Clearance'
			inner join `tabJournal Entry` je on je.name = cl.journal_entry and je.docstatus = 1
			where pr.holder = %s
				and a.parentfield = 'request_allocations'
				and ifnull(a.is_legacy_row, 0) = 0
				and {pm_request_allocation_sql_filter("a")}
				and {res}
				and cl.docstatus = 1
				and ifnull(cl.status, '') not in ('Cancelled', 'Rejected')
				{excl_sql}
			""",
			tuple(params),
		)[0][0]
	)


def get_holder_draft_reservation_amount(
	holder: str, exclude_clearance_name: str | None = None
) -> float:
	"""Funded PM Request allocations reserved by Draft Clearances only."""
	if not frappe.db.has_table("PM Clearance Request Allocation"):
		return 0.0
	from erpnext_extensions.petty_management.services.clearance_reservation import (
		clearance_reserves_pm_request_balance_sql,
		pm_request_allocation_sql_filter,
	)

	res = clearance_reserves_pm_request_balance_sql("cl")
	excl_sql = ""
	params: list = [holder]
	if exclude_clearance_name:
		excl_sql = " AND cl.name != %s "
		params.append(exclude_clearance_name)
	return flt(
		frappe.db.sql(
			f"""
			select coalesce(sum(a.allocated_amount), 0)
			from `tabPM Clearance Request Allocation` a
			inner join `tabPM Request` pr on pr.name = a.pm_request
			inner join `tabPM Clearance` cl on cl.name = a.parent and a.parenttype = 'PM Clearance'
			where pr.holder = %s
				and a.parentfield = 'request_allocations'
				and ifnull(a.is_legacy_row, 0) = 0
				and {pm_request_allocation_sql_filter("a")}
				and {res}
				and ifnull(cl.status, '') = 'Draft'
				and ifnull(cl.docstatus, 0) = 0
				{excl_sql}
			""",
			tuple(params),
		)[0][0]
	)


def get_holder_request_commitment_stats(holder: str) -> dict[str, float]:
	"""Total Requested / Paid / Unpaid for submitted holder requests (commitment view).

	Unpaid is never treated as funding or employee debt — commitment indicator only.
	Paid uses live submitted Pay PE aggregates (same as Total Funded).
	"""
	if not holder or not frappe.db.has_table("PM Request"):
		return {"total_requested": 0.0, "total_paid": 0.0, "total_unpaid": 0.0}
	from erpnext_extensions.petty_management.services.funding_queries import sum_submitted_pe_amount

	total_requested = 0.0
	total_paid = 0.0
	total_unpaid = 0.0
	for req in frappe.get_all(
		"PM Request",
		filters={"holder": holder, "docstatus": 1},
		fields=["name", "total_requested_amount", "status"],
	):
		status = (req.status or "").strip()
		if status == "Cancelled":
			continue
		requested = flt(req.total_requested_amount)
		paid = flt(sum_submitted_pe_amount(req.name))
		total_requested += requested
		total_paid += paid
		total_unpaid += max(0.0, requested - paid)
	return {
		"total_requested": total_requested,
		"total_paid": total_paid,
		"total_unpaid": total_unpaid,
	}


def get_employee_party_gl_turnover(
	petty_cash_account: str | None,
	company: str | None,
	employee: str | None,
	posting_date=None,
) -> dict[str, float]:
	"""Cumulative Employee Party debit/credit on the petty cash account (is_cancelled=0)."""
	if not petty_cash_account or not company or not (employee or "").strip():
		return {"debit": 0.0, "credit": 0.0}
	as_on = getdate(posting_date or today())
	row = frappe.db.sql(
		"""
		select coalesce(sum(debit), 0), coalesce(sum(credit), 0)
		from `tabGL Entry`
		where account = %s
			and company = %s
			and party_type = 'Employee'
			and party = %s
			and is_cancelled = 0
			and posting_date <= %s
		""",
		(petty_cash_account, company, employee, as_on),
	)[0]
	return {"debit": flt(row[0]), "credit": flt(row[1])}


def get_employee_party_opening_gl_balance(
	petty_cash_account: str | None,
	company: str | None,
	employee: str | None,
	posting_date=None,
) -> float:
	"""Net Employee Party opening GL on the petty cash account (is_opening=Yes, not cancelled)."""
	if not petty_cash_account or not company or not (employee or "").strip():
		return 0.0
	as_on = getdate(posting_date or today())
	return flt(
		frappe.db.sql(
			"""
			select coalesce(sum(debit) - sum(credit), 0)
			from `tabGL Entry`
			where account = %s
				and company = %s
				and party_type = 'Employee'
				and party = %s
				and is_cancelled = 0
				and ifnull(is_opening, 'No') = 'Yes'
				and posting_date <= %s
			""",
			(petty_cash_account, company, employee, as_on),
		)[0][0]
	)


def get_holder_settled_amount(
	holder: str,
	*,
	petty_cash_account: str | None = None,
	company: str | None = None,
	employee: str | None = None,
) -> float:
	"""PM posted settlement: Employee Party credit on petty account from submitted settlement JEs.

	Prefers actual GL party credits (accounting truth). Falls back to Clearance
	``total_expense_amount`` only when GL rows are missing for a submitted JE.
	Excludes draft/cancelled JEs and Cancelled/Rejected clearances. Each JE counted once.
	"""
	if not frappe.db.has_table("PM Clearance"):
		return 0.0
	row = None
	if not (petty_cash_account and company and employee):
		row = frappe.db.get_value(
			"PM Holder", holder, ["petty_cash_account", "company", "employee"], as_dict=True
		)
		if not row:
			return 0.0
		petty_cash_account = resolve_holder_petty_cash_account(
			holder=holder, petty_cash_account=row.petty_cash_account, company=row.company
		)
		company = row.company
		employee = row.employee
	if not petty_cash_account or not company or not employee:
		return 0.0

	# Unique submitted settlement JEs for this holder
	je_names = frappe.db.sql(
		"""
		select distinct cl.journal_entry, cl.total_expense_amount
		from `tabPM Clearance` cl
		inner join `tabJournal Entry` je on je.name = cl.journal_entry and je.docstatus = 1
		where cl.holder = %s
			and cl.docstatus = 1
			and ifnull(cl.status, '') not in ('Cancelled', 'Rejected')
			and ifnull(cl.journal_entry, '') != ''
		""",
		holder,
		as_dict=True,
	)
	total = 0.0
	seen: set[str] = set()
	for je_row in je_names:
		je = (je_row.journal_entry or "").strip()
		if not je or je in seen:
			continue
		seen.add(je)
		party_net_credit = flt(
			frappe.db.sql(
				"""
				select coalesce(sum(credit) - sum(debit), 0)
				from `tabGL Entry`
				where voucher_type = 'Journal Entry'
					and voucher_no = %s
					and account = %s
					and company = %s
					and party_type = 'Employee'
					and party = %s
					and is_cancelled = 0
				""",
				(je, petty_cash_account, company, employee),
			)[0][0]
		)
		if abs(party_net_credit) > 1e-9:
			total += party_net_credit
		else:
			# Submitted JE with no party GL yet (edge): fall back to clearance expense
			total += flt(je_row.total_expense_amount)
	return total
