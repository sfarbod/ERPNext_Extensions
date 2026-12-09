# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""GL extraction for configured Account × (optional Cost Center) × (optional Department) rules.

Matching semantics (critical):
  - Account is always mandatory and must match exactly.
  - Blank Department on a rule means DO NOT FILTER on Department (any GL Department matches).
  - Blank Cost Center on a rule means DO NOT FILTER on Cost Center (any GL Cost Center matches).
  - Blank is NOT an exact-empty match against GL Entry dimensions.

Expense Pool aggregation (critical):
  - After rule matching, pools are grouped by concrete GL dimensions:
    (account, department, cost_center).
  - Distinct Cost Centers under the same Account + Department MUST remain
    separate Expense Pool records (never collapsed into a blank rule Cost Center).
  - Distinct Departments under the same Account + Cost Center MUST remain separate.
  - Within each dimension group:
      gross_debit = SUM(debit), gross_credit = SUM(credit),
      net_balance = gross_debit − gross_credit,
      eligible_amount = MAX(net_balance, 0).
  - Only groups with eligible_amount > 0 become Expense Pool rows.
  - Credits offset debits only inside the same dimensional key (never across
    Cost Centers / Departments). Zero/negative nets do not create pools.
  - Optional excluded_source_vouchers (settings) drop those vouchers' GL lines
    before matching; source documents are not modified.

Overlap policy:
  - Active rules whose match-sets can intersect are overlapping.
  - A GL Entry that matches multiple enabled rules is NOT allocated to any pool
    (no silent double-counting). Conflicts are reported; calculation must not be consumable.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import frappe
from frappe.utils import flt

from erpnext_extensions.iran_accounting.fg_cost_allocation.period import ResolvedPeriod


@dataclass
class RuleSpec:
	name: str
	account: str
	cost_center: str
	department: str
	enabled: int = 1
	description: str = ""
	account_control: str = ""


@dataclass
class GLLineSnapshot:
	gl_entry: str
	voucher_type: str
	voucher_no: str
	posting_date: Any
	account: str
	cost_center: str
	department: str
	debit: Decimal
	credit: Decimal
	net_amount: Decimal
	remarks: str = ""


@dataclass
class ExpensePoolSnapshot:
	settings_rule: str
	account: str
	cost_center: str
	department: str
	monthly_debit: Decimal = Decimal("0")
	monthly_credit: Decimal = Decimal("0")
	monthly_net_expense: Decimal = Decimal("0")
	gl_entry_count: int = 0
	lines: list[GLLineSnapshot] = field(default_factory=list)
	account_control: str = ""


@dataclass
class ExtractResult:
	pools: list[ExpensePoolSnapshot]
	excluded_net: Decimal
	matched_net: Decimal
	total_account_net: Decimal
	overlapping_rule_pairs: list[dict] = field(default_factory=list)
	overlapping_gl_entries: list[dict] = field(default_factory=list)
	has_overlap_conflicts: bool = False


def _norm(value) -> str:
	return (value or "").strip()


def dimension_filter_matches(rule_value: str | None, gl_value: str | None) -> bool:
	"""Optional dimension filter: blank rule value → no filter; else exact match on GL value."""
	rule_dim = _norm(rule_value)
	if not rule_dim:
		return True
	return rule_dim == _norm(gl_value)


def rule_matches_gl(
	rule: RuleSpec,
	*,
	account: str,
	cost_center: str | None = "",
	department: str | None = "",
) -> bool:
	"""Return True when GL dimensions satisfy the rule's optional filters."""
	if not rule.account or _norm(rule.account) != _norm(account):
		return False
	if not dimension_filter_matches(rule.department, department):
		return False
	if not dimension_filter_matches(rule.cost_center, cost_center):
		return False
	return True


def rules_can_overlap(a: RuleSpec, b: RuleSpec) -> bool:
	"""True when some concrete GL Entry could match both rules.

	Same Account required. On each optional dimension, either values are equal
	or at least one side is blank (unrestricted).
	"""
	if _norm(a.account) != _norm(b.account):
		return False
	a_cc, b_cc = _norm(a.cost_center), _norm(b.cost_center)
	a_dept, b_dept = _norm(a.department), _norm(b.department)
	cc_ok = (not a_cc) or (not b_cc) or a_cc == b_cc
	dept_ok = (not a_dept) or (not b_dept) or a_dept == b_dept
	# Identical configuration is a duplicate, also treated as overlap/conflict.
	return cc_ok and dept_ok


def detect_overlapping_rules(rules: list[RuleSpec]) -> list[dict]:
	"""Overlap detection among enabled rules (deterministic).

	Groups by Account first so Account×Department grids (thousands of rows) stay O(n)
	per account rather than O(N²) across the full rule set.
	"""
	enabled = [r for r in rules if cint_enabled(r)]
	by_account: dict[str, list[RuleSpec]] = defaultdict(list)
	for r in enabled:
		by_account[_norm(r.account)].append(r)

	pairs: list[dict] = []
	for account, group in by_account.items():
		for i, a in enumerate(group):
			for b in group[i + 1 :]:
				if rules_can_overlap(a, b):
					pairs.append(
						{
							"rule_a": a.name,
							"rule_b": b.name,
							"account": a.account,
							"rule_a_cost_center": a.cost_center or "",
							"rule_a_department": a.department or "",
							"rule_b_cost_center": b.cost_center or "",
							"rule_b_department": b.department or "",
							"reason": "Match sets intersect under optional-dimension semantics",
						}
					)
	return pairs


def cint_enabled(rule: RuleSpec) -> bool:
	return bool(int(rule.enabled or 0))


def assign_gl_lines_to_rules(
	rules: list[RuleSpec], lines: list[GLLineSnapshot]
) -> tuple[dict[str, list[GLLineSnapshot]], list[dict], Decimal, Decimal]:
	"""Assign each GL line to at most one rule.

	Returns:
	  lines_by_rule_name, overlapping_gl_entries, matched_net, unmatched_net
	"""
	enabled = [r for r in rules if cint_enabled(r) and r.account]
	lines_by_rule: dict[str, list[GLLineSnapshot]] = defaultdict(list)
	overlaps: list[dict] = []
	matched_net = Decimal("0")
	unmatched_net = Decimal("0")

	for line in lines:
		hits = [
			r
			for r in enabled
			if rule_matches_gl(
				r,
				account=line.account,
				cost_center=line.cost_center,
				department=line.department,
			)
		]
		if not hits:
			unmatched_net += line.net_amount
			continue
		if len(hits) == 1:
			lines_by_rule[hits[0].name].append(line)
			matched_net += line.net_amount
			continue
		# Ambiguous: do not allocate to any pool (prevent duplicate amounts).
		overlaps.append(
			{
				"gl_entry": line.gl_entry,
				"account": line.account,
				"cost_center": line.cost_center,
				"department": line.department,
				"net_amount": str(line.net_amount),
				"matching_rules": [
					{
						"name": r.name,
						"cost_center": r.cost_center or "",
						"department": r.department or "",
					}
					for r in hits
				],
				"reason": "GL Entry matches multiple overlapping rules; amount withheld from all pools",
			}
		)
		unmatched_net += line.net_amount

	return lines_by_rule, overlaps, matched_net, unmatched_net


def load_enabled_rules(settings_name: str) -> list[RuleSpec]:
	fields = ["name", "account", "cost_center", "department", "enabled", "description"]
	if frappe.get_meta("Expense Account Dimension Rule").has_field("account_control"):
		fields.append("account_control")
	rows = frappe.get_all(
		"Expense Account Dimension Rule",
		filters={"parent": settings_name, "enabled": 1},
		fields=fields,
		order_by="idx asc",
	)
	return [
		RuleSpec(
			name=r.name,
			account=r.account,
			cost_center=r.cost_center or "",
			department=r.department or "",
			enabled=1,
			description=r.description or "",
			account_control=_norm(getattr(r, "account_control", None) or ""),
		)
		for r in rows
		if r.account
	]


def parse_excluded_source_vouchers(raw) -> set[str]:
	"""Parse settings excluded_source_vouchers (one name per line / comma-separated)."""
	out: set[str] = set()
	for part in (raw or "").replace(",", "\n").splitlines():
		name = _norm(part)
		if name:
			out.add(name)
	return out


def extract_pools_for_rules(
	company: str,
	period: ResolvedPeriod,
	rules: list[RuleSpec],
	*,
	excluded_vouchers: set[str] | None = None,
) -> ExtractResult:
	"""Bulk-fetch GL once, then assign lines using optional dimension filters.

	Expense Pool amounts use remaining-debit-only eligibility:
	eligible = MAX(SUM(debit) - SUM(credit), 0) per (account, department, cost_center).
	"""
	if not rules:
		return ExtractResult(
			pools=[],
			excluded_net=Decimal("0"),
			matched_net=Decimal("0"),
			total_account_net=Decimal("0"),
		)

	overlap_pairs = detect_overlapping_rules(rules)
	accounts = sorted({r.account for r in rules if r.account})
	excluded = { _norm(v) for v in (excluded_vouchers or set()) if _norm(v) }
	rows = frappe.db.sql(
		"""
		SELECT
			g.name AS gl_entry,
			g.voucher_type,
			g.voucher_no,
			g.posting_date,
			g.account,
			IFNULL(g.cost_center, '') AS cost_center,
			IFNULL(g.department, '') AS department,
			g.debit,
			g.credit,
			IFNULL(g.remarks, '') AS remarks
		FROM `tabGL Entry` g
		WHERE g.company = %(company)s
		  AND g.account IN %(accounts)s
		  AND g.posting_date BETWEEN %(start)s AND %(end)s
		  AND IFNULL(g.is_cancelled, 0) = 0
		  AND IFNULL(g.is_opening, 'No') != 'Yes'
		ORDER BY g.posting_date, g.creation, g.name
		""",
		{
			"company": company,
			"accounts": tuple(accounts),
			"start": str(period.start_date),
			"end": str(period.end_date),
		},
		as_dict=True,
	)

	snapshots: list[GLLineSnapshot] = []
	total_account_net = Decimal("0")
	voucher_excluded_net = Decimal("0")
	for r in rows:
		debit = Decimal(str(flt(r.debit)))
		credit = Decimal(str(flt(r.credit)))
		net = debit - credit
		voucher_no = _norm(r.voucher_no)
		if excluded and voucher_no in excluded:
			voucher_excluded_net += net
			continue
		total_account_net += net
		snapshots.append(
			GLLineSnapshot(
				gl_entry=r.gl_entry,
				voucher_type=r.voucher_type or "",
				voucher_no=voucher_no,
				posting_date=r.posting_date,
				account=r.account,
				cost_center=_norm(r.cost_center),
				department=_norm(r.department),
				debit=debit,
				credit=credit,
				net_amount=net,
				remarks=r.remarks or "",
			)
		)

	lines_by_rule, overlapping_gl, matched_net, unmatched_net = assign_gl_lines_to_rules(
		rules, snapshots
	)

	pools: list[ExpensePoolSnapshot] = []
	for rule in rules:
		if not cint_enabled(rule):
			continue
		lines = lines_by_rule.get(rule.name, [])
		if not lines:
			continue
		# One rule may match many GL dimension combinations. Aggregate by the
		# concrete GL Account × Department × Cost Center — never collapse
		# distinct Cost Centers (or Departments) into the rule's blank filter.
		pools.extend(build_pools_from_rule_lines(rule, lines))

	has_conflicts = bool(overlap_pairs) or bool(overlapping_gl)
	return ExtractResult(
		pools=pools,
		# Unmatched after filters + voucher exclusions (informational).
		excluded_net=unmatched_net + voucher_excluded_net,
		matched_net=matched_net,
		total_account_net=total_account_net,
		overlapping_rule_pairs=overlap_pairs,
		overlapping_gl_entries=overlapping_gl,
		has_overlap_conflicts=has_conflicts,
	)


def pool_grouping_key(line: GLLineSnapshot) -> tuple[str, str, str]:
	"""Mandatory Expense Pool aggregation key from source GL dimensions."""
	return (_norm(line.account), _norm(line.department), _norm(line.cost_center))


def build_pools_from_rule_lines(rule: RuleSpec, lines: list[GLLineSnapshot]) -> list[ExpensePoolSnapshot]:
	"""Build one Expense Pool per Account × Department × Cost Center group.

	Rule filters select which GL lines belong to the rule. Pool headers use the
	actual GL dimension values so blank rule Cost Center / Department never
	merges distinct GL dimensions into a single pool row.

	Remaining-debit-only: eligible_amount = MAX(gross_debit - gross_credit, 0).
	Groups with eligible_amount == 0 do not create Expense Pool rows (no negative
	or credit-only pools). Gross debit/credit are retained for audit; monthly_net
	expense is the eligible remaining debit balance.
	"""
	if not lines:
		return []

	grouped: dict[tuple[str, str, str], list[GLLineSnapshot]] = defaultdict(list)
	for line in lines:
		grouped[pool_grouping_key(line)].append(line)

	pools: list[ExpensePoolSnapshot] = []
	for account, department, cost_center in sorted(grouped.keys()):
		group_lines = grouped[(account, department, cost_center)]
		gross_debit = sum((line.debit for line in group_lines), Decimal("0"))
		gross_credit = sum((line.credit for line in group_lines), Decimal("0"))
		net_balance = gross_debit - gross_credit
		eligible = net_balance if net_balance > 0 else Decimal("0")
		if eligible <= 0:
			continue
		pool = ExpensePoolSnapshot(
			settings_rule=rule.name,
			account=account,
			cost_center=cost_center,
			department=department,
			lines=list(group_lines),
			gl_entry_count=len(group_lines),
			account_control=rule.account_control or "",
			monthly_debit=gross_debit,
			monthly_credit=gross_credit,
			monthly_net_expense=eligible,
		)
		pools.append(pool)
	return pools
