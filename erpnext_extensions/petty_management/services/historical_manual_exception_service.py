"""Read-only detection of historical manual vouchers outside Petty Management.

This module identifies, classifies, and reports Payment Entries / Journal Entries
that affect PM holders or petty cash accounts. It never writes, links, cancels,
or reclassifies accounting documents, and it never changes PM operational totals.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from erpnext_extensions.petty_management.services.funding_queries import (
	find_pm_requests_for_payment_entry,
)
from erpnext_extensions.petty_management.services.holder_service import (
	get_holder_balances,
	resolve_holder_petty_cash_account,
)
from erpnext_extensions.petty_management.services.report_service import get_holder_rows

CLASS_PM_FUNDING = "Confirmed PM Funding"
CLASS_PM_SETTLEMENT = "Confirmed PM Settlement"
CLASS_EXCEPTION = "Confirmed Exception"
CLASS_ACCOUNT_LEVEL = "Confirmed Exception — Account Level"

CONFIDENCE_CONFIRMED = "Confirmed"
CONFIDENCE_SUSPECTED = "Suspected"
CONFIDENCE_NONE = "None"

_EPS = 0.005
_SUSPECTED_LIMIT = 5


def get_historical_manual_exception_report_data(filters=None):
	_assert_authorized_report_user()
	filters = frappe._dict(filters or {})
	view = (filters.get("view") or "Exception Documents").strip()
	holders = _visible_holders(filters)
	summaries = []
	exceptions = []
	account_level_seen: set[tuple[str, str]] = set()

	for holder in holders:
		summary, holder_exceptions = _holder_scope(holder, filters)
		summaries.append(summary)
		exceptions.extend(holder_exceptions)
		account_key = (holder.company or "", summary.get("petty_cash_account") or "")
		if account_key[0] and account_key[1] and account_key not in account_level_seen:
			account_level_seen.add(account_key)
			exceptions.extend(_account_level_exceptions(account_key[0], account_key[1], filters))

	if view == "Reconciliation Summary":
		return _summary_columns(), summaries
	if view == "Combined":
		return _combined_columns(), _combined_rows(summaries, exceptions)
	return _exception_columns(), exceptions


def _assert_authorized_report_user():
	"""Finance/accounting review only. PM Users cannot list historical GL exceptions."""
	if frappe.session.user == "Administrator":
		return
	roles = set(frappe.get_roles())
	if "System Manager" in roles or "Petty Management Accountant" in roles:
		return
	frappe.throw(_("Not permitted"), frappe.PermissionError)


def _visible_holders(filters):
	if filters.get("holder"):
		holder_name = filters.holder
		if not frappe.has_permission("PM Holder", "read", doc=holder_name):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		row = frappe.db.get_value(
			"PM Holder",
			holder_name,
			["name", "employee", "employee_name", "company", "petty_cash_account", "max_balance"],
			as_dict=True,
		)
		if not row:
			return []
		if filters.get("company") and row.company != filters.company:
			return []
		if filters.get("employee") and row.employee != filters.employee:
			return []
		visible = {h.name for h in get_holder_rows(filters)}
		return [row] if row.name in visible else []
	return get_holder_rows(filters)


def _holder_scope(holder, filters):
	account = resolve_holder_petty_cash_account(
		holder=holder.name,
		petty_cash_account=holder.petty_cash_account,
		company=holder.company,
	)
	balances = get_holder_balances(holder.name)
	vouchers = _party_vouchers(
		company=holder.company,
		account=account,
		employee=holder.employee,
		filters=filters,
	)
	classified = [_classify_voucher(v, holder, account) for v in vouchers]
	if cint(filters.get("include_confirmed_pm")):
		exceptions = classified
	else:
		exceptions = [row for row in classified if str(row["classification"]).startswith("Confirmed Exception")]

	external_debit = sum(
		flt(r["debit"]) for r in classified if str(r["classification"]).startswith("Confirmed Exception")
	)
	external_credit = sum(
		flt(r["credit"]) for r in classified if str(r["classification"]).startswith("Confirmed Exception")
	)
	summary = {
		"row_type": _("Reconciliation Summary"),
		"employee": holder.employee,
		"employee_name": holder.employee_name,
		"holder": holder.name,
		"company": holder.company,
		"petty_cash_account": account,
		"pm_funding": balances.total_paid_amount,
		"pm_settlements": balances.settled_amount,
		"external_manual_debits": external_debit,
		"external_manual_credits": external_credit,
		"opening_balance": balances.opening_gl_balance,
		"current_gl_balance": balances.account_gl_balance,
		"pm_operational_available": balances.available_amount,
		"pending_settlement": balances.pending_clearance_amount,
		"reconciliation_difference": balances.reconciliation_difference,
		"exception_count": sum(
			1 for r in classified if str(r["classification"]).startswith("Confirmed Exception")
		),
		"note": _(
			"External/manual vouchers are outside Petty Management. They are not counted as PM funding or PM settlement and are not auto-linked or auto-corrected."
		),
	}
	return summary, exceptions


def _party_vouchers(*, company, account, employee, filters):
	if not company or not account or not employee:
		return []
	conditions = [
		"gle.company = %(company)s",
		"gle.account = %(account)s",
		"gle.party_type = 'Employee'",
		"gle.party = %(employee)s",
		"gle.voucher_type in ('Payment Entry', 'Journal Entry')",
	]
	params = {"company": company, "account": account, "employee": employee}
	if not cint(filters.get("include_cancelled")):
		conditions.append("gle.is_cancelled = 0")
	if filters.get("from_date"):
		conditions.append("gle.posting_date >= %(from_date)s")
		params["from_date"] = getdate(filters.from_date)
	if filters.get("to_date"):
		conditions.append("gle.posting_date <= %(to_date)s")
		params["to_date"] = getdate(filters.to_date)
	if filters.get("voucher_type"):
		conditions.append("gle.voucher_type = %(voucher_type)s")
		params["voucher_type"] = filters.voucher_type

	return frappe.db.sql(
		f"""
		select
			gle.voucher_type,
			gle.voucher_no,
			min(gle.posting_date) as posting_date,
			gle.company,
			gle.account,
			gle.party_type,
			gle.party,
			sum(gle.debit) as debit,
			sum(gle.credit) as credit,
			max(gle.remarks) as remarks,
			max(gle.is_cancelled) as is_cancelled
		from `tabGL Entry` gle
		where {" and ".join(conditions)}
		group by gle.voucher_type, gle.voucher_no, gle.company, gle.account, gle.party_type, gle.party
		order by min(gle.posting_date), gle.voucher_type, gle.voucher_no
		""",
		params,
		as_dict=True,
	)


def _account_level_exceptions(company, account, filters):
	"""Petty-cash postings with no Employee party. Not attributed to a holder."""
	conditions = [
		"gle.company = %(company)s",
		"gle.account = %(account)s",
		"ifnull(gle.party_type, '') != 'Employee'",
		"gle.voucher_type in ('Payment Entry', 'Journal Entry')",
	]
	params = {"company": company, "account": account}
	if not cint(filters.get("include_cancelled")):
		conditions.append("gle.is_cancelled = 0")
	if filters.get("from_date"):
		conditions.append("gle.posting_date >= %(from_date)s")
		params["from_date"] = getdate(filters.from_date)
	if filters.get("to_date"):
		conditions.append("gle.posting_date <= %(to_date)s")
		params["to_date"] = getdate(filters.to_date)
	if filters.get("voucher_type"):
		conditions.append("gle.voucher_type = %(voucher_type)s")
		params["voucher_type"] = filters.voucher_type

	rows = frappe.db.sql(
		f"""
		select
			gle.voucher_type,
			gle.voucher_no,
			min(gle.posting_date) as posting_date,
			gle.company,
			gle.account,
			ifnull(gle.party_type, '') as party_type,
			ifnull(gle.party, '') as party,
			sum(gle.debit) as debit,
			sum(gle.credit) as credit,
			max(gle.remarks) as remarks,
			max(gle.is_cancelled) as is_cancelled
		from `tabGL Entry` gle
		where {" and ".join(conditions)}
		group by gle.voucher_type, gle.voucher_no, gle.company, gle.account, gle.party_type, gle.party
		order by min(gle.posting_date), gle.voucher_type, gle.voucher_no
		""",
		params,
		as_dict=True,
	)
	out = []
	for voucher in rows:
		classified = _classify_voucher(voucher, holder=None, account=account)
		if str(classified["classification"]).startswith("Confirmed Exception") or cint(
			filters.get("include_confirmed_pm")
		):
			classified["classification"] = CLASS_ACCOUNT_LEVEL
			classified["exception_reason"] = _(
				"Petty cash account posting has no Employee party for a PM holder. It is not attributed to an employee and is not treated as PM funding or settlement."
			)
			out.append(classified)
	return out


def _classify_voucher(voucher, holder, account):
	voucher_type = voucher.voucher_type
	voucher_no = voucher.voucher_no
	debit = flt(voucher.debit)
	credit = flt(voucher.credit)
	amount = abs(debit - credit) if abs(debit - credit) > _EPS else max(debit, credit)
	if debit - credit > _EPS:
		direction = "Debit"
	elif credit - debit > _EPS:
		direction = "Credit"
	else:
		direction = "Zero"
	status = _document_status(voucher_type, voucher_no)
	confirmed_invoices = _confirmed_purchase_invoices(voucher_type, voucher_no)
	invoice_status = _invoice_status_text(confirmed_invoices)
	pm_request = ""
	pm_clearance = ""
	classification = CLASS_EXCEPTION
	reason = ""

	if voucher_type == "Payment Entry":
		pm_request, classification, reason = _classify_payment_entry(voucher_no, holder, account, status)
	elif voucher_type == "Journal Entry":
		pm_clearance, classification, reason = _classify_journal_entry(voucher_no, holder, status)
	else:
		reason = _("Voucher type is outside the PM Request and PM Clearance workflows.")

	suspected = []
	suspected_note = ""
	confidence = CONFIDENCE_NONE
	related_invoice = ""
	if confirmed_invoices:
		confidence = CONFIDENCE_CONFIRMED
		related_invoice = ", ".join(confirmed_invoices)
	elif str(classification).startswith("Confirmed Exception"):
		suspected, suspected_note = _suspected_purchase_invoices(
			company=voucher.company,
			amount=amount,
			posting_date=voucher.posting_date,
			remarks=voucher.remarks or "",
		)
		if suspected:
			confidence = CONFIDENCE_SUSPECTED

	return {
		"row_type": _("Exception Document"),
		"voucher_type": voucher_type,
		"document_no": voucher_no,
		"posting_date": voucher.posting_date,
		"company": voucher.company,
		"employee": holder.employee if holder else "",
		"holder": holder.name if holder else "",
		"party_type": voucher.party_type,
		"party": voucher.party,
		"account": voucher.account or account,
		"amount": amount,
		"debit": debit,
		"credit": credit,
		"direction": direction,
		"related_purchase_invoice": related_invoice,
		"invoice_relationship_confidence": confidence,
		"suspected_purchase_invoices": ", ".join(suspected),
		"suspected_relationship_note": suspected_note,
		"invoice_settlement_status": invoice_status,
		"pm_request": pm_request,
		"pm_clearance": pm_clearance,
		"document_status": status,
		"classification": classification,
		"exception_reason": reason,
		"remarks": voucher.remarks or "",
	}


def _classify_payment_entry(pe_name, holder, account, status):
	linked = find_pm_requests_for_payment_entry(pe_name)
	pm_request = linked[0] if linked else ""
	pe = frappe.db.get_value(
		"Payment Entry",
		pe_name,
		["docstatus", "payment_type", "party_type", "party", "company", "paid_to", "paid_from"],
		as_dict=True,
	)
	if not pe:
		return pm_request, CLASS_EXCEPTION, _("Payment Entry document is missing.")

	if holder and _is_confirmed_pm_funding(pe, holder, account, linked):
		return (
			pm_request,
			CLASS_PM_FUNDING,
			_(
				"Submitted Pay Payment Entry linked to a PM Request for this employee, company, and petty cash account."
			),
		)

	reasons = []
	if not linked:
		reasons.append(_("created outside the PM Request → Payment Entry workflow"))
	else:
		reasons.append(_("linked to a PM Request but does not meet PM funding rules"))
		if pe.payment_type != "Pay":
			reasons.append(_("payment type is {0}").format(pe.payment_type or _("blank")))
		if holder and (pe.party_type != "Employee" or pe.party != holder.employee):
			reasons.append(_("party is not the holder employee"))
		if holder and pe.company != holder.company:
			reasons.append(_("company does not match the holder"))
		if account and pe.paid_to != account:
			reasons.append(_("paid-to account is not the holder petty cash account"))
		if cint(pe.docstatus) != 1:
			reasons.append(_("document is not submitted"))
	if status and status != "Submitted" and _("document is not submitted") not in reasons:
		reasons.append(_("current status is {0}").format(status))
	return (
		pm_request,
		CLASS_EXCEPTION,
		_("Payment Entry exception: {0}. This voucher is not treated as PM funding.").format(
			"; ".join(reasons)
		),
	)


def _is_confirmed_pm_funding(pe, holder, account, linked_requests) -> bool:
	if not linked_requests:
		return False
	if cint(pe.docstatus) != 1:
		return False
	if pe.payment_type != "Pay" or pe.party_type != "Employee":
		return False
	if pe.party != holder.employee or pe.company != holder.company:
		return False
	if not account or pe.paid_to != account:
		return False
	for req_name in linked_requests:
		req = frappe.db.get_value(
			"PM Request",
			req_name,
			["employee", "company", "holder", "docstatus"],
			as_dict=True,
		)
		if not req:
			continue
		if req.employee == holder.employee and req.company == holder.company and cint(req.docstatus) == 1:
			return True
	return False


def _classify_journal_entry(je_name, holder, status):
	clearances = _linked_clearances(je_name)
	pm_clearance = clearances[0] if clearances else ""
	if holder and _is_confirmed_pm_settlement(je_name, holder, clearances):
		return (
			pm_clearance,
			CLASS_PM_SETTLEMENT,
			_("Submitted Journal Entry generated through PM Clearance for this holder."),
		)

	reasons = []
	if not clearances:
		reasons.append(
			_("created outside the PM Clearance → generated settlement Journal Entry workflow")
		)
	else:
		reasons.append(_("linked to a PM Clearance but is not a valid submitted PM settlement"))
		if status != "Submitted":
			reasons.append(_("current status is {0}").format(status or _("unknown")))
	return (
		pm_clearance,
		CLASS_EXCEPTION,
		_("Journal Entry exception: {0}. This voucher is not treated as a PM settlement.").format(
			"; ".join(reasons)
		),
	)


def _linked_clearances(je_name: str) -> list[str]:
	names = set(frappe.get_all("PM Clearance", filters={"journal_entry": je_name}, pluck="name"))
	if frappe.get_meta("Journal Entry").has_field("custom_pm_clearance"):
		custom = (frappe.db.get_value("Journal Entry", je_name, "custom_pm_clearance") or "").strip()
		if custom and frappe.db.exists("PM Clearance", custom):
			names.add(custom)
	return sorted(names)


def _is_confirmed_pm_settlement(je_name, holder, clearances) -> bool:
	if not clearances:
		return False
	if cint(frappe.db.get_value("Journal Entry", je_name, "docstatus")) != 1:
		return False
	for name in clearances:
		cl = frappe.db.get_value(
			"PM Clearance",
			name,
			["holder", "employee", "company", "docstatus", "status", "journal_entry"],
			as_dict=True,
		)
		if not cl:
			continue
		if cint(cl.docstatus) != 1:
			continue
		if (cl.status or "") in ("Cancelled", "Rejected"):
			continue
		if cl.holder == holder.name and cl.employee == holder.employee and cl.company == holder.company:
			return True
	return False


def _document_status(voucher_type, voucher_no) -> str:
	if not frappe.db.exists(voucher_type, voucher_no):
		return _("Missing")
	docstatus = cint(frappe.db.get_value(voucher_type, voucher_no, "docstatus"))
	return {0: _("Draft"), 1: _("Submitted"), 2: _("Cancelled")}.get(docstatus, "")


def _confirmed_purchase_invoices(voucher_type, voucher_no) -> list[str]:
	names: list[str] = []
	if voucher_type == "Payment Entry":
		rows = frappe.get_all(
			"Payment Entry Reference",
			filters={
				"parent": voucher_no,
				"parenttype": "Payment Entry",
				"reference_doctype": "Purchase Invoice",
			},
			pluck="reference_name",
		)
		names.extend(rows)
	elif voucher_type == "Journal Entry":
		meta = frappe.get_meta("Journal Entry Account")
		if meta.has_field("reference_type") and meta.has_field("reference_name"):
			rows = frappe.get_all(
				"Journal Entry Account",
				filters={
					"parent": voucher_no,
					"parenttype": "Journal Entry",
					"reference_type": "Purchase Invoice",
				},
				pluck="reference_name",
			)
			names.extend(rows)
	out = []
	seen = set()
	for name in names:
		name = (name or "").strip()
		if name and name not in seen and frappe.db.exists("Purchase Invoice", name):
			seen.add(name)
			out.append(name)
	return out


def _invoice_status_text(invoice_names: list[str]) -> str:
	parts = []
	for name in invoice_names:
		row = frappe.db.get_value(
			"Purchase Invoice",
			name,
			["status", "outstanding_amount", "grand_total", "docstatus"],
			as_dict=True,
		)
		if not row:
			parts.append(f"{name}: missing")
			continue
		outstanding = flt(row.outstanding_amount)
		grand = flt(row.grand_total)
		if cint(row.docstatus) == 2:
			state = "cancelled"
		elif outstanding <= _EPS:
			state = "settled"
		elif outstanding + _EPS < grand:
			state = "partially settled"
		else:
			state = "outstanding"
		parts.append(f"{name}: {state} (outstanding {outstanding})")
	return "; ".join(parts)


def _suspected_purchase_invoices(*, company, amount, posting_date, remarks):
	"""Amount, date, or remarks matches are never treated as proof."""
	if not company or amount <= _EPS:
		return [], ""
	notes = []
	candidates: list[str] = []

	remark_hits = _invoice_names_in_text(remarks)
	for name in remark_hits:
		if frappe.db.exists("Purchase Invoice", {"name": name, "company": company}):
			candidates.append(name)
	if remark_hits:
		notes.append(_("Invoice name appears in remarks; remarks are not proof of a relationship."))

	amount_rows = frappe.db.sql(
		"""
		select name, posting_date, outstanding_amount, grand_total, status
		from `tabPurchase Invoice`
		where company = %s
			and docstatus = 1
			and (
				abs(ifnull(grand_total, 0) - %s) < %s
				or abs(ifnull(outstanding_amount, 0) - %s) < %s
			)
		order by posting_date desc, name desc
		limit %s
		""",
		(company, amount, _EPS, amount, _EPS, _SUSPECTED_LIMIT + 1),
		as_dict=True,
	)
	extra = 0
	if len(amount_rows) > _SUSPECTED_LIMIT:
		extra = 1
		amount_rows = amount_rows[:_SUSPECTED_LIMIT]
	date_match = False
	for row in amount_rows:
		if row.name not in candidates:
			candidates.append(row.name)
		if posting_date and row.posting_date and getdate(row.posting_date) == getdate(posting_date):
			date_match = True
	if amount_rows:
		notes.append(_("Amount matches one or more Purchase Invoices; amount match alone is not proof."))
	if date_match:
		notes.append(_("Posting date also matches a candidate invoice; date match alone is not proof."))
	if extra:
		notes.append(_("Additional amount-matched invoices exist and were omitted from this list."))
	if not candidates:
		return [], ""
	return candidates[:_SUSPECTED_LIMIT], " ".join(notes)


def _invoice_names_in_text(text: str) -> list[str]:
	import re

	if not text:
		return []
	return re.findall(r"ACC-PINV-\d{4}-\d+", text)


def _summary_columns():
	return [
		{"label": _("Row Type"), "fieldname": "row_type", "fieldtype": "Data", "width": 160},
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
			"width": 180,
		},
		{"label": _("PM Funding"), "fieldname": "pm_funding", "fieldtype": "Currency", "width": 130},
		{"label": _("PM Settlements"), "fieldname": "pm_settlements", "fieldtype": "Currency", "width": 140},
		{
			"label": _("External / Manual Debits"),
			"fieldname": "external_manual_debits",
			"fieldtype": "Currency",
			"width": 160,
		},
		{
			"label": _("External / Manual Credits"),
			"fieldname": "external_manual_credits",
			"fieldtype": "Currency",
			"width": 160,
		},
		{"label": _("Opening Balance"), "fieldname": "opening_balance", "fieldtype": "Currency", "width": 130},
		{
			"label": _("Current GL Balance"),
			"fieldname": "current_gl_balance",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("PM Operational Available"),
			"fieldname": "pm_operational_available",
			"fieldtype": "Currency",
			"width": 170,
		},
		{
			"label": _("Pending Settlement"),
			"fieldname": "pending_settlement",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Reconciliation Difference"),
			"fieldname": "reconciliation_difference",
			"fieldtype": "Currency",
			"width": 170,
		},
		{"label": _("Exception Count"), "fieldname": "exception_count", "fieldtype": "Int", "width": 120},
		{"label": _("Note"), "fieldname": "note", "fieldtype": "Data", "width": 280},
	]


def _exception_columns():
	return [
		{"label": _("Row Type"), "fieldname": "row_type", "fieldtype": "Data", "width": 150},
		{"label": _("Voucher Type"), "fieldname": "voucher_type", "fieldtype": "Data", "width": 120},
		{
			"label": _("Document No"),
			"fieldname": "document_no",
			"fieldtype": "Dynamic Link",
			"options": "voucher_type",
			"width": 160,
		},
		{"label": _("Posting Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 110},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 140,
		},
		{
			"label": _("Employee"),
			"fieldname": "employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 120,
		},
		{"label": _("Party Type"), "fieldname": "party_type", "fieldtype": "Data", "width": 100},
		{"label": _("Party"), "fieldname": "party", "fieldtype": "Data", "width": 120},
		{
			"label": _("Account"),
			"fieldname": "account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 180,
		},
		{"label": _("Amount"), "fieldname": "amount", "fieldtype": "Currency", "width": 130},
		{"label": _("Debit"), "fieldname": "debit", "fieldtype": "Currency", "width": 120},
		{"label": _("Credit"), "fieldname": "credit", "fieldtype": "Currency", "width": 120},
		{"label": _("Debit / Credit"), "fieldname": "direction", "fieldtype": "Data", "width": 110},
		{
			"label": _("Related Purchase Invoice"),
			"fieldname": "related_purchase_invoice",
			"fieldtype": "Data",
			"width": 180,
		},
		{
			"label": _("Invoice Relationship"),
			"fieldname": "invoice_relationship_confidence",
			"fieldtype": "Data",
			"width": 140,
		},
		{
			"label": _("Suspected Purchase Invoices"),
			"fieldname": "suspected_purchase_invoices",
			"fieldtype": "Data",
			"width": 200,
		},
		{
			"label": _("Suspected Relationship Note"),
			"fieldname": "suspected_relationship_note",
			"fieldtype": "Data",
			"width": 260,
		},
		{
			"label": _("Invoice Settlement Status"),
			"fieldname": "invoice_settlement_status",
			"fieldtype": "Data",
			"width": 220,
		},
		{
			"label": _("PM Request"),
			"fieldname": "pm_request",
			"fieldtype": "Link",
			"options": "PM Request",
			"width": 150,
		},
		{
			"label": _("PM Clearance"),
			"fieldname": "pm_clearance",
			"fieldtype": "Link",
			"options": "PM Clearance",
			"width": 170,
		},
		{"label": _("Document Status"), "fieldname": "document_status", "fieldtype": "Data", "width": 120},
		{"label": _("Classification"), "fieldname": "classification", "fieldtype": "Data", "width": 180},
		{"label": _("Exception Reason"), "fieldname": "exception_reason", "fieldtype": "Data", "width": 320},
		{"label": _("Remarks"), "fieldname": "remarks", "fieldtype": "Data", "width": 200},
	]


def _combined_columns():
	cols = _exception_columns()
	extra = [
		{"label": _("PM Funding"), "fieldname": "pm_funding", "fieldtype": "Currency", "width": 130},
		{"label": _("PM Settlements"), "fieldname": "pm_settlements", "fieldtype": "Currency", "width": 140},
		{
			"label": _("External / Manual Debits"),
			"fieldname": "external_manual_debits",
			"fieldtype": "Currency",
			"width": 160,
		},
		{
			"label": _("External / Manual Credits"),
			"fieldname": "external_manual_credits",
			"fieldtype": "Currency",
			"width": 160,
		},
		{"label": _("Opening Balance"), "fieldname": "opening_balance", "fieldtype": "Currency", "width": 130},
		{
			"label": _("Current GL Balance"),
			"fieldname": "current_gl_balance",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("PM Operational Available"),
			"fieldname": "pm_operational_available",
			"fieldtype": "Currency",
			"width": 170,
		},
		{
			"label": _("Reconciliation Difference"),
			"fieldname": "reconciliation_difference",
			"fieldtype": "Currency",
			"width": 170,
		},
	]
	seen = {c["fieldname"] for c in cols}
	for col in extra:
		if col["fieldname"] not in seen:
			cols.append(col)
			seen.add(col["fieldname"])
	return cols


def _combined_rows(summaries, exceptions):
	rows = []
	by_holder = defaultdict(list)
	account_level = []
	for row in exceptions:
		if row.get("holder"):
			by_holder[row["holder"]].append(row)
		else:
			account_level.append(row)
	for summary in summaries:
		rows.append(summary)
		rows.extend(by_holder.get(summary.get("holder"), []))
	rows.extend(account_level)
	return rows
