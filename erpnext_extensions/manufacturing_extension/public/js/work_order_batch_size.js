// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

// Batch Size on the Work Order: offers the batch sizes of the BOM, sets the quantity and previews the
// batch formulation in Required Items. The server applies the same formulation on save.
(function () {
	"use strict";

	const editable = (frm) =>
		(frappe.boot.manufacturing_extension || {}).work_order_batch && frm.doc.docstatus === 0;

	const toFloat = (v) => {
		const n = parseFloat(v);
		return Number.isFinite(n) ? n : 0;
	};

	const getBatchSizes = async (bomName) => {
		const r = await frappe.call({
			method: "frappe.client.get_list",
			args: {
				doctype: "BOM Batch Data",
				parent: "BOM",
				// فقط بچ‌های Active در کمبوباکس Batch Size نمایش داده می‌شوند
				filters: { parent: bomName, parenttype: "BOM", active_batch: 1 },
				fields: ["batch_size"],
				order_by: "idx asc",
				limit_page_length: 0
			}
		});
		return [...new Set((r.message || []).map((d) => String(d.batch_size)).filter((v) => v && v !== "0"))];
	};

	// BOM منبع دیتای بچ: خود bom_no و در غیر این صورت جدیدترین Base BOM فعالِ آیتم که دیتای بچ دارد
	const resolveBatchSource = async (frm) => {
		if (frm.doc.bom_no) {
			const sizes = await getBatchSizes(frm.doc.bom_no);
			if (sizes.length) return { bom: frm.doc.bom_no, sizes };
		}
		if (!frm.doc.production_item) return null;
		const bases = await frappe.db.get_list("BOM", {
			filters: { item: frm.doc.production_item, custom_base_bom: 1, is_active: 1, docstatus: 1 },
			order_by: "modified desc",
			limit: 5
		});
		for (const b of bases || []) {
			const sizes = await getBatchSizes(b.name);
			if (sizes.length) return { bom: b.name, sizes };
		}
		return null;
	};

	const loadBatchSizeOptions = async (frm, keepValue) => {
		// resolved=false یعنی نتوانستیم لیست بچ‌ها را قطعی به‌دست آوریم (خطای شبکه یا
		// پاسخ ناقص). در آن حالت هیچ‌وقت مقدار انتخاب‌شدهٔ کاربر را پاک نمی‌کنیم؛
		// پاک کردن بر اساس یک لیست خالیِ نامطمئن باعث می‌شد انتخاب کاربر هنگام هر
		// refresh (از جمله بعد از Save) بی‌صدا از بین برود و Required Items به حالت
		// خطی BOM برگردد.
		let source = null;
		let resolved = true;
		// the same form object serves the next order that is opened
		const docname = frm.doc.name;
		frm.__batch_source_bom = null;
		try {
			source = frm.doc.bom_no ? await resolveBatchSource(frm) : null;
		} catch (e) {
			resolved = false;
			console.error("Batch source resolution failed", e);
		}
		if (frm.doc.name !== docname) return;
		const sizes = source ? source.sizes : [];
		const current = frm.doc.custom_batch_size ? String(frm.doc.custom_batch_size) : "";

		// مقدار جاری همیشه باید داخل options باشد، وگرنه خود کنترل Select آن را دور می‌ریزد
		const optionList = [""].concat(sizes);
		if (current && !optionList.includes(current)) optionList.push(current);
		frm.set_df_property("custom_batch_size", "options", optionList.join("\n"));

		// Opening a saved order must not change it: there the source is only remembered for a later choice.
		const sourceBom = source ? source.bom : "";
		if (resolved) {
			frm.__batch_source_bom = sourceBom;
			if ((!keepValue || frm.is_new()) && (frm.doc.custom_batch_source_bom || "") !== sourceBom) {
				await frm.set_value("custom_batch_source_bom", sourceBom);
			}
		}

		if (!current) return;
		// فقط وقتی لیست بچ‌ها قطعی است اجازه داریم مقدار را پاک کنیم
		if (!resolved || !sizes.length) return;
		const invalid = !sizes.includes(current);
		if (!keepValue || invalid) await frm.set_value("custom_batch_size", "");
	};

	// ERPNext's own qty handler rebuilds Required Items from the BOM through a
	// server round-trip. frm.set_value() resolves when that trigger STARTS, not
	// when its response lands, so without waiting the linear rebuild arrives
	// after ours and silently overwrites the batch formulation. That is why the
	// first selection showed wrong numbers and a second selection looked fine —
	// the second time qty was unchanged, so no rebuild fired.
	const settle = () => frappe.after_ajax();

	const loadBatchComponents = async (frm) => {
		const batch = toFloat(frm.doc.custom_batch_size);
		const sourceBom = frm.__batch_source_bom || frm.doc.custom_batch_source_bom;
		if (!batch || !sourceBom) return;
		if (frm.doc.custom_batch_source_bom !== sourceBom) {
			await frm.set_value("custom_batch_source_bom", sourceBom);
		}

		const r = await frappe.call({
			method: "frappe.client.get_list",
			args: {
				doctype: "BOM Batch Items",
				parent: "BOM",
				filters: { parent: sourceBom, parenttype: "BOM", batch_size: batch },
				fields: [
					"item_code", "item_name", "description", "qty", "stock_qty", "stock_uom", "uom",
					"rate", "amount", "source_warehouse", "allow_alternative_item", "include_item_in_manufacturing",
					"operation", "operation_row_id"
				],
				order_by: "idx asc",
				limit_page_length: 0
			}
		});
		const comps = r.message || [];
		if (!comps.length) {
			frappe.msgprint(
				__("برای بچ سایز {0} هیچ ردیفی در Batch Components سند {1} وجود ندارد. ابتدا در BOM دکمهٔ Calculate Items را بزنید.", [
					frm.doc.custom_batch_size, frappe.utils.escape_html(sourceBom)
				])
			);
			return;
		}

		// اطلاعات عملیات ردیف‌های فعلی (که ERPNext از bom_no ساخته) را نگه می‌داریم
		const opMap = {};
		for (const r of frm.doc.required_items || []) {
			if (r.item_code && !(r.item_code in opMap)) {
				opMap[r.item_code] = { operation: r.operation, operation_row_id: r.operation_row_id };
			}
		}

		// نام عملیات از جدول Operations خود WO بر اساس ردیف (operation_row_id → idx)
		const opNameByIdx = {};
		for (const o of frm.doc.operations || []) {
			opNameByIdx[o.idx] = o.operation;
		}

		// موجودی در دسترس از Bin (یک‌جا برای همهٔ آیتم‌ها/انبارها)
		const itemCodes = [...new Set(comps.map((c) => c.item_code))];
		const warehouses = [...new Set(
			comps.map((c) => c.source_warehouse || frm.doc.source_warehouse)
				.concat(frm.doc.wip_warehouse ? [frm.doc.wip_warehouse] : [])
				.filter(Boolean)
		)];
		const binMap = {};
		if (itemCodes.length && warehouses.length) {
			try {
				const br = await frappe.call({
					method: "frappe.client.get_list",
					args: {
						doctype: "Bin",
						filters: { item_code: ["in", itemCodes], warehouse: ["in", warehouses] },
						fields: ["item_code", "warehouse", "actual_qty"],
						limit_page_length: 0
					}
				});
				for (const b of br.message || []) binMap[`${b.item_code}|${b.warehouse}`] = toFloat(b.actual_qty);
			} catch (e) {
				console.warn("Bin availability lookup failed", e);
			}
		}

		frm.clear_table("required_items");
		for (const c of comps) {
			const qty = toFloat(c.stock_qty) || toFloat(c.qty);
			const rate = toFloat(c.rate);
			const std = opMap[c.item_code] || {};
			const opRowId = std.operation_row_id || c.operation_row_id;
			const srcWarehouse = c.source_warehouse || frm.doc.source_warehouse;
			frm.add_child("required_items", {
				item_code: c.item_code,
				item_name: c.item_name,
				description: c.description,
				operation: std.operation || c.operation || (opRowId ? opNameByIdx[opRowId] : null),
				operation_row_id: opRowId,
				source_warehouse: srcWarehouse,
				allow_alternative_item: c.allow_alternative_item,
				include_item_in_manufacturing: c.include_item_in_manufacturing,
				required_qty: qty,
				stock_uom: c.stock_uom || c.uom,
				rate: rate,
				amount: rate * qty,
				available_qty_at_source_warehouse: srcWarehouse ? binMap[`${c.item_code}|${srcWarehouse}`] || 0 : 0,
				available_qty_at_wip_warehouse: frm.doc.wip_warehouse ? binMap[`${c.item_code}|${frm.doc.wip_warehouse}`] || 0 : 0
			});
		}
		frm.refresh_field("required_items");
		return comps.length;
	};

	frappe.ui.form.on("Work Order", {
		refresh(frm) {
			if (!editable(frm)) return;
			loadBatchSizeOptions(frm, true);
		},

		async production_item(frm) {
			if (!editable(frm)) return;
			// ERPNext fetches the default BOM itself; choose one only if it found none.
			await settle();
			if (!frm.doc.production_item || frm.doc.bom_no) return;
			let name = null;
			const def = await frappe.db.get_value(
				"BOM",
				{ item: frm.doc.production_item, is_default: 1, is_active: 1, docstatus: 1 },
				"name"
			);
			name = def && def.message && def.message.name;
			if (!name) {
				const list = await frappe.db.get_list("BOM", {
					filters: { item: frm.doc.production_item, is_active: 1, docstatus: 1 },
					order_by: "modified desc",
					limit: 1
				});
				name = list && list.length ? list[0].name : null;
			}
			if (name) await frm.set_value("bom_no", name);
		},

		bom_no(frm) {
			if (!editable(frm)) return;
			loadBatchSizeOptions(frm, false);
		},

		async custom_batch_size(frm) {
			if (!editable(frm)) return;
			const batch = toFloat(frm.doc.custom_batch_size);
			if (!batch) return;
			if (toFloat(frm.doc.qty) !== batch) {
				await frm.set_value("qty", batch);
			}
			await settle();
			const applied = await loadBatchComponents(frm);
			// a straggling response can still land after us; re-apply once if the
			// table was replaced behind our back
			await settle();
			if (applied && (frm.doc.required_items || []).length !== applied) {
				await loadBatchComponents(frm);
			}
		}
	});
})();
