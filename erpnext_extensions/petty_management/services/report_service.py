from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from erpnext_extensions.petty_management.services.allocation_service import (
	clearance_eligibility_sql,
	get_pm_request_available_amount,
	get_pm_request_paid_amount,
	sum_prior_pm_request_allocations,
)
from erpnext_extensions.petty_management.services.holder_service import (
	get_holder_balances,
	resolve_holder_petty_cash_account,
)


def get_holder_rows(filters=None):
	"""Holders visible to the current user (permission_query + User Permissions)."""
	filters = frappe._dict(filters or {})
	list_filters: dict = {}
	if filters.get("company"):
		list_filters["company"] = filters.company
	if filters.get("employee"):
		list_filters["employee"] = filters.employee
	return frappe.get_list(
		"PM Holder",
		filters=list_filters,
		fields=["name", "employee", "employee_name", "company", "petty_cash_account", "max_balance"],
		order_by="company, employee",
		limit_page_length=0,
	)


def get_pm_balance_report_data(filters=None):
	"""PM Balance Report — commitment → funding/settlement → GL → limits.

	Invariant (may fail with external party GL):
	Employee Party GL Outstanding ?= Available for Settlement + Pending Settlement.
	Difference is exposed as Reconciliation Difference (never forced to zero).
	"""
	columns = [
		# Group A — Request / Commitment
		{
			"label": _("Employee"),
			"fieldname": "employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 120,
		},
		{
			"label": _("PM Holder"),
			"fieldname": "holder",
			"fieldtype": "Link",
			"options": "PM Holder",
			"width": 150,
		},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 130,
		},
		{
			"label": _("Total Requested"),
			"fieldname": "total_requested_amount",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Total Paid / PM Funded"),
			"fieldname": "total_paid_amount",
			"fieldtype": "Currency",
			"width": 150,
		},
		{
			"label": _("Total Unpaid"),
			"fieldname": "total_unpaid_amount",
			"fieldtype": "Currency",
			"width": 120,
		},
		# Group B — Funding and Settlement (operational)
		{
			"label": _("Total Settled (PM JE)"),
			"fieldname": "total_settled_amount",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Pending Settlement"),
			"fieldname": "pending_settlement_amount",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Draft Reservation"),
			"fieldname": "draft_reservation_amount",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Active Unposted Reservation"),
			"fieldname": "active_unposted_reservation_amount",
			"fieldtype": "Currency",
			"width": 170,
		},
		{
			"label": _("Opening Available"),
			"fieldname": "opening_available_amount",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Available for Settlement"),
			"fieldname": "available_for_settlement",
			"fieldtype": "Currency",
			"width": 150,
		},
		# Group C — Accounting Position
		{
			"label": _("Opening GL Balance"),
			"fieldname": "opening_gl_balance",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("GL Debit Turnover"),
			"fieldname": "gl_debit_turnover",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("GL Credit Turnover"),
			"fieldname": "gl_credit_turnover",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Closing Employee Party GL Outstanding"),
			"fieldname": "employee_party_gl_outstanding",
			"fieldtype": "Currency",
			"width": 180,
		},
		{
			"label": _("Reconciliation Difference"),
			"fieldname": "reconciliation_difference",
			"fieldtype": "Currency",
			"width": 160,
		},
		# Group D — Limit Control
		{
			"label": _("Maximum Advance Limit"),
			"fieldname": "maximum_advance_limit",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Current Limit Utilization"),
			"fieldname": "current_limit_utilization",
			"fieldtype": "Currency",
			"width": 150,
		},
		{
			"label": _("Remaining Limit"),
			"fieldname": "remaining_limit",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Limit Excess"),
			"fieldname": "limit_excess",
			"fieldtype": "Currency",
			"width": 120,
		},
		# Context
		{
			"label": _("Petty Cash Account"),
			"fieldname": "petty_cash_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 160,
		},
		{
			"label": _("Holders on Account"),
			"fieldname": "holders_sharing_account",
			"fieldtype": "Int",
			"width": 110,
		},
	]

	gl_cache: dict[tuple[str, str, str], float] = {}
	data = []
	for holder in get_holder_rows(filters):
		balances = get_holder_balances(holder.name)
		emp = (holder.employee or "").strip()
		resolved_account = resolve_holder_petty_cash_account(
			holder=holder.name,
			petty_cash_account=holder.petty_cash_account,
			company=holder.company,
		)
		gl_key = (holder.company or "", resolved_account or "", emp)
		if gl_key not in gl_cache:
			gl_cache[gl_key] = balances.account_gl_balance
		# Active Unposted Reservation = Draft + Pending (not yet submitted settlement JE).
		# Settled allocations remain in Total Settled and still reserve funding internally.
		active_unposted = max(
			0.0, flt(balances.funded_reserved_amount) - flt(balances.settled_reservation_amount)
		)
		active_reservation = flt(balances.funded_reserved_amount)
		data.append(
			{
				"name": holder.name,
				"employee": holder.employee,
				"employee_name": holder.employee_name,
				"holder": holder.name,
				"company": holder.company,
				"petty_cash_account": resolved_account or holder.petty_cash_account,
				"total_requested_amount": balances.total_requested_amount,
				"total_paid_amount": balances.total_paid_amount,
				"total_unpaid_amount": balances.total_unpaid_amount,
				# Total Paid / Funded are identical (valid submitted Pay PEs only).
				"total_funded_amount": balances.total_paid_amount,
				"total_settled_amount": balances.settled_amount,
				"pending_settlement_amount": balances.pending_clearance_amount,
				"draft_reservation_amount": balances.draft_reservation_amount,
				"active_unposted_reservation_amount": active_unposted,
				"active_reservation_amount": active_reservation,
				"settled_reservation_amount": balances.settled_reservation_amount,
				"opening_available_amount": balances.opening_available_amount,
				"available_for_settlement": balances.available_amount,
				"opening_gl_balance": balances.opening_gl_balance,
				"gl_debit_turnover": balances.gl_debit_turnover,
				"gl_credit_turnover": balances.gl_credit_turnover,
				"employee_party_gl_outstanding": gl_cache[gl_key],
				"reconciliation_difference": balances.reconciliation_difference,
				"maximum_advance_limit": holder.max_balance,
				"current_limit_utilization": balances.limit_utilization,
				"remaining_limit": balances.remaining_limit,
				"limit_excess": balances.limit_excess,
				"holders_sharing_account": balances.holders_sharing_account,
				# Backward-compatible aliases
				"account_gl_balance": gl_cache[gl_key],
				"current_balance": balances.available_amount,
				"funded_available_amount": balances.funded_available_amount,
				"pending_clearance_amount": balances.pending_clearance_amount,
				"consumed_amount": balances.settled_amount,
				"funded_reserved_amount": active_reservation,
				"reserved_amount": active_reservation,
				"max_balance": holder.max_balance,
			}
		)
	return columns, data


def get_pm_opening_advance_availability_report_data(filters=None):
	filters = frappe._dict(filters or {})
	columns = [
		{
			"label": _("PM Opening Advance"),
			"fieldname": "pm_opening_advance",
			"fieldtype": "Link",
			"options": "PM Opening Advance",
			"width": 170,
		},
		{
			"label": _("Opening Source Type"),
			"fieldname": "opening_source_type",
			"fieldtype": "Data",
			"width": 140,
		},
		{"label": _("Reference No"), "fieldname": "reference_no", "fieldtype": "Data", "width": 120},
		{
			"label": _("Holder"),
			"fieldname": "holder",
			"fieldtype": "Link",
			"options": "PM Holder",
			"width": 150,
		},
		{
			"label": _("Employee"),
			"fieldname": "employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 130,
		},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 130,
		},
		{
			"label": _("Petty Cash Account"),
			"fieldname": "petty_cash_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 160,
		},
		{
			"label": _("Opening Advance"),
			"fieldname": "opening_advance_amount",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Previously Settled Before Migration"),
			"fieldname": "previously_settled_before_migration",
			"fieldtype": "Currency",
			"width": 180,
		},
		{
			"label": _("Remaining at Cutover"),
			"fieldname": "remaining_at_cutover",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Allocated in PM"),
			"fieldname": "allocated_in_pm",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Available Opening Balance"),
			"fieldname": "available_opening_balance",
			"fieldtype": "Currency",
			"width": 160,
		},
		{"label": _("Opening Date"), "fieldname": "opening_date", "fieldtype": "Date", "width": 110},
	]
	conditions = ["oa.docstatus = 1", "ifnull(oa.status, '') = 'Submitted'"]
	params: dict = {}
	if filters.get("company"):
		conditions.append("oa.company = %(company)s")
		params["company"] = filters.company
	if filters.get("employee"):
		conditions.append("oa.employee = %(employee)s")
		params["employee"] = filters.employee
	if filters.get("holder"):
		conditions.append("oa.holder = %(holder)s")
		params["holder"] = filters.holder

	from erpnext_extensions.petty_management.services.opening_advance_service import (
		compute_opening_advance_derived_fields,
	)

	rows = frappe.db.sql(
		f"""
		select
			oa.name as pm_opening_advance,
			oa.opening_source_type,
			oa.reference_no,
			oa.holder,
			oa.employee,
			oa.company,
			oa.petty_cash_account,
			oa.opening_advance_amount,
			oa.previously_settled_before_migration,
			oa.opening_date
		from `tabPM Opening Advance` oa
		where {" and ".join(conditions)}
		order by oa.opening_date, oa.name
		""",
		params,
		as_dict=True,
	)
	data = []
	for row in rows:
		derived = compute_opening_advance_derived_fields(row.pm_opening_advance)
		row["remaining_at_cutover"] = derived["remaining_at_cutover"]
		row["allocated_in_pm"] = derived["allocated_in_pm"]
		row["available_opening_balance"] = derived["available_opening_balance"]
		if filters.get("only_available") and flt(row["available_opening_balance"]) <= 0:
			continue
		data.append(row)
	return columns, data


def get_pm_pending_clearance_report_data(filters=None):
	columns = [
		{
			"label": _("Employee"),
			"fieldname": "employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 140,
		},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 160},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 140,
		},
		{
			"label": _("Petty Cash Account"),
			"fieldname": "petty_cash_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 160,
		},
		{
			"label": _("Account GL Balance"),
			"fieldname": "account_gl_balance",
			"fieldtype": "Currency",
			"width": 150,
		},
		{
			"label": _("Holders on Account"),
			"fieldname": "holders_sharing_account",
			"fieldtype": "Int",
			"width": 120,
		},
		{
			"label": _("Holder Available Amount"),
			"fieldname": "current_balance",
			"fieldtype": "Currency",
			"width": 130,
		},
		{
			"label": _("Pending Settlement Amount"),
			"fieldname": "pending_clearance_amount",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Last Clearance Date"),
			"fieldname": "last_clearance_date",
			"fieldtype": "Date",
			"width": 140,
		},
	]

	data = []
	for holder in get_holder_rows(filters):
		balances = get_holder_balances(holder.name)
		if balances.available_amount <= 0 and balances.pending_clearance_amount <= 0:
			continue
		last_dt = frappe.db.sql(
			"""
			select max(transaction_date) from `tabPM Clearance`
			where holder=%s and docstatus=1
			""",
			holder.name,
		)[0][0]
		data.append(
			{
				**holder,
				"account_gl_balance": balances.account_gl_balance,
				"holders_sharing_account": balances.holders_sharing_account,
				"current_balance": balances.available_amount,
				"pending_clearance_amount": balances.pending_clearance_amount,
				"last_clearance_date": last_dt,
			}
		)
	return columns, data


def get_pm_request_availability_report_data(filters=None):
	filters = frappe._dict(filters or {})
	columns = [
		{
			"label": _("PM Request"),
			"fieldname": "pm_request",
			"fieldtype": "Link",
			"options": "PM Request",
			"width": 170,
		},
		{
			"label": _("Employee"),
			"fieldname": "employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 140,
		},
		{
			"label": _("Holder"),
			"fieldname": "holder",
			"fieldtype": "Link",
			"options": "PM Holder",
			"width": 160,
		},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 140,
		},
		{
			"label": _("Petty Cash Account"),
			"fieldname": "petty_cash_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 170,
		},
		{
			"label": _("Payment Entry"),
			"fieldname": "payment_entry",
			"fieldtype": "Link",
			"options": "Payment Entry",
			"width": 160,
		},
		{"label": _("Request Amount"), "fieldname": "request_amount", "fieldtype": "Currency", "width": 130},
		{"label": _("Paid Amount"), "fieldname": "paid_amount", "fieldtype": "Currency", "width": 130},
		{
			"label": _("Reserved / Allocated"),
			"fieldname": "allocated_amount",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Available Amount"),
			"fieldname": "available_amount",
			"fieldtype": "Currency",
			"width": 140,
		},
		{"label": _("Posting Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 110},
	]

	# Same clearance eligibility matrix as Link query / server validation.
	conditions = [clearance_eligibility_sql("pr")]
	params = {}
	if filters.get("company"):
		conditions.append("pr.company = %(company)s")
		params["company"] = filters.company
	if filters.get("employee"):
		conditions.append("pr.employee = %(employee)s")
		params["employee"] = filters.employee
	if filters.get("holder"):
		conditions.append("pr.holder = %(holder)s")
		params["holder"] = filters.holder
	if filters.get("from_date"):
		conditions.append("pr.transaction_date >= %(from_date)s")
		params["from_date"] = filters.from_date
	if filters.get("to_date"):
		conditions.append("pr.transaction_date <= %(to_date)s")
		params["to_date"] = filters.to_date

	rows = frappe.db.sql(
		f"""
		select
			pr.name as pm_request,
			pr.employee,
			pr.holder,
			pr.company,
			h.petty_cash_account,
			pr.payment_entry,
			pr.total_requested_amount as request_amount,
			pr.transaction_date as posting_date
		from `tabPM Request` pr
		left join `tabPM Holder` h on h.name = pr.holder
		where {" and ".join(conditions)}
		order by pr.transaction_date, pr.name
		""",
		params,
		as_dict=True,
	)
	data = []
	for row in rows:
		paid = get_pm_request_paid_amount(row.pm_request)
		allocated = sum_prior_pm_request_allocations(row.pm_request, None)
		available = get_pm_request_available_amount(row.pm_request)
		if filters.get("only_available") and available <= 0:
			continue
		data.append(
			{**row, "paid_amount": paid, "allocated_amount": allocated, "available_amount": available}
		)
	return columns, data


def get_pm_ledger_report_data(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("company"):
		frappe.throw(_("Company is required"))

	columns = [
		{"label": _("Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 100},
		{"label": _("Document Type"), "fieldname": "voucher_type", "fieldtype": "Data", "width": 120},
		{
			"label": _("Document No"),
			"fieldname": "voucher_no",
			"fieldtype": "Dynamic Link",
			"options": "voucher_type",
			"width": 140,
		},
		{"label": _("Debit"), "fieldname": "debit", "fieldtype": "Currency", "width": 100},
		{"label": _("Credit"), "fieldname": "credit", "fieldtype": "Currency", "width": 100},
		{"label": _("Balance"), "fieldname": "balance", "fieldtype": "Currency", "width": 120},
		{
			"label": _("Project"),
			"fieldname": "project",
			"fieldtype": "Link",
			"options": "Project",
			"width": 140,
		},
		{"label": _("Remarks"), "fieldname": "remarks", "fieldtype": "Data", "width": 200},
	]

	holder_filters = {"company": filters.company}
	if filters.get("employee"):
		holder_filters["employee"] = filters.employee
	accounts = frappe.get_all("PM Holder", filters=holder_filters, pluck="petty_cash_account", distinct=True)
	accounts = [a for a in accounts if a]
	if not accounts:
		return columns, []

	from_date = getdate(filters.get("from_date") or "2000-01-01")
	to_date = getdate(filters.get("to_date") or today())
	opening = 0.0
	for account in accounts:
		opening += flt(
			frappe.db.sql(
				"""
				select sum(debit) - sum(credit)
				from `tabGL Entry`
				where account = %s and company = %s and posting_date < %s
				""",
				(account, filters.company, from_date),
			)[0][0]
			or 0
		)

	rows = frappe.db.sql(
		"""
		select posting_date, voucher_type, voucher_no, debit, credit, project, remarks
		from `tabGL Entry`
		where company = %(company)s
			and account in %(accounts)s
			and posting_date between %(from_date)s and %(to_date)s
			and is_cancelled = 0
		order by posting_date, creation, name
		""",
		{
			"company": filters.company,
			"accounts": tuple(accounts),
			"from_date": from_date,
			"to_date": to_date,
		},
		as_dict=True,
	)

	balance = opening
	data = []
	if opening:
		data.append(
			{
				"posting_date": from_date,
				"voucher_type": "",
				"voucher_no": _("Opening"),
				"debit": opening if opening > 0 else 0,
				"credit": -opening if opening < 0 else 0,
				"balance": balance,
				"project": "",
				"remarks": "",
			}
		)
	for row in rows:
		balance += flt(row.debit) - flt(row.credit)
		row["balance"] = balance
		data.append(row)
	return columns, data
