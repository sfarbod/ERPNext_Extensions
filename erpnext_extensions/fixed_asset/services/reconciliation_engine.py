# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Read-only Fixed Asset reconciliation and exception engine (v5.8.26)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate

ET1 = "Purchase Receipt without Fixed Asset"
ET2 = "Fixed Asset without Purchase Receipt"
ET3 = "Asset Category and GL Account Mapping Mismatch"
ET4 = "Fixed Asset Register versus GL Reconciliation"
ET5 = "Depreciation Reconciliation"
ET6 = "Reconciliation Summary"

VIEW_EXCEPTIONS = "Exception Register"
VIEW_SUMMARY = "Reconciliation Summary"
VIEW_REGISTER = "Register vs GL"
VIEW_DEPRECIATION = "Depreciation Reconciliation"

MODE_PERIOD = "Period Movement"
MODE_CUMULATIVE = "Cumulative Balance"

REVIEW_STATUSES = ("Open", "Needs Review", "Explained", "Resolved")
PRIORITIES = ("Critical", "High", "Medium", "Low")


def currency_precision() -> int:
	return cint(frappe.db.get_default("currency_precision")) or 2


def money(value) -> float:
	return flt(value, currency_precision())


def acct_code(account: str | None) -> str:
	if not account:
		return ""
	return str(account).split(" - ")[0]


def exception_key(*parts) -> str:
	return "|".join("" if p is None else str(p) for p in parts)[:140]


def priority_for_amount(amount, *, critical=100_000_000, high=10_000_000, medium=1_000_000) -> str:
	amt = abs(flt(amount))
	if amt >= critical:
		return "Critical"
	if amt >= high:
		return "High"
	if amt >= medium:
		return "Medium"
	return "Low"


def match_receipt_to_assets(item: dict, assets: list[dict]) -> dict:
	"""Match one FA receipt/invoice item to Asset rows. Pure helper for tests."""
	qty = flt(item.get("qty"))
	amount = money(item.get("amount"))
	matched = []
	for asset in assets:
		if item.get("item_row") and asset.get("purchase_receipt_item") == item.get("item_row"):
			matched.append(asset)
			continue
		if item.get("item_row") and asset.get("purchase_invoice_item") == item.get("item_row"):
			matched.append(asset)
			continue
		if asset.get("item_code") and asset.get("item_code") == item.get("item_code"):
			matched.append(asset)
	# Prefer exact item-row matches when present
	row_matches = [
		a
		for a in matched
		if (item.get("item_row") and a.get("purchase_receipt_item") == item.get("item_row"))
		or (item.get("item_row") and a.get("purchase_invoice_item") == item.get("item_row"))
	]
	if row_matches:
		matched = row_matches
	matched_qty = flt(len(matched))
	matched_amount = money(sum(flt(a.get("net_purchase_amount")) for a in matched))
	unmatched_qty = max(qty - matched_qty, 0)
	unmatched_amount = money(amount - matched_amount)
	return {
		"matched_assets": [a.get("name") for a in matched],
		"matched_qty": matched_qty,
		"matched_amount": matched_amount,
		"unmatched_qty": unmatched_qty,
		"unmatched_amount": unmatched_amount,
		"fully_matched": unmatched_qty < 0.0001 and abs(unmatched_amount) < 1,
	}


def classify_asset_without_purchase_receipt(asset: dict, fy_start, sources: dict) -> dict:
	"""Classify an Asset that has no Purchase Receipt. Pure helper for tests."""
	purchase_date = getdate(asset.get("purchase_date")) if asset.get("purchase_date") else None
	fy_start = getdate(fy_start)
	if purchase_date and purchase_date < fy_start:
		return {
			"classification": "Valid opening balance / prior-year Asset",
			"active": False,
			"status": "Explained",
			"priority": "Low",
		}
	if asset.get("purchase_invoice") or sources.get("purchase_invoice"):
		return {
			"classification": "Current-year Asset with alternative acquisition source",
			"active": False,
			"status": "Explained",
			"priority": "Low",
		}
	if sources.get("journal_entry") or sources.get("asset_gl") or sources.get("capitalization"):
		return {
			"classification": "Current-year Asset with alternative acquisition source",
			"active": True,
			"status": "Needs Review",
			"priority": "Medium",
		}
	if sources.get("incomplete"):
		return {
			"classification": "Asset with incomplete source documentation",
			"active": True,
			"status": "Needs Review",
			"priority": "High",
		}
	return {
		"classification": "Current-year Asset with missing purchase reference",
		"active": True,
		"status": "Needs Review",
		"priority": priority_for_amount(asset.get("net_purchase_amount")),
	}


def shared_mapping_is_error(_categories_on_account: int) -> bool:
	"""Shared GL accounts across categories are allowed."""
	return False


class FixedAssetReconciliationEngine:
	def __init__(self, filters: dict | None):
		self.filters = frappe._dict(filters or {})
		self.precision = currency_precision()
		self.company = self.filters.company
		self.mode = self.filters.reconciliation_mode or MODE_PERIOD
		self.view = self.filters.view or VIEW_EXCEPTIONS
		self._resolve_dates()
		self.categories: list[dict] = []
		self.cat_map: dict[str, dict] = {}
		self.assets: list[dict] = []
		self.assets_by_name: dict[str, dict] = {}
		self.assets_by_pr: dict[str, list[dict]] = defaultdict(list)
		self.assets_by_pi: dict[str, list[dict]] = defaultdict(list)
		self.account_categories: dict[str, list[str]] = defaultdict(list)
		self.reviews: dict[str, dict] = {}

	def _resolve_dates(self):
		if not self.company:
			frappe.throw(_("Company is mandatory"))
		fy = self.filters.fiscal_year
		if fy:
			fy_row = frappe.db.get_value(
				"Fiscal Year", fy, ["year_start_date", "year_end_date"], as_dict=True
			)
			if not fy_row:
				frappe.throw(_("Fiscal Year {0} was not found").format(fy))
			self.fy_start = getdate(fy_row.year_start_date)
			self.fy_end = getdate(fy_row.year_end_date)
		else:
			self.fy_start = getdate(self.filters.from_date) if self.filters.from_date else None
			self.fy_end = getdate(self.filters.to_date) if self.filters.to_date else None
		self.to_date = getdate(self.filters.to_date or self.fy_end)
		if self.mode == MODE_CUMULATIVE:
			self.from_date = getdate(self.filters.from_date or self.fy_start)
			if self.fy_start and self.from_date > self.fy_start:
				# Cumulative still needs FY opening; keep user from_date as period start
				# but opening is measured before from_date.
				pass
			if not self.filters.from_date and self.fy_start:
				self.from_date = self.fy_start
		else:
			self.from_date = getdate(self.filters.from_date or self.fy_start)
		if not self.from_date or not self.to_date:
			frappe.throw(_("From Date and To Date are required"))
		if self.from_date > self.to_date:
			frappe.throw(_("From Date cannot be after To Date"))
		if not self.fy_start:
			self.fy_start = self.from_date
		if not self.fy_end:
			self.fy_end = self.to_date

	def load(self):
		self._load_categories()
		self._load_assets()
		self._load_reviews()

	def _load_categories(self):
		rows = frappe.db.sql(
			"""
			select ac.name as asset_category,
			       ac.non_depreciable_category,
			       aca.fixed_asset_account,
			       aca.accumulated_depreciation_account,
			       aca.depreciation_expense_account,
			       aca.capital_work_in_progress_account
			from `tabAsset Category` ac
			inner join `tabAsset Category Account` aca
			        on aca.parent = ac.name and aca.company_name = %s
			order by ac.name
			""",
			self.company,
			as_dict=True,
		)
		if self.filters.asset_category:
			rows = [r for r in rows if r.asset_category == self.filters.asset_category]
		if self.filters.fixed_asset_account:
			rows = [r for r in rows if r.fixed_asset_account == self.filters.fixed_asset_account]
		if self.filters.accumulated_depreciation_account:
			rows = [
				r
				for r in rows
				if r.accumulated_depreciation_account == self.filters.accumulated_depreciation_account
			]
		if self.filters.depreciation_expense_account:
			rows = [
				r
				for r in rows
				if r.depreciation_expense_account == self.filters.depreciation_expense_account
			]
		self.categories = rows
		self.cat_map = {r.asset_category: r for r in rows}
		for r in rows:
			if r.fixed_asset_account:
				self.account_categories[r.fixed_asset_account].append(r.asset_category)
			if r.accumulated_depreciation_account:
				self.account_categories[r.accumulated_depreciation_account].append(r.asset_category)
			if r.depreciation_expense_account:
				self.account_categories[r.depreciation_expense_account].append(r.asset_category)

	def _load_assets(self):
		conditions = ["a.company = %s", "a.docstatus = 1", "a.purchase_date <= %s"]
		values: list[Any] = [self.company, self.to_date]
		if self.filters.asset_category:
			conditions.append("a.asset_category = %s")
			values.append(self.filters.asset_category)
		elif self.cat_map:
			conditions.append("a.asset_category in %s")
			values.append(tuple(self.cat_map))
		self.assets = frappe.db.sql(
			f"""
			select a.name, a.asset_name, a.asset_category, a.company, a.item_code,
			       a.purchase_date, a.available_for_use_date, a.creation,
			       a.gross_purchase_amount, a.net_purchase_amount,
			       a.opening_accumulated_depreciation, a.value_after_depreciation,
			       a.purchase_receipt, a.purchase_receipt_item,
			       a.purchase_invoice, a.purchase_invoice_item,
			       a.status, a.disposal_date, a.calculate_depreciation, a.asset_type
			from `tabAsset` a
			where {" and ".join(conditions)}
			""",
			tuple(values),
			as_dict=True,
		)
		self.assets_by_name = {a.name: a for a in self.assets}
		for a in self.assets:
			if a.purchase_receipt:
				self.assets_by_pr[a.purchase_receipt].append(a)
			if a.purchase_invoice:
				self.assets_by_pi[a.purchase_invoice].append(a)

	def _load_reviews(self):
		if not frappe.db.exists("DocType", "Fixed Asset Reconciliation Review"):
			return
		rows = frappe.db.sql(
			"""
			select exception_key, review_status, assigned_to, review_notes,
			       resolution_reference, resolution_date
			from `tabFixed Asset Reconciliation Review`
			where company = %s
			""",
			self.company,
			as_dict=True,
		)
		self.reviews = {r.exception_key: r for r in rows}

	def _apply_review(self, row: dict) -> dict:
		review = self.reviews.get(row.get("exception_id"))
		row["review_status"] = review.review_status if review else ""
		row["assigned_to"] = review.assigned_to if review else ""
		row["review_notes"] = review.review_notes if review else ""
		row["resolution_reference"] = review.resolution_reference if review else ""
		row["resolution_date"] = review.resolution_date if review else ""
		# Calculated status remains independent of review status.
		return row

	def _blank_row(self) -> dict:
		return {
			"exception_id": "",
			"exception_type": "",
			"priority": "",
			"company": self.company,
			"posting_date": "",
			"asset_id": "",
			"asset_name": "",
			"asset_category": "",
			"item_code": "",
			"purchase_receipt": "",
			"purchase_invoice": "",
			"journal_entry": "",
			"gl_account": "",
			"expected_account": "",
			"actual_account": "",
			"asset_register_amount": None,
			"gl_amount": None,
			"difference_amount": None,
			"description": "",
			"calculated_status": "Open",
			"review_status": "",
			"assigned_to": "",
			"review_notes": "",
			"classification": "",
			"voucher_type": "",
			"voucher_no": "",
			"quantity": None,
			"amount_scope": "Voucher-level exception",
		}

	def _keep(self, row: dict) -> bool:
		if self.filters.exception_type and row.get("exception_type") != self.filters.exception_type:
			if not (
				self.filters.exception_type == ET6 and row.get("exception_type") == ET6
			):
				return False
		if self.filters.priority and row.get("priority") != self.filters.priority:
			return False
		if self.filters.exception_status and row.get("calculated_status") != self.filters.exception_status:
			return False
		return True

	def relevant_accounts(self) -> list[str]:
		accounts = set()
		for c in self.categories:
			for field in (
				"fixed_asset_account",
				"accumulated_depreciation_account",
				"depreciation_expense_account",
				"capital_work_in_progress_account",
			):
				if c.get(field):
					accounts.add(c.get(field))
		return sorted(accounts)

	def gl_balances(self, accounts: list[str]) -> dict[str, dict]:
		if not accounts:
			return {}
		rows = frappe.db.sql(
			"""
			select account,
			       sum(case when posting_date < %s or is_opening = 'Yes' then debit - credit else 0 end) as opening_net,
			       sum(case when posting_date between %s and %s and is_opening = 'No' then debit else 0 end) as period_debit,
			       sum(case when posting_date between %s and %s and is_opening = 'No' then credit else 0 end) as period_credit,
			       sum(case when posting_date <= %s then debit - credit else 0 end) as closing_net
			from `tabGL Entry`
			where company = %s and is_cancelled = 0 and account in %s
			group by account
			""",
			(
				self.from_date,
				self.from_date,
				self.to_date,
				self.from_date,
				self.to_date,
				self.to_date,
				self.company,
				tuple(accounts),
			),
			as_dict=True,
		)
		return {r.account: r for r in rows}

	def register_by_category(self) -> dict[str, dict]:
		from erpnext.accounts.report.asset_depreciations_and_balances.asset_depreciations_and_balances import (
			execute as asset_report,
		)

		_cols, data = asset_report(
			frappe._dict(
				company=self.company,
				from_date=self.from_date,
				to_date=self.to_date,
				group_by="Asset Category",
				asset_category=self.filters.asset_category,
			)
		)
		out = {}
		for row in data or []:
			if row and row.get("asset_category") in self.cat_map:
				out[row["asset_category"]] = row
		return out

	def collect_exceptions(self) -> list[dict]:
		rows = []
		rows.extend(self._type1_purchase_receipts())
		rows.extend(self._type1_purchase_invoices())
		rows.extend(self._type2_assets_without_pr())
		rows.extend(self._type3_mapping())
		reg = self.register_by_category()
		rows.extend(self._type4_register_gl(reg))
		rows.extend(self._type5_depreciation(reg))
		for row in rows:
			self._apply_review(row)
		return [r for r in rows if r.get("active", True) and self._keep(r)]

	def _period_clause(self, alias="pr"):
		if self.mode == MODE_CUMULATIVE:
			return f"{alias}.posting_date <= %s", [self.to_date]
		return f"{alias}.posting_date between %s and %s", [self.from_date, self.to_date]

	def _type1_purchase_receipts(self) -> list[dict]:
		clause, values = self._period_clause("pr")
		items = frappe.db.sql(
			f"""
			select pri.name as item_row, pri.parent as voucher_no, pr.posting_date, pr.supplier,
			       pr.company, pri.item_code, pri.item_name, pri.qty, pri.base_amount as amount,
			       pri.expense_account, pri.asset_category, pri.is_fixed_asset,
			       i.is_fixed_asset as item_is_fixed_asset, i.is_stock_item, i.asset_category as item_category
			from `tabPurchase Receipt Item` pri
			inner join `tabPurchase Receipt` pr on pr.name = pri.parent
			inner join `tabItem` i on i.name = pri.item_code
			where pr.docstatus = 1 and pr.company = %s and {clause}
			  and (ifnull(pri.is_fixed_asset, 0) = 1 or ifnull(i.is_fixed_asset, 0) = 1)
			""",
			tuple([self.company, *values]),
			as_dict=True,
		)
		return self._receipt_exceptions(items, "Purchase Receipt")

	def _type1_purchase_invoices(self) -> list[dict]:
		clause, values = self._period_clause("pi")
		items = frappe.db.sql(
			f"""
			select pii.name as item_row, pii.parent as voucher_no, pi.posting_date, pi.supplier,
			       pi.company, pii.item_code, pii.item_name, pii.qty, pii.base_amount as amount,
			       pii.expense_account, pii.asset_category, pii.is_fixed_asset,
			       i.is_fixed_asset as item_is_fixed_asset, i.is_stock_item, i.asset_category as item_category,
			       pii.purchase_receipt
			from `tabPurchase Invoice Item` pii
			inner join `tabPurchase Invoice` pi on pi.name = pii.parent
			inner join `tabItem` i on i.name = pii.item_code
			where pi.docstatus = 1 and pi.company = %s and {clause}
			  and (ifnull(pii.is_fixed_asset, 0) = 1 or ifnull(i.is_fixed_asset, 0) = 1)
			  and ifnull(pii.purchase_receipt, '') = ''
			""",
			tuple([self.company, *values]),
			as_dict=True,
		)
		return self._receipt_exceptions(items, "Purchase Invoice")

	def _receipt_exceptions(self, items: list[dict], voucher_type: str) -> list[dict]:
		out = []
		# Duplicate candidate index
		dup_index = defaultdict(list)
		for item in items:
			dup_index[(item.supplier, item.item_code, flt(item.qty), money(item.amount))].append(item)

		for item in items:
			if self.filters.asset_category and (item.asset_category or item.item_category) not in (
				self.filters.asset_category,
				None,
				"",
			):
				if (item.asset_category or item.item_category) != self.filters.asset_category:
					continue
			if voucher_type == "Purchase Receipt":
				candidates = self.assets_by_pr.get(item.voucher_no, [])
			else:
				candidates = self.assets_by_pi.get(item.voucher_no, [])
			match = match_receipt_to_assets(item, candidates)
			if match["fully_matched"]:
				continue
			# If the invoice is billed from a PR that already created assets, skip
			if voucher_type == "Purchase Invoice" and item.get("purchase_receipt"):
				pr_match = match_receipt_to_assets(item, self.assets_by_pr.get(item.purchase_receipt, []))
				if pr_match["fully_matched"]:
					continue
			expected_category = item.asset_category or item.item_category or ""
			cat = self.cat_map.get(expected_category) or {}
			unmatched_amount = match["unmatched_amount"] if match["matched_assets"] else money(item.amount)
			if abs(unmatched_amount) < 1 and match["matched_assets"]:
				continue
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("ET1", voucher_type, item.voucher_no, item.item_row),
					"exception_type": ET1,
					"priority": priority_for_amount(unmatched_amount),
					"posting_date": item.posting_date,
					"asset_id": ", ".join(match["matched_assets"]),
					"asset_category": expected_category,
					"item_code": item.item_code,
					"purchase_receipt": item.voucher_no if voucher_type == "Purchase Receipt" else item.get("purchase_receipt") or "",
					"purchase_invoice": item.voucher_no if voucher_type == "Purchase Invoice" else "",
					"gl_account": item.expense_account,
					"expected_account": cat.get("fixed_asset_account") or "",
					"actual_account": item.expense_account,
					"asset_register_amount": match["matched_amount"],
					"gl_amount": money(item.amount),
					"difference_amount": unmatched_amount,
					"quantity": item.qty,
					"voucher_type": voucher_type,
					"voucher_no": item.voucher_no,
					"calculated_status": "Needs Review" if match["matched_assets"] else "Open",
					"classification": "Partial capitalization" if match["matched_assets"] else "No matching Asset",
					"description": (
						f"{voucher_type} {item.voucher_no} item {item.item_code} has unmatched "
						f"qty {match['unmatched_qty']} / amount {unmatched_amount}. "
						f"Supplier {item.supplier}."
					),
					"amount_scope": "Voucher-level exception",
				}
			)
			dups = dup_index[(item.supplier, item.item_code, flt(item.qty), money(item.amount))]
			if len(dups) > 1:
				row["classification"] = "Possible duplicate capitalization / receipt"
				row["priority"] = "Critical" if abs(unmatched_amount) >= 1_000_000 else row["priority"]
				row["description"] += " Another submitted receipt/invoice has the same supplier, item, qty and amount."
			if not item.item_is_fixed_asset and not item.is_fixed_asset:
				continue
			out.append(row)
		return out

	def _type2_assets_without_pr(self) -> list[dict]:
		fy_assets = [
			a
			for a in self.assets
			if not a.purchase_receipt and getdate(a.purchase_date) >= getdate(self.fy_start)
			and getdate(a.purchase_date) <= self.to_date
			and (self.mode == MODE_CUMULATIVE or getdate(a.purchase_date) >= self.from_date)
		]
		if not fy_assets:
			return []
		names = tuple(a.name for a in fy_assets)
		gl_sources = frappe.db.sql(
			"""
			select against_voucher as asset, voucher_type, voucher_no, account, debit, credit
			from `tabGL Entry`
			where company = %s and is_cancelled = 0 and against_voucher in %s
			  and posting_date <= %s
			""",
			(self.company, names, self.to_date),
			as_dict=True,
		)
		source_map = defaultdict(lambda: {"journal_entry": "", "asset_gl": "", "capitalization": ""})
		for g in gl_sources:
			info = source_map[g.asset]
			if g.voucher_type == "Journal Entry":
				info["journal_entry"] = g.voucher_no
			elif g.voucher_type == "Asset":
				info["asset_gl"] = g.voucher_no
			elif g.voucher_type == "Asset Capitalization":
				info["capitalization"] = g.voucher_no
		# Direct Asset GL uses voucher_no = Asset name
		direct = frappe.db.sql(
			"""
			select voucher_no as asset, voucher_type
			from `tabGL Entry`
			where company = %s and is_cancelled = 0 and voucher_type in ('Asset', 'Asset Capitalization')
			  and voucher_no in %s
			""",
			(self.company, names),
			as_dict=True,
		)
		for g in direct:
			if g.voucher_type == "Asset":
				source_map[g.asset]["asset_gl"] = g.asset
			else:
				source_map[g.asset]["capitalization"] = g.asset

		out = []
		for asset in fy_assets:
			sources = dict(source_map.get(asset.name) or {})
			sources["purchase_invoice"] = asset.purchase_invoice
			klass = classify_asset_without_purchase_receipt(asset, self.fy_start, sources)
			if not klass["active"]:
				continue
			if flt(asset.net_purchase_amount) <= 1:
				klass["priority"] = "Low"
			cat = self.cat_map.get(asset.asset_category) or {}
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("ET2", asset.name),
					"exception_type": ET2,
					"priority": klass["priority"],
					"posting_date": asset.purchase_date,
					"asset_id": asset.name,
					"asset_name": asset.asset_name,
					"asset_category": asset.asset_category,
					"item_code": asset.item_code,
					"purchase_invoice": asset.purchase_invoice or "",
					"journal_entry": sources.get("journal_entry") or "",
					"gl_account": cat.get("fixed_asset_account") or "",
					"expected_account": cat.get("fixed_asset_account") or "",
					"asset_register_amount": money(asset.net_purchase_amount),
					"difference_amount": money(asset.net_purchase_amount),
					"calculated_status": klass["status"],
					"classification": klass["classification"],
					"description": (
						f"Asset {asset.name} has no Purchase Receipt. Classification: {klass['classification']}. "
						"A missing current-year receipt link is not by itself proof that capitalization is missing."
					),
					"amount_scope": "Voucher-level exception",
				}
			)
			out.append(row)
		return out

	def _type3_mapping(self) -> list[dict]:
		out = []
		accounts = [c.fixed_asset_account for c in self.categories if c.fixed_asset_account]
		accounts += [c.accumulated_depreciation_account for c in self.categories if c.accumulated_depreciation_account]
		accounts += [c.depreciation_expense_account for c in self.categories if c.depreciation_expense_account]
		accounts = sorted(set(accounts))
		if not accounts:
			return out
		# Linked PR/PI postings for assets in scope
		linked_assets = [a for a in self.assets if a.purchase_receipt or a.purchase_invoice]
		vouchers = sorted({a.purchase_receipt for a in linked_assets if a.purchase_receipt} | {a.purchase_invoice for a in linked_assets if a.purchase_invoice})
		if vouchers:
			gl_rows = frappe.db.sql(
				"""
				select voucher_type, voucher_no, posting_date, account, debit, credit
				from `tabGL Entry`
				where company = %s and is_cancelled = 0 and voucher_no in %s
				  and debit > 0
				""",
				(self.company, tuple(vouchers)),
				as_dict=True,
			)
			gl_by_voucher = defaultdict(list)
			for g in gl_rows:
				gl_by_voucher[g.voucher_no].append(g)
			for asset in linked_assets:
				cat = self.cat_map.get(asset.asset_category)
				if not cat or not cat.fixed_asset_account:
					continue
				voucher = asset.purchase_receipt or asset.purchase_invoice
				for g in gl_by_voucher.get(voucher, []):
					if g.account == cat.fixed_asset_account:
						continue
					# Only flag Fixed Asset / CWIP type unexpected accounts
					acc_type = frappe.get_cached_value("Account", g.account, "account_type")
					if acc_type not in ("Fixed Asset", "Capital Work in Progress", "Expense Account", ""):
						continue
					if acc_type in ("Payable", "Tax", "Stock", "Asset Received But Not Billed"):
						continue
					if g.account == cat.get("capital_work_in_progress_account"):
						continue
					# Ignore non-asset accounts such as stock received but not billed already filtered
					if acc_type != "Fixed Asset" and not (g.account in accounts):
						continue
					row = self._blank_row()
					row.update(
						{
							"exception_id": exception_key("ET3", asset.name, voucher, g.account),
							"exception_type": ET3,
							"priority": priority_for_amount(asset.net_purchase_amount),
							"posting_date": g.posting_date,
							"asset_id": asset.name,
							"asset_name": asset.asset_name,
							"asset_category": asset.asset_category,
							"item_code": asset.item_code,
							"purchase_receipt": asset.purchase_receipt or "",
							"purchase_invoice": asset.purchase_invoice or "",
							"gl_account": g.account,
							"expected_account": cat.fixed_asset_account,
							"actual_account": g.account,
							"asset_register_amount": money(asset.net_purchase_amount),
							"gl_amount": money(g.debit),
							"difference_amount": money(g.debit),
							"voucher_type": g.voucher_type,
							"voucher_no": g.voucher_no,
							"calculated_status": "Open",
							"classification": "Asset acquisition posted to an unexpected account",
							"description": (
								f"Asset {asset.name} category maps to {cat.fixed_asset_account}, "
								f"but {g.voucher_type} {g.voucher_no} posted {g.account}."
							),
						}
					)
					out.append(row)

		# Depreciation account mismatches
		exp_accounts = sorted({c.depreciation_expense_account for c in self.categories if c.depreciation_expense_account})
		accum_accounts = sorted({c.accumulated_depreciation_account for c in self.categories if c.accumulated_depreciation_account})
		if self.assets:
			depr_rows = frappe.db.sql(
				"""
				select gle.against_voucher as asset, gle.account, gle.voucher_type, gle.voucher_no,
				       gle.posting_date, gle.debit, gle.credit
				from `tabGL Entry` gle
				where gle.company = %s and gle.is_cancelled = 0
				  and gle.posting_date between %s and %s
				  and gle.against_voucher in %s
				  and (gle.debit > 0 or gle.credit > 0)
				""",
				(self.company, self.from_date, self.to_date, tuple(self.assets_by_name)),
				as_dict=True,
			)
			for g in depr_rows:
				asset = self.assets_by_name.get(g.asset)
				if not asset:
					continue
				cat = self.cat_map.get(asset.asset_category)
				if not cat:
					continue
				if g.debit > 0 and cat.depreciation_expense_account and g.account != cat.depreciation_expense_account:
					if g.account in exp_accounts or frappe.get_cached_value("Account", g.account, "account_type") == "Depreciation":
						row = self._blank_row()
						row.update(
							{
								"exception_id": exception_key("ET3D", asset.name, g.voucher_no, g.account),
								"exception_type": ET3,
								"priority": "High",
								"posting_date": g.posting_date,
								"asset_id": asset.name,
								"asset_name": asset.asset_name,
								"asset_category": asset.asset_category,
								"journal_entry": g.voucher_no if g.voucher_type == "Journal Entry" else "",
								"gl_account": g.account,
								"expected_account": cat.depreciation_expense_account,
								"actual_account": g.account,
								"gl_amount": money(g.debit),
								"difference_amount": money(g.debit),
								"voucher_type": g.voucher_type,
								"voucher_no": g.voucher_no,
								"calculated_status": "Open",
								"classification": "Depreciation expense posted to an unexpected account",
								"description": f"Depreciation debit for Asset {asset.name} posted to {g.account}.",
							}
						)
						out.append(row)
				if g.credit > 0 and cat.accumulated_depreciation_account and g.account != cat.accumulated_depreciation_account:
					if g.account in accum_accounts or frappe.get_cached_value("Account", g.account, "account_type") == "Accumulated Depreciation":
						row = self._blank_row()
						row.update(
							{
								"exception_id": exception_key("ET3A", asset.name, g.voucher_no, g.account),
								"exception_type": ET3,
								"priority": "High",
								"posting_date": g.posting_date,
								"asset_id": asset.name,
								"asset_name": asset.asset_name,
								"asset_category": asset.asset_category,
								"journal_entry": g.voucher_no if g.voucher_type == "Journal Entry" else "",
								"gl_account": g.account,
								"expected_account": cat.accumulated_depreciation_account,
								"actual_account": g.account,
								"gl_amount": money(g.credit),
								"difference_amount": money(g.credit),
								"voucher_type": g.voucher_type,
								"voucher_no": g.voucher_no,
								"calculated_status": "Open",
								"classification": "Accumulated depreciation posted to an unexpected account",
								"description": f"Accumulated depreciation credit for Asset {asset.name} posted to {g.account}.",
							}
						)
						out.append(row)
		return out

	def _type4_register_gl(self, reg: dict[str, dict]) -> list[dict]:
		out = []
		# Account-level: combine categories sharing the FA / accum account
		fa_accounts = sorted({c.fixed_asset_account for c in self.categories if c.fixed_asset_account})
		accum_accounts = sorted({c.accumulated_depreciation_account for c in self.categories if c.accumulated_depreciation_account})
		gl = self.gl_balances(fa_accounts + accum_accounts)
		for account in fa_accounts:
			cats = [c for c in self.categories if c.fixed_asset_account == account]
			reg_close = 0.0
			reg_open = 0.0
			reg_add = 0.0
			reg_disp = 0.0
			for c in cats:
				r = reg.get(c.asset_category) or {}
				reg_open += flt(r.get("value_as_on_from_date"))
				reg_add += flt(r.get("value_of_new_purchase")) + flt(r.get("adjustment_during_period"))
				reg_disp += (
					flt(r.get("value_of_sold_asset"))
					+ flt(r.get("value_of_scrapped_asset"))
					+ flt(r.get("value_of_capitalized_asset"))
				)
				reg_close += flt(r.get("value_as_on_to_date"))
			g = gl.get(account) or {}
			gl_close = money(g.get("closing_net"))
			diff = money(gl_close - reg_close)
			if abs(diff) < 1:
				continue
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("ET4", "FA", account, self.from_date, self.to_date),
					"exception_type": ET4,
					"priority": priority_for_amount(diff, critical=1_000_000_000, high=10_000_000),
					"posting_date": self.to_date,
					"asset_category": ", ".join(c.asset_category for c in cats),
					"gl_account": account,
					"expected_account": account,
					"actual_account": account,
					"asset_register_amount": money(reg_close),
					"gl_amount": gl_close,
					"difference_amount": diff,
					"calculated_status": "Open",
					"classification": "Account-level gross difference",
					"description": (
						f"Combined Asset Register closing gross {money(reg_close)} vs GL {gl_close} "
						f"for {account}. Opening register {money(reg_open)}, additions {money(reg_add)}, "
						f"disposals {money(reg_disp)}. Shared categories: {len(cats)}."
					),
					"amount_scope": "Account-level reconciliation difference",
					"opening_register": money(reg_open),
					"additions_register": money(reg_add),
					"disposals_register": money(reg_disp),
					"closing_register": money(reg_close),
					"opening_gl": money(g.get("opening_net")),
					"period_debit": money(g.get("period_debit")),
					"period_credit": money(g.get("period_credit")),
					"closing_gl": gl_close,
				}
			)
			out.append(row)
		for account in accum_accounts:
			cats = [c for c in self.categories if c.accumulated_depreciation_account == account]
			reg_close = sum(flt((reg.get(c.asset_category) or {}).get("accumulated_depreciation_as_on_to_date")) for c in cats)
			g = gl.get(account) or {}
			gl_close = money(-flt(g.get("closing_net")))
			diff = money(gl_close - reg_close)
			if abs(diff) < 1:
				continue
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("ET4", "ACCUM", account, self.from_date, self.to_date),
					"exception_type": ET4,
					"priority": priority_for_amount(diff, critical=1_000_000_000, high=10_000_000),
					"posting_date": self.to_date,
					"asset_category": ", ".join(c.asset_category for c in cats),
					"gl_account": account,
					"asset_register_amount": money(reg_close),
					"gl_amount": gl_close,
					"difference_amount": diff,
					"calculated_status": "Open",
					"classification": "Account-level accumulated depreciation difference",
					"description": f"Combined register accum. depr. {money(reg_close)} vs GL {gl_close} for {account}.",
					"amount_scope": "Account-level reconciliation difference",
				}
			)
			out.append(row)

		# GL debit on FA accounts without Asset / linked voucher in period
		if fa_accounts:
			gl_rows = frappe.db.sql(
				"""
				select voucher_type, voucher_no, posting_date, account, debit, credit, against_voucher, is_opening
				from `tabGL Entry`
				where company = %s and is_cancelled = 0 and account in %s
				  and posting_date between %s and %s and is_opening = 'No' and debit > 0
				""",
				(self.company, tuple(fa_accounts), self.from_date, self.to_date),
				as_dict=True,
			)
			for g in gl_rows:
				linked = []
				if g.voucher_type == "Purchase Receipt":
					linked = self.assets_by_pr.get(g.voucher_no) or []
				elif g.voucher_type == "Purchase Invoice":
					linked = self.assets_by_pi.get(g.voucher_no) or []
				elif g.against_voucher and g.against_voucher in self.assets_by_name:
					linked = [self.assets_by_name[g.against_voucher]]
				elif g.voucher_type in ("Asset",) and g.voucher_no in self.assets_by_name:
					linked = [self.assets_by_name[g.voucher_no]]
				if linked:
					continue
				if g.voucher_type == "Journal Entry" and g.against_voucher:
					continue
				row = self._blank_row()
				row.update(
					{
						"exception_id": exception_key("ET4GL", g.voucher_no, g.account, g.debit),
						"exception_type": ET4,
						"priority": priority_for_amount(g.debit),
						"posting_date": g.posting_date,
						"purchase_receipt": g.voucher_no if g.voucher_type == "Purchase Receipt" else "",
						"purchase_invoice": g.voucher_no if g.voucher_type == "Purchase Invoice" else "",
						"journal_entry": g.voucher_no if g.voucher_type == "Journal Entry" else "",
						"gl_account": g.account,
						"actual_account": g.account,
						"gl_amount": money(g.debit),
						"difference_amount": money(g.debit),
						"voucher_type": g.voucher_type,
						"voucher_no": g.voucher_no,
						"calculated_status": "Needs Review",
						"classification": "GL debit without corresponding Asset",
						"description": (
							f"{g.voucher_type} {g.voucher_no} debited {g.account} by {money(g.debit)} "
							"with no linked Asset in the current register scope."
						),
						"amount_scope": "Voucher-level exception",
					}
				)
				out.append(row)
		return out

	def register_gl_rows(self, reg: dict[str, dict] | None = None) -> list[dict]:
		reg = reg or self.register_by_category()
		rows = []
		# Category level
		fa_accounts = sorted({c.fixed_asset_account for c in self.categories if c.fixed_asset_account})
		accum_accounts = sorted({c.accumulated_depreciation_account for c in self.categories if c.accumulated_depreciation_account})
		exp_accounts = sorted({c.depreciation_expense_account for c in self.categories if c.depreciation_expense_account})
		gl = self.gl_balances(fa_accounts + accum_accounts + exp_accounts)
		for c in self.categories:
			r = reg.get(c.asset_category) or {}
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("CAT", c.asset_category),
					"exception_type": ET4,
					"priority": "Low",
					"asset_category": c.asset_category,
					"gl_account": c.fixed_asset_account,
					"expected_account": c.fixed_asset_account,
					"asset_register_amount": money(r.get("value_as_on_to_date")),
					"description": "Category-level Asset Register figures. Compare GL only after combining shared accounts.",
					"calculated_status": "Explained",
					"classification": "Category register row",
					"amount_scope": "Non-additive diagnostic amounts",
					"opening_register": money(r.get("value_as_on_from_date")),
					"additions_register": money(flt(r.get("value_of_new_purchase")) + flt(r.get("adjustment_during_period"))),
					"disposals_register": money(
						flt(r.get("value_of_sold_asset"))
						+ flt(r.get("value_of_scrapped_asset"))
						+ flt(r.get("value_of_capitalized_asset"))
					),
					"closing_register": money(r.get("value_as_on_to_date")),
					"opening_accum_register": money(r.get("accumulated_depreciation_as_on_from_date")),
					"period_depr_register": money(r.get("depreciation_amount_during_the_period")),
					"closing_accum_register": money(r.get("accumulated_depreciation_as_on_to_date")),
					"closing_nbv_register": money(r.get("net_asset_value_as_on_to_date")),
					"shared_account": "Yes" if len(self.account_categories.get(c.fixed_asset_account, [])) > 1 else "No",
				}
			)
			rows.append(row)
		for account in fa_accounts:
			cats = [c.asset_category for c in self.categories if c.fixed_asset_account == account]
			reg_open = sum(flt((reg.get(cat) or {}).get("value_as_on_from_date")) for cat in cats)
			reg_add = sum(
				flt((reg.get(cat) or {}).get("value_of_new_purchase"))
				+ flt((reg.get(cat) or {}).get("adjustment_during_period"))
				for cat in cats
			)
			reg_disp = sum(
				flt((reg.get(cat) or {}).get("value_of_sold_asset"))
				+ flt((reg.get(cat) or {}).get("value_of_scrapped_asset"))
				+ flt((reg.get(cat) or {}).get("value_of_capitalized_asset"))
				for cat in cats
			)
			reg_close = sum(flt((reg.get(cat) or {}).get("value_as_on_to_date")) for cat in cats)
			g = gl.get(account) or {}
			gl_close = money(g.get("closing_net"))
			diff = money(gl_close - reg_close)
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("GLFA", account),
					"exception_type": ET4,
					"priority": "Low" if abs(diff) < 1 else priority_for_amount(diff, critical=1_000_000_000),
					"asset_category": ", ".join(cats),
					"gl_account": account,
					"asset_register_amount": money(reg_close),
					"gl_amount": gl_close,
					"difference_amount": diff,
					"calculated_status": "Resolved" if abs(diff) < 1 else "Open",
					"classification": "Account-level gross reconciliation",
					"description": f"Combined categories on {account}: {', '.join(cats)}",
					"amount_scope": "Account-level reconciliation difference",
					"opening_register": money(reg_open),
					"additions_register": money(reg_add),
					"disposals_register": money(reg_disp),
					"closing_register": money(reg_close),
					"opening_gl": money(g.get("opening_net")),
					"period_debit": money(g.get("period_debit")),
					"period_credit": money(g.get("period_credit")),
					"closing_gl": gl_close,
					"shared_account": "Yes" if len(cats) > 1 else "No",
				}
			)
			rows.append(row)
		return rows

	def _type5_depreciation(self, reg: dict[str, dict]) -> list[dict]:
		out = []
		# Scheduled but unposted
		sched = frappe.db.sql(
			"""
			select ds.name as schedule_row, ds.schedule_date, ds.depreciation_amount, ds.journal_entry,
			       ads.asset, a.asset_name, a.asset_category, je.docstatus as je_docstatus
			from `tabDepreciation Schedule` ds
			inner join `tabAsset Depreciation Schedule` ads on ads.name = ds.parent and ads.docstatus = 1
			inner join `tabAsset` a on a.name = ads.asset and a.docstatus = 1 and a.company = %s
			left join `tabJournal Entry` je on je.name = ds.journal_entry
			where ds.schedule_date between %s and %s
			""",
			(self.company, self.from_date, self.to_date),
			as_dict=True,
		)
		posted_by_asset = defaultdict(float)
		for s in sched:
			if self.filters.asset_category and s.asset_category != self.filters.asset_category:
				continue
			je_ok = s.journal_entry and cint(s.je_docstatus) == 1
			if je_ok:
				posted_by_asset[s.asset] += flt(s.depreciation_amount)
				continue
			if getdate(s.schedule_date) > getdate():
				continue
			cat = self.cat_map.get(s.asset_category) or {}
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("ET5U", s.asset, s.schedule_row),
					"exception_type": ET5,
					"priority": priority_for_amount(s.depreciation_amount),
					"posting_date": s.schedule_date,
					"asset_id": s.asset,
					"asset_name": s.asset_name,
					"asset_category": s.asset_category,
					"journal_entry": s.journal_entry or "",
					"gl_account": cat.get("depreciation_expense_account") or "",
					"expected_account": cat.get("depreciation_expense_account") or "",
					"asset_register_amount": money(s.depreciation_amount),
					"gl_amount": 0,
					"difference_amount": money(s.depreciation_amount),
					"calculated_status": "Open",
					"classification": "Depreciation calculated but not posted",
					"description": (
						f"Schedule {s.schedule_row} for Asset {s.asset} on {s.schedule_date} "
						f"amount {money(s.depreciation_amount)} has no submitted Journal Entry."
					),
					"amount_scope": "Voucher-level exception",
				}
			)
			out.append(row)

		# Amount mismatch: submitted depreciation JE vs schedule
		je_rows = frappe.db.sql(
			"""
			select ds.journal_entry, ds.asset ifnull_asset, ds.depreciation_amount, ads.asset,
			       je.docstatus, je.posting_date
			from `tabDepreciation Schedule` ds
			inner join `tabAsset Depreciation Schedule` ads on ads.name = ds.parent
			inner join `tabJournal Entry` je on je.name = ds.journal_entry
			inner join `tabAsset` a on a.name = ads.asset and a.company = %s
			where ds.schedule_date between %s and %s and ifnull(ds.journal_entry, '') != ''
			""",
			(self.company, self.from_date, self.to_date),
			as_dict=True,
		) if False else []
		# The query above has a dummy; use a clean query:
		je_rows = frappe.db.sql(
			"""
			select ds.journal_entry, ds.depreciation_amount, ads.asset, je.docstatus, je.posting_date,
			       a.asset_category, a.asset_name
			from `tabDepreciation Schedule` ds
			inner join `tabAsset Depreciation Schedule` ads on ads.name = ds.parent and ads.docstatus = 1
			inner join `tabJournal Entry` je on je.name = ds.journal_entry
			inner join `tabAsset` a on a.name = ads.asset and a.company = %s and a.docstatus = 1
			where ds.schedule_date between %s and %s and ifnull(ds.journal_entry, '') != ''
			""",
			(self.company, self.from_date, self.to_date),
			as_dict=True,
		)
		je_names = tuple({r.journal_entry for r in je_rows if r.journal_entry and cint(r.docstatus) == 1})
		gl_by_je = {}
		if je_names:
			gl_sum = frappe.db.sql(
				"""
				select voucher_no, sum(debit) as debit
				from `tabGL Entry`
				where company = %s and is_cancelled = 0 and voucher_no in %s
				group by voucher_no
				""",
				(self.company, je_names),
				as_dict=True,
			)
			gl_by_je = {r.voucher_no: money(r.debit) for r in gl_sum}
		for r in je_rows:
			if cint(r.docstatus) == 2:
				row = self._blank_row()
				row.update(
					{
						"exception_id": exception_key("ET5C", r.asset, r.journal_entry),
						"exception_type": ET5,
						"priority": "Medium",
						"posting_date": r.posting_date,
						"asset_id": r.asset,
						"asset_name": r.asset_name,
						"asset_category": r.asset_category,
						"journal_entry": r.journal_entry,
						"calculated_status": "Needs Review",
						"classification": "Cancelled or reversed depreciation entries",
						"description": f"Depreciation Journal Entry {r.journal_entry} is cancelled.",
						"asset_register_amount": money(r.depreciation_amount),
						"amount_scope": "Voucher-level exception",
					}
				)
				out.append(row)
				continue
			if cint(r.docstatus) != 1:
				continue
			gl_amt = gl_by_je.get(r.journal_entry)
			if gl_amt is None:
				continue
			if abs(gl_amt - money(r.depreciation_amount)) >= 1:
				row = self._blank_row()
				row.update(
					{
						"exception_id": exception_key("ET5M", r.asset, r.journal_entry),
						"exception_type": ET5,
						"priority": "High",
						"posting_date": r.posting_date,
						"asset_id": r.asset,
						"asset_name": r.asset_name,
						"asset_category": r.asset_category,
						"journal_entry": r.journal_entry,
						"asset_register_amount": money(r.depreciation_amount),
						"gl_amount": gl_amt,
						"difference_amount": money(gl_amt - flt(r.depreciation_amount)),
						"calculated_status": "Open",
						"classification": "Difference between calculated and posted depreciation",
						"description": (
							f"Schedule amount {money(r.depreciation_amount)} vs JE/GL debit {gl_amt} "
							f"on {r.journal_entry}."
						),
						"amount_scope": "Voucher-level exception",
					}
				)
				out.append(row)

		# Expense account credits and non-asset debits
		exp_accounts = sorted({c.depreciation_expense_account for c in self.categories if c.depreciation_expense_account})
		if exp_accounts:
			other = frappe.db.sql(
				"""
				select voucher_type, voucher_no, posting_date, account, debit, credit, against_voucher, remarks
				from `tabGL Entry`
				where company = %s and is_cancelled = 0 and account in %s
				  and posting_date between %s and %s and is_opening = 'No'
				  and ifnull(against_voucher, '') = ''
				""",
				(self.company, tuple(exp_accounts), self.from_date, self.to_date),
				as_dict=True,
			)
			for g in other:
				amt = money(flt(g.debit) - flt(g.credit))
				klass = (
					"Non-depreciation credit in depreciation expense account"
					if flt(g.credit) > 0
					else "Non-depreciation transactions affecting depreciation expense accounts"
				)
				row = self._blank_row()
				row.update(
					{
						"exception_id": exception_key("ET5N", g.voucher_no, g.account, amt),
						"exception_type": ET5,
						"priority": priority_for_amount(amt),
						"posting_date": g.posting_date,
						"journal_entry": g.voucher_no if g.voucher_type == "Journal Entry" else "",
						"gl_account": g.account,
						"actual_account": g.account,
						"gl_amount": amt,
						"difference_amount": amt,
						"voucher_type": g.voucher_type,
						"voucher_no": g.voucher_no,
						"calculated_status": "Needs Review",
						"classification": klass,
						"description": (
							f"{g.voucher_type} {g.voucher_no} posted {amt} to {g.account} without an Asset reference. "
							"Credits are not assumed to be depreciation reversals."
						),
						"amount_scope": "Voucher-level exception",
					}
				)
				out.append(row)

		# Category vs GL debit
		for c in self.categories:
			if not c.depreciation_expense_account:
				continue
			reg_depr = money((reg.get(c.asset_category) or {}).get("depreciation_amount_during_the_period"))
			# compared at account level below
			_ = reg_depr
		gl = self.gl_balances(exp_accounts)
		for account in exp_accounts:
			cats = [c.asset_category for c in self.categories if c.depreciation_expense_account == account]
			reg_depr = money(
				sum(flt((reg.get(cat) or {}).get("depreciation_amount_during_the_period")) for cat in cats)
			)
			g = gl.get(account) or {}
			debit = money(g.get("period_debit"))
			credit = money(g.get("period_credit"))
			if abs(debit - reg_depr) < 1 and abs(credit) < 1:
				continue
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("ET5A", account, self.from_date, self.to_date),
					"exception_type": ET5,
					"priority": "High" if abs(debit - reg_depr) >= 1 else "Medium",
					"posting_date": self.to_date,
					"asset_category": ", ".join(cats),
					"gl_account": account,
					"asset_register_amount": reg_depr,
					"gl_amount": debit,
					"difference_amount": money(debit - reg_depr),
					"calculated_status": "Needs Review" if abs(debit - reg_depr) < 1 else "Open",
					"classification": "Category/account depreciation difference",
					"description": (
						f"Register period depreciation {reg_depr} vs GL debit {debit} and credit {credit} "
						f"on {account}. Credits are classified separately and are not Asset depreciation."
					),
					"amount_scope": "Account-level reconciliation difference",
				}
			)
			out.append(row)
		return out

	def depreciation_rows(self, reg: dict[str, dict] | None = None) -> list[dict]:
		reg = reg or self.register_by_category()
		rows = []
		exp_accounts = sorted({c.depreciation_expense_account for c in self.categories if c.depreciation_expense_account})
		gl = self.gl_balances(exp_accounts)
		asset_depr = {}
		if self.assets_by_name:
			linked = frappe.db.sql(
				"""
				select against_voucher as asset, sum(debit) as debit
				from `tabGL Entry`
				where company = %s and is_cancelled = 0
				  and posting_date between %s and %s
				  and against_voucher in %s and debit > 0
				group by against_voucher
				""",
				(self.company, self.from_date, self.to_date, tuple(self.assets_by_name)),
				as_dict=True,
			)
			asset_depr = {r.asset: money(r.debit) for r in linked}
		for c in self.categories:
			r = reg.get(c.asset_category) or {}
			cat_assets = [a.name for a in self.assets if a.asset_category == c.asset_category]
			linked = money(sum(asset_depr.get(n, 0) for n in cat_assets))
			reg_depr = money(r.get("depreciation_amount_during_the_period"))
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("DEPRCAT", c.asset_category),
					"exception_type": ET5,
					"asset_category": c.asset_category,
					"gl_account": c.depreciation_expense_account,
					"asset_register_amount": reg_depr,
					"gl_amount": linked,
					"difference_amount": money(linked - reg_depr),
					"calculated_status": "Resolved" if abs(linked - reg_depr) < 1 else "Open",
					"classification": "Category depreciation",
					"description": "Asset Register period depreciation vs Asset-linked GL debits.",
					"amount_scope": "Non-additive diagnostic amounts",
					"period_depr_register": reg_depr,
				}
			)
			rows.append(row)
		for account in exp_accounts:
			cats = [c.asset_category for c in self.categories if c.depreciation_expense_account == account]
			reg_depr = money(
				sum(flt((reg.get(cat) or {}).get("depreciation_amount_during_the_period")) for cat in cats)
			)
			g = gl.get(account) or {}
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("DEPRACC", account),
					"exception_type": ET5,
					"asset_category": ", ".join(cats),
					"gl_account": account,
					"asset_register_amount": reg_depr,
					"gl_amount": money(g.get("period_debit")),
					"difference_amount": money(flt(g.get("period_debit")) - reg_depr),
					"calculated_status": "Resolved" if abs(flt(g.get("period_debit")) - reg_depr) < 1 else "Open",
					"classification": "Expense account depreciation",
					"description": (
						f"Debit {money(g.get('period_debit'))}, credit {money(g.get('period_credit'))}. "
						"Credits are not treated as Asset depreciation reversals."
					),
					"period_debit": money(g.get("period_debit")),
					"period_credit": money(g.get("period_credit")),
					"amount_scope": "Account-level reconciliation difference",
					"shared_account": "Yes" if len(cats) > 1 else "No",
				}
			)
			rows.append(row)
		return rows

	def summary_payload(self, exceptions: list[dict], reg_rows: list[dict]) -> tuple[list[dict], list[dict]]:
		by_type = defaultdict(lambda: {"count": 0, "amount": 0.0})
		by_priority = defaultdict(lambda: {"count": 0, "amount": 0.0})
		account_diff = 0.0
		voucher_amt = 0.0
		diag_amt = 0.0
		for e in exceptions:
			by_type[e["exception_type"]]["count"] += 1
			by_type[e["exception_type"]]["amount"] += abs(flt(e.get("difference_amount")))
			by_priority[e.get("priority") or "Low"]["count"] += 1
			by_priority[e.get("priority") or "Low"]["amount"] += abs(flt(e.get("difference_amount")))
			scope = e.get("amount_scope")
			if scope == "Account-level reconciliation difference":
				account_diff += abs(flt(e.get("difference_amount")))
			elif scope == "Non-additive diagnostic amounts":
				diag_amt += abs(flt(e.get("difference_amount")))
			else:
				voucher_amt += abs(flt(e.get("difference_amount")))
		unmatched_pr = sum(1 for e in exceptions if e["exception_type"] == ET1)
		assets_no_ref = sum(1 for e in exceptions if e["exception_type"] == ET2)
		mapping = sum(1 for e in exceptions if e["exception_type"] == ET3)
		reg_diff = sum(1 for e in exceptions if e["exception_type"] == ET4)
		depr = sum(1 for e in exceptions if e["exception_type"] == ET5)
		fa_accounts = {c.fixed_asset_account for c in self.categories if c.fixed_asset_account}
		metrics = [
			("Asset Categories", len(self.categories), None),
			("Relevant GL accounts", len(self.relevant_accounts()), None),
			("Submitted Assets", len(self.assets), None),
			("Unmatched Purchase Receipt / Invoice rows", unmatched_pr, by_type[ET1]["amount"]),
			("Assets without identified acquisition references", assets_no_ref, by_type[ET2]["amount"]),
			("Account mapping exceptions", mapping, by_type[ET3]["amount"]),
			("Fixed Asset versus GL differences", reg_diff, by_type[ET4]["amount"]),
			("Depreciation exceptions", depr, by_type[ET5]["amount"]),
			("Account-level reconciliation differences (do not add to voucher totals)", None, account_diff),
			("Voucher-level exceptions (do not add to account totals)", None, voucher_amt),
			("Non-additive diagnostic amounts", None, diag_amt),
		]
		rows = []
		for label, count, amount in metrics:
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("SUM", label),
					"exception_type": ET6,
					"priority": "",
					"description": label,
					"quantity": count,
					"difference_amount": money(amount) if amount is not None else None,
					"calculated_status": "Explained",
					"classification": "Summary metric",
					"amount_scope": "Non-additive diagnostic amounts",
				}
			)
			rows.append(row)
		for pr in PRIORITIES:
			row = self._blank_row()
			row.update(
				{
					"exception_id": exception_key("SUM", pr),
					"exception_type": ET6,
					"priority": pr,
					"description": f"{pr} exceptions",
					"quantity": by_priority[pr]["count"],
					"difference_amount": money(by_priority[pr]["amount"]),
					"calculated_status": "Explained",
					"classification": "Priority total",
					"amount_scope": "Non-additive diagnostic amounts",
				}
			)
			rows.append(row)
		report_summary = [
			{"label": _("Categories"), "value": len(self.categories), "datatype": "Int"},
			{"label": _("Submitted Assets"), "value": len(self.assets), "datatype": "Int"},
			{"label": _("Active Exceptions"), "value": len(exceptions), "datatype": "Int"},
			{"label": _("Account-level Differences"), "value": money(account_diff), "datatype": "Currency"},
			{"label": _("Voucher-level Exceptions"), "value": money(voucher_amt), "datatype": "Currency"},
		]
		del fa_accounts, reg_rows
		return rows, report_summary


def get_columns(view: str) -> list[dict]:
	common = [
		{"label": _("Exception ID"), "fieldname": "exception_id", "fieldtype": "Data", "width": 180},
		{"label": _("Exception Type"), "fieldname": "exception_type", "fieldtype": "Data", "width": 220},
		{"label": _("Priority"), "fieldname": "priority", "fieldtype": "Data", "width": 90},
		{"label": _("Company"), "fieldname": "company", "fieldtype": "Link", "options": "Company", "width": 140},
		{"label": _("Posting Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 110},
		{"label": _("Asset ID"), "fieldname": "asset_id", "fieldtype": "Link", "options": "Asset", "width": 120},
		{"label": _("Asset Name"), "fieldname": "asset_name", "fieldtype": "Data", "width": 160},
		{"label": _("Asset Category"), "fieldname": "asset_category", "fieldtype": "Link", "options": "Asset Category", "width": 180},
		{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 120},
		{"label": _("Purchase Receipt"), "fieldname": "purchase_receipt", "fieldtype": "Link", "options": "Purchase Receipt", "width": 160},
		{"label": _("Purchase Invoice"), "fieldname": "purchase_invoice", "fieldtype": "Link", "options": "Purchase Invoice", "width": 160},
		{"label": _("Journal Entry"), "fieldname": "journal_entry", "fieldtype": "Link", "options": "Journal Entry", "width": 160},
		{"label": _("GL Account"), "fieldname": "gl_account", "fieldtype": "Link", "options": "Account", "width": 200},
		{"label": _("Expected Account"), "fieldname": "expected_account", "fieldtype": "Link", "options": "Account", "width": 200},
		{"label": _("Actual Account"), "fieldname": "actual_account", "fieldtype": "Link", "options": "Account", "width": 200},
		{"label": _("Asset Register Amount"), "fieldname": "asset_register_amount", "fieldtype": "Currency", "width": 150},
		{"label": _("GL Amount"), "fieldname": "gl_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Difference Amount"), "fieldname": "difference_amount", "fieldtype": "Currency", "width": 140},
		{"label": _("Description"), "fieldname": "description", "fieldtype": "Data", "width": 360},
		{"label": _("Calculated Status"), "fieldname": "calculated_status", "fieldtype": "Data", "width": 120},
		{"label": _("Review Status"), "fieldname": "review_status", "fieldtype": "Data", "width": 120},
		{"label": _("Assigned To"), "fieldname": "assigned_to", "fieldtype": "Link", "options": "User", "width": 140},
		{"label": _("Review Notes"), "fieldname": "review_notes", "fieldtype": "Data", "width": 180},
		{"label": _("Classification"), "fieldname": "classification", "fieldtype": "Data", "width": 220},
		{"label": _("Amount Scope"), "fieldname": "amount_scope", "fieldtype": "Data", "width": 200},
	]
	if view == VIEW_SUMMARY:
		return [
			{"label": _("Metric"), "fieldname": "description", "fieldtype": "Data", "width": 420},
			{"label": _("Count"), "fieldname": "quantity", "fieldtype": "Int", "width": 100},
			{"label": _("Amount"), "fieldname": "difference_amount", "fieldtype": "Currency", "width": 160},
			{"label": _("Priority"), "fieldname": "priority", "fieldtype": "Data", "width": 100},
			{"label": _("Amount Scope"), "fieldname": "amount_scope", "fieldtype": "Data", "width": 220},
		]
	if view in (VIEW_REGISTER, VIEW_DEPRECIATION):
		extra = [
			{"label": _("Opening Register"), "fieldname": "opening_register", "fieldtype": "Currency", "width": 140},
			{"label": _("Additions Register"), "fieldname": "additions_register", "fieldtype": "Currency", "width": 140},
			{"label": _("Disposals Register"), "fieldname": "disposals_register", "fieldtype": "Currency", "width": 140},
			{"label": _("Closing Register"), "fieldname": "closing_register", "fieldtype": "Currency", "width": 140},
			{"label": _("Opening Accum. Register"), "fieldname": "opening_accum_register", "fieldtype": "Currency", "width": 150},
			{"label": _("Period Depr. Register"), "fieldname": "period_depr_register", "fieldtype": "Currency", "width": 150},
			{"label": _("Closing Accum. Register"), "fieldname": "closing_accum_register", "fieldtype": "Currency", "width": 150},
			{"label": _("Closing NBV Register"), "fieldname": "closing_nbv_register", "fieldtype": "Currency", "width": 150},
			{"label": _("Opening GL"), "fieldname": "opening_gl", "fieldtype": "Currency", "width": 140},
			{"label": _("Period Debit"), "fieldname": "period_debit", "fieldtype": "Currency", "width": 140},
			{"label": _("Period Credit"), "fieldname": "period_credit", "fieldtype": "Currency", "width": 140},
			{"label": _("Closing GL"), "fieldname": "closing_gl", "fieldtype": "Currency", "width": 140},
			{"label": _("Shared Account"), "fieldname": "shared_account", "fieldtype": "Data", "width": 110},
		]
		return common + extra
	return common


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.company:
		frappe.throw(_("Company is mandatory"))
	if not frappe.has_permission("Asset", "read"):
		frappe.throw(_("Not permitted to read Asset"), frappe.PermissionError)
	engine = FixedAssetReconciliationEngine(filters)
	engine.load()
	view = engine.view
	reg = engine.register_by_category()
	exceptions = engine.collect_exceptions()
	summary_rows, report_summary = engine.summary_payload(exceptions, [])
	if view == VIEW_SUMMARY or filters.exception_type == ET6:
		data = summary_rows
		columns = get_columns(VIEW_SUMMARY)
	elif view == VIEW_REGISTER:
		data = engine.register_gl_rows(reg)
		columns = get_columns(VIEW_REGISTER)
	elif view == VIEW_DEPRECIATION:
		data = engine.depreciation_rows(reg)
		columns = get_columns(VIEW_DEPRECIATION)
	else:
		data = exceptions
		columns = get_columns(VIEW_EXCEPTIONS)
	message = _(
		"Account-level differences, voucher-level exceptions and diagnostic amounts are not additive. "
		"Refresh recalculates from current ERPNext data. Review Status does not clear a calculated discrepancy."
	)
	return columns, data, message, None, report_summary
