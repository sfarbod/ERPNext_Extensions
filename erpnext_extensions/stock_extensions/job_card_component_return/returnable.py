# Copyright (c) 2026, ERPNext Extensions contributors
"""Authoritative Job Card returnable quantities (reuse v5.4.1 evidence).

Equation (per Job Card × Item × Batch):

	ISSUED − RETURNED − CONSUMED − COMPONENT_SCRAP − OTHER_CLASSIFIED_WIP_OUTFLOW
	= STILL IN WIP / RETURNABLE

``OTHER`` in evidence covers unclassified WIP outflows; PRODUCT_REJECT /
ORDINARY_SCRAP are tracked separately and are not returnable component stock.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import flt

from erpnext_extensions.iran_accounting.job_card_stock_rebuild.evidence import build_evidence
from erpnext_extensions.manufacturing_extension.returns.standing import load_bundles

# Evidence buckets that move component stock in or out of WIP: evidence field and sign.
_WIP_BUCKETS = {
	"ISSUE": ("issued", 1),
	"RETURN": ("returned", -1),
	"CONSUME": ("consumed", -1),
	"MATERIAL_ISSUE": ("mi_consumed", -1),
	"OTHER": ("other", -1),
}


def _evidence_items(job_card: str) -> list[dict]:
	"""Evidence per item and batch, reading the batches of rows that name them only in a bundle.

	ERPNext's Record Output books consumption that way. Without this the batch looks unconsumed.
	"""
	items = {
		(it.get("item_code") or "", it.get("batch_no") or ""): it
		for it in build_evidence(job_card).get("items") or []
	}
	unbatched = [
		(it, m)
		for (_item, batch), it in items.items()
		if not batch
		for m in it.get("evidence") or []
		if m.get("bucket") in _WIP_BUCKETS and m.get("detail_name")
	]
	if not unbatched:
		return list(items.values())

	bundle_of = dict(
		frappe.get_all(
			"Stock Entry Detail",
			filters={
				"name": ["in", [m["detail_name"] for _it, m in unbatched]],
				"serial_and_batch_bundle": ["is", "set"],
			},
			fields=["name", "serial_and_batch_bundle"],
			as_list=True,
		)
	)
	bundles = load_bundles(bundle_of.values())
	for source, movement in unbatched:
		quantities = defaultdict(float)
		for entry in (bundles.get(bundle_of.get(movement["detail_name"])) or {}).get("rows", ()):
			if entry.batch_no:
				quantities[entry.batch_no] += abs(flt(entry.qty))
		if not quantities:
			continue
		fieldname, sign = _WIP_BUCKETS[movement["bucket"]]
		source["evidence"] = [m for m in source["evidence"] if m is not movement]
		for batch, qty in quantities.items():
			key = (movement["item_code"], batch)
			target = items.setdefault(key, {"item_code": key[0], "batch_no": batch, "evidence": []})
			target["evidence"] = [*target["evidence"], {**movement, "batch_no": batch, "qty": qty}]
			for record, delta in ((source, -qty), (target, qty)):
				record[fieldname] = flt(record.get(fieldname)) + delta
				record["wip_remainder"] = flt(record.get("wip_remainder")) + sign * delta
	return list(items.values())


def get_returnable_by_item_batch(job_card: str) -> dict[tuple[str, str], dict]:
	"""Return map ``(item_code, batch_no) → returnable evidence summary``."""
	if not job_card:
		return {}
	out: dict[tuple[str, str], dict] = {}
	for it in _evidence_items(job_card):
		item = it.get("item_code") or ""
		batch = it.get("batch_no") or ""
		wip_warehouses: set[str] = set()
		return_destinations: set[str] = set()
		jci_names: set[str] = set()
		for m in it.get("evidence") or []:
			if m.get("bucket") == "ISSUE":
				if m.get("t_warehouse"):
					wip_warehouses.add(m["t_warehouse"])
				if m.get("s_warehouse"):
					return_destinations.add(m["s_warehouse"])
				if m.get("job_card_item"):
					jci_names.add(m["job_card_item"])
			elif m.get("bucket") == "RETURN":
				# return source is WIP; destination is original/source warehouse
				if m.get("s_warehouse"):
					wip_warehouses.add(m["s_warehouse"])
				if m.get("t_warehouse"):
					return_destinations.add(m["t_warehouse"])
				if m.get("job_card_item"):
					jci_names.add(m["job_card_item"])
		returnable = max(0.0, flt(it.get("wip_remainder")))
		out[(item, batch)] = {
			"item_code": item,
			"batch_no": batch,
			"issued": flt(it.get("issued")),
			"returned": flt(it.get("returned")),
			"consumed": flt(it.get("consumed")),
			"component_scrap": flt(it.get("component_scrap")),
			"ordinary_scrap": flt(it.get("ordinary_scrap")),
			"product_reject": flt(it.get("product_reject")),
			"other": flt(it.get("other")),
			"still_in_wip": returnable,
			"returnable": returnable,
			"wip_warehouses": wip_warehouses,
			"return_destinations": return_destinations,
			"job_card_items": jci_names,
		}
	return out


def sum_document_return_qty(stock_entry, item_code: str, batch_no: str) -> float:
	"""Sum return qty for item/batch on the Stock Entry being validated."""
	total = 0.0
	for row in stock_entry.get("items") or []:
		if (row.item_code or "") != item_code:
			continue
		if (row.batch_no or "") != (batch_no or ""):
			continue
		total += flt(row.transfer_qty or row.qty)
	return total


def jc_item_codes(job_card: str) -> set[str]:
	return set(
		frappe.get_all("Job Card Item", filters={"parent": job_card}, pluck="item_code") or []
	)


def jc_item_names(job_card: str) -> set[str]:
	return set(frappe.get_all("Job Card Item", filters={"parent": job_card}, pluck="name") or [])


def aggregate_returnable_report(job_card: str) -> list[dict]:
	"""Flat list for diagnostics / canaries."""
	rows = []
	for (_item, _batch), rec in sorted(get_returnable_by_item_batch(job_card).items()):
		rows.append(
			{
				**{k: rec[k] for k in rec if k not in ("wip_warehouses", "return_destinations", "job_card_items")},
				"wip_warehouses": sorted(rec["wip_warehouses"]),
				"return_destinations": sorted(rec["return_destinations"]),
				"job_card_items": sorted(rec["job_card_items"]),
			}
		)
	return rows
