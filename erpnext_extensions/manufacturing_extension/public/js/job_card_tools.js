// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

// Split Job Card: this card keeps the entered qty, a new card takes the remainder.
(() => {
	const enabled = () => (frappe.boot.manufacturing_extension || {}).job_card_tools;

	function is_untouched(doc) {
		return (
			!(doc.time_logs || []).length &&
			!flt(doc.transferred_qty) &&
			!flt(doc.total_completed_qty) &&
			!flt(doc.manufactured_qty) &&
			!flt(doc.process_loss_qty) &&
			!flt(doc.requested_qty) &&
			!(doc.__onload && doc.__onload.has_stock_entry) &&
			!doc.is_corrective_job_card &&
			!doc.is_subcontracted
		);
	}

	frappe.ui.form.on("Job Card", {
		refresh(frm) {
			if (!enabled()) return;
			if (frm.is_new() || frm.doc.docstatus !== 0 || !is_untouched(frm.doc)) return;
			if (!frappe.model.can_create("Job Card")) return;
			frm.add_custom_button(__("Split Job Card"), () => ask_qty(frm));
		},
	});

	function ask_qty(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Please save the Job Card first."));
			return;
		}
		const max = flt(frm.doc.for_quantity);
		frappe.prompt(
			[
				{
					fieldname: "qty",
					fieldtype: "Float",
					label: __("Qty To Manufacture for this Job Card"),
					reqd: 1,
					default: max,
					description: __(
						"Greater than 0 and at most {0}. The remainder goes to a new Job Card with the same specifications.",
						[max]
					),
				},
			],
			({ qty }) => {
				if (flt(qty) <= 0) {
					frappe.msgprint(__("Qty must be greater than zero."));
				} else if (flt(qty) > max) {
					frappe.msgprint(__("Qty cannot be greater than {0}.", [max]));
				} else {
					split(frm, flt(qty));
				}
			},
			__("Split Job Card"),
			__("Split")
		);
	}

	async function split(frm, qty) {
		const { message } = await frappe.call({
			method: "erpnext_extensions.manufacturing_extension.tools.job_card_split.split",
			type: "POST",
			args: { job_card: frm.doc.name, qty },
			freeze: true,
			freeze_message: __("Splitting Job Card…"),
		});
		await frm.reload_doc();
		if (!message || !message.new_job_card) return;
		frappe.msgprint(
			__("Job Card {0} now has {1}; the remaining {2} went to new Job Card {3}.", [
				frappe.utils.escape_html(frm.doc.name),
				message.qty,
				message.remaining,
				frappe.utils.get_form_link("Job Card", message.new_job_card, true),
			])
		);
	}
})();

// Correct outputs, completed quantities and employees of a submitted Job Card.
(() => {
	const METHOD = "erpnext_extensions.manufacturing_extension.tools.job_card_edit";
	const BUTTON = "اصلاح خروجی، مقدار تکمیل‌شده و کارمند";
	const types = "Scrap\nCo-Product\nBy-Product\nAdditional Finished Good";
	const escape = value => frappe.utils.escape_html(String(value ?? ""));
	const load = job_card => frappe.call({method: `${METHOD}.load`, type: "GET", args: {job_card}});

	frappe.ui.form.on("Job Card", {
		refresh(frm) {
			if (!(frappe.boot.manufacturing_extension || {}).job_card_tools) return;
			if (frm.doc.docstatus !== 1 || frm.doc.is_subcontracted) return;
			if (!frappe.user.has_role("System Manager")) return;
			// The server says why a card cannot be corrected when the editor is opened.
			frm.add_custom_button(BUTTON, () => openEditor(frm));
		}
	});

	async function openEditor(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint("ابتدا تغییرات ذخیره‌نشدهٔ فرم اصلی را ذخیره یا صفحه را دوباره بارگذاری کنید.");
			return;
		}
		const response = await load(frm.doc.name);
		const data = response.message;
		if (!data?.allowed) {
			frappe.msgprint(escape(data?.blocked) || "در حال حاضر اصلاح مجاز نیست.");
			return;
		}
		const bomInfo = data.bom_rows.map(b => `${escape(b.name)} — ${escape(b.item_code)} — ${escape(b.secondary_item_type)} — ${escape(b.valuation_type)}`).join("<br>");
		const warning = data.draft_manufactures.length
			? `<p class="text-danger">پیش‌نویس‌های ${data.draft_manufactures.map(escape).join("، ")} پس از اصلاح باید حذف و از جاب‌کارد دوباره ساخته شوند.</p>` : "";
		const dialog = new frappe.ui.Dialog({
			title: `اصلاح جاب‌کارد ${escape(data.job_card)}`, size: "extra-large",
			fields: [
				{fieldname: "help", fieldtype: "HTML", options: `<div dir="rtl"><p>خروجی‌های ثانویه، مقدار تکمیل‌شده و کارمندِ ردیف‌های Actual Time قابل اصلاح‌اند. مقدار معوق و مقدار برنامه ثابت می‌مانند؛ ضایعات طبق منطق سیستم محاسبه می‌شود.</p><p>در ستون «کد پرسنلی»، کارمند جایگزین را از فهرست Employee انتخاب کنید. این کار، شخصِ ثبت‌شده در زمان کار را تغییر می‌دهد؛ کد اصلی پروندهٔ Employee تغییر نمی‌کند.</p>${warning}${data.sub_operations ? "<p>این کارت زیرعملیات دارد؛ تغییر کارمند ممکن است تعداد کارکنان متمایز و در نتیجه مقدار تکمیل‌شدهٔ محاسباتی زیرعملیات را تغییر دهد. کنترل نهایی سمت سرور انجام می‌شود.</p>" : ""}</div>`},
				{fieldname: "secondary_items", fieldtype: "Table", label: "خروجی‌های ثانویه — افزودن، حذف و اصلاح", in_place_edit: true,
					data: data.secondary_items.map(r => ({...r})), fields: [
						{fieldname: "row_name", fieldtype: "Data", hidden: 1},
						{fieldname: "item_code", fieldtype: "Link", options: "Item", label: "کد کالا", reqd: 1, in_list_view: 1},
						{fieldname: "stock_qty", fieldtype: "Float", label: "تعداد در واحد انبار", reqd: 1, in_list_view: 1},
						{fieldname: "secondary_item_type", fieldtype: "Select", options: types, label: "نوع", reqd: 1, in_list_view: 1},
						{fieldname: "bom_secondary_item", fieldtype: "Data", label: "مرجع BOM (در صورت نیاز)", description: "برای کالای/نوع جدید، مرجع یکتای منطبق خودکار انتخاب می‌شود. اگر چند مرجع وجود دارد، شناسهٔ درست را از راهنمای پایین وارد کنید."},
					]},
				{fieldname: "time_section", fieldtype: "Section Break", label: "Actual Time — اصلاح کارمند و مقدار تکمیل‌شده"},
				{fieldname: "time_logs", fieldtype: "Table", label: "زمان‌های ثبت‌شده", in_place_edit: true,
					cannot_add_rows: true, cannot_delete_rows: true,
					data: data.time_logs.map(r => ({...r})), fields: [
						{fieldname: "row_name", fieldtype: "Data", hidden: 1},
						{fieldname: "idx", fieldtype: "Int", label: "ردیف", read_only: 1, in_list_view: 1},
						{fieldname: "employee", fieldtype: "Link", options: "Employee", label: "کد پرسنلی", in_list_view: 1},
						{fieldname: "operation", fieldtype: "Data", label: "زیرعملیات", read_only: 1, in_list_view: !!data.sub_operations},
						{fieldname: "from_time", fieldtype: "Datetime", label: "شروع", read_only: 1, in_list_view: 1},
						{fieldname: "to_time", fieldtype: "Datetime", label: "پایان", read_only: 1},
						{fieldname: "completed_qty", fieldtype: "Float", label: "مقدار تکمیل‌شده", reqd: 0, in_list_view: 1},
					]},
				{fieldname: "summary", fieldtype: "HTML"},
				{fieldname: "reason", fieldtype: "Small Text", label: "علت اصلاح برای ثبت در سابقه", reqd: 1},
				{fieldname: "bom_help", fieldtype: "HTML", options: `<details dir="rtl"><summary>راهنمای مرجع و ارزش‌گذاری خروجی‌های BOM</summary>${bomInfo || "در BOM مرجع خروجی ثانویه وجود ندارد."}<p>خروجی بدون مرجع BOM طبق رفتار استاندارد سند تولید ارزش‌گذاری می‌شود. نرخ و تخصیص هزینه را در سند جدید بررسی کنید.</p></details>`},
			],
			primary_action_label: "بررسی و ثبت اصلاح",
			async primary_action() {
				const values = dialog.get_values();
				if (!values) return;
				const payload = {
					modified: data.modified, reason: values.reason,
					time_logs: (values.time_logs || []).map(r => ({
						row_name: r.row_name,
						employee: String(r.employee || "").trim(),
						completed_qty: r.completed_qty ?? 0,
					})),
					secondary_items: (values.secondary_items || []).map(r => ({
						row_name: r.row_name || "", item_code: r.item_code,
						stock_qty: r.stock_qty, secondary_item_type: r.secondary_item_type,
						bom_secondary_item: r.bom_secondary_item || "",
					})),
				};
				if (!payload.reason || payload.reason.trim().length < 5) {
					frappe.msgprint("علت اصلاح را حداقل در ۵ نویسه بنویسید.");
					return;
				}
				const changes = [];
				const oldTime = new Map(data.time_logs.map(r => [r.row_name, r]));
				for (const r of payload.time_logs) {
					const old = oldTime.get(r.row_name);
					if (r.employee !== String(old?.employee || "").trim()) {
						if (!r.employee && old?.employee) {
							frappe.msgprint(`در ردیف ${escape(old.idx)} کارمند جایگزین را انتخاب کنید؛ حذف کارمند ثبت‌شده مجاز نیست.`);
							return;
						}
						changes.push(`کارمند ردیف ${escape(old?.idx)}: از ${escape(old?.employee || "بدون کارمند")} به ${escape(r.employee || "بدون کارمند")}`);
					}
					if (Number(r.completed_qty) !== Number(old?.completed_qty || 0)) {
						changes.push(`زمان ردیف ${old?.idx}: ${escape(old?.completed_qty || 0)} ← ${escape(r.completed_qty)}`);
					}
				}
				const oldSecondary = new Map(data.secondary_items.map(r => [r.row_name, r]));
				const retained = new Set(payload.secondary_items.map(r => r.row_name));
				for (const r of data.secondary_items) {
					if (!retained.has(r.row_name)) changes.push(`حذف خروجی ${escape(r.item_code)} / ${escape(r.secondary_item_type)} / ${escape(r.stock_qty)}`);
				}
				for (const r of payload.secondary_items) {
					const old = oldSecondary.get(r.row_name);
					if (!old || ["item_code", "secondary_item_type", "bom_secondary_item"].some(k => (r[k] || "") !== (old[k] || "")) || Number(r.stock_qty) !== Number(old.stock_qty)) {
						changes.push(`${old ? "اصلاح" : "افزودن"} خروجی: ${escape(r.item_code)} / ${escape(r.secondary_item_type)} / ${escape(r.stock_qty)}`);
					}
				}
				if (!changes.length) { frappe.msgprint("تغییری برای ثبت انتخاب نشده است."); return; }
				frappe.confirm(`<div dir="rtl"><p>تغییرات زیر ثبت و وابستگی‌ها سمت سرور بررسی می‌شوند:</p><ul>${changes.map(c => `<li>${c}</li>`).join("")}</ul><p>علت: ${escape(payload.reason)}</p>${warning}</div>`, async () => {
					dialog.get_primary_btn().prop("disabled", true);
					try {
						const r = await frappe.call({method: `${METHOD}.apply`, type: "POST",
							args: {job_card: data.job_card, payload: JSON.stringify(payload)},
							freeze: true, freeze_message: "در حال اعتبارسنجی و ثبت اصلاح…"});
						if (r.message?.applied) {
							dialog.hide();
							await frm.reload_doc();
							frappe.msgprint({title: "اصلاح ثبت شد", indicator: "green",
								message: `<div dir="rtl">تعداد ردیف‌های اصلاح کارمند: ${escape(r.message.employee_changes?.length || 0)}<br>مقدار تکمیل‌شده: ${escape(r.message.total_completed_qty)}<br>ضایعات فرآیند: ${escape(r.message.process_loss_qty)}<br>سابقهٔ تغییر در جاب‌کارد ثبت شد.${warning}</div>`});
						}
					} finally { dialog.get_primary_btn().prop("disabled", false); }
				});
			}
		});
		dialog.show();
		dialog.$wrapper.find(".modal-body").attr("dir", "rtl");
		if (!data.sub_operations) {
			const updateSummary = () => {
				const total = (dialog.fields_dict.time_logs.grid.get_data() || []).reduce((s, r) => s + Number(r.completed_qty || 0), 0);
				const loss = Number(data.for_quantity || 0) - Number(data.pending_qty || 0) - total;
				dialog.fields_dict.summary.$wrapper.html(`<div dir="rtl" class="alert alert-info">پیش‌نمایش تقریبی: تولید سالم ${escape(total)}؛ ضایعات ${escape(loss)}؛ معوق ${escape(data.pending_qty || 0)}. محاسبه و کنترل نهایی سمت سرور انجام می‌شود.</div>`);
			};
			dialog.$wrapper.on("change", "input", updateSummary);
			updateSummary();
		}
	}
})();

// Compare the material quantities of a Job Card with its Stock Entries, and repair them after a preview.
(() => {
	const METHOD = "erpnext_extensions.manufacturing_extension.tools.job_card_sync";
	const BUTTON = __("Sync Qty (Diagnose / Repair)");
	const escape = value => frappe.utils.escape_html(String(value ?? ""));
	const call = (action, args) => frappe.call({
		method: `${METHOD}.${action}`,
		type: action === "apply" ? "POST" : "GET",
		args,
		freeze: true,
		freeze_message: __("در حال بررسی گردش مواد جاب‌کارد…"),
	});

	frappe.ui.form.on("Job Card", {
		refresh(frm) {
			if (!(frappe.boot.manufacturing_extension || {}).job_card_tools) return;
			if (frm.is_new() || frm.doc.docstatus === 2) return;
			if (frm.doc.is_corrective_job_card || frm.doc.custom_disassembly_job_card) return;
			if (!frappe.user.has_role("System Manager")) return;
			frm.add_custom_button(BUTTON, async () => {
				if (frm.is_dirty()) {
					frappe.msgprint(__("ابتدا تغییرات فرم را ذخیره کنید؛ سپس Sync بزنید."));
					return;
				}
				if (frm.__qty_sync_busy) return;
				frm.__qty_sync_busy = true;
				try {
					const response = await call("preview", { job_card: frm.doc.name });
					if (response.exc || !response.message) return;
					showPreview(frm, response.message);
				} finally {
					frm.__qty_sync_busy = false;
				}
			});
		},
	});

	function showPreview(frm, data) {
		let html = `<div dir="rtl"><p><b>جاب‌کارد:</b> ${escape(data.job_card)}</p>`;
		const list = (title, rows) => rows?.length
			? `<h5>${escape(title)}</h5><ul>${rows.map(row => `<li>${escape(row)}</li>`).join("")}</ul>`
			: "";
		html += list("موانع اصلاح — تا رفع آن‌ها هیچ تغییری اعمال نمی‌شود", data.blockers);
		html += list("یافته‌ها", data.findings);
		if (data.changes?.length) {
			html += `<p>تعداد تغییرات پیشنهادی: <b>${data.changes.length}</b></p>
				<div style="overflow:auto;max-height:55vh"><table class="table table-bordered">
				<thead><tr><th>نوع / شناسهٔ ردیف</th><th>سند / کالا</th><th>فیلد</th><th>قبلی</th><th>جدید</th></tr></thead><tbody>`;
			html += data.changes.map(change => `<tr>
				<td>${escape(change.doctype)}<br>${escape(change.name)}</td>
				<td>${escape(change.stock_entry || change.item_code)}</td>
				<td>${escape(change.field)}</td><td>${escape(change.old)}</td><td>${escape(change.new)}</td>
				</tr>`).join("");
			html += "</tbody></table></div>";
		} else {
			html += `<p>${escape(data.blocked ? "اصلاح مسدود است؛ جزئیات بالا را بررسی کنید." : "هیچ تغییری لازم نیست.")}</p>`;
		}
		html += "</div>";
		const canApply = data.can_apply === true && !data.blocked && Boolean(data.preview_token);
		let applying = false;
		const dialog = new frappe.ui.Dialog({
			title: __("پیش‌نمایش تطبیق گردش مواد"),
			size: "extra-large",
			fields: [{ fieldtype: "HTML", fieldname: "preview", options: html }],
			primary_action_label: canApply ? __("اعمال تغییرات بررسی‌شده") : __("بستن"),
			async primary_action() {
				if (!canApply) { dialog.hide(); return; }
				if (applying) return;
				if (frm.is_dirty() || frm.doc.name !== data.job_card) {
					frappe.msgprint(__("فرم تغییر کرده است؛ ذخیره کنید و پیش‌نمایش تازه بگیرید."));
					return;
				}
				applying = true;
				dialog.get_primary_btn().prop("disabled", true);
				try {
					const result = await call("apply", { job_card: data.job_card, preview_token: data.preview_token });
					if (result.exc || !result.message?.applied) return;
					dialog.hide();
					await frm.reload_doc();
					frappe.show_alert({ message: __("اصلاح انجام شد و سابقهٔ آن ثبت شد."), indicator: "green" }, 7);
				} finally {
					// A failed Apply must always be followed by a fresh preview.
					dialog.hide();
					applying = false;
				}
			},
		});
		dialog.show();
	}
})();

// Explain why a draft Job Card shows no Submit button. Read-only.
(function () {
	"use strict";
	const TITLE = "بررسی امکان سابمیت";
	const MATERIAL_API = "erpnext_extensions.stock_extensions.job_card_alternative_transfer.api.get_material_transfer_status_for_job_card";

	const number = value => value == null || value === "" ? 0 : Number(value);
	const finite = value => Number.isFinite(number(value));
	const yes = value => value === true || value === 1 || value === "1";
	const clone = value => JSON.parse(JSON.stringify(value));
	const round = (value, p) => flt(value, p);
	const numeric = (value, p = 8) => !Number.isFinite(number(value)) ? "نامعتبر" :
		number(value) !== 0 && Math.abs(number(value)) < 10 ** -p ? number(value).toExponential(3) :
		number(value).toLocaleString("fa-IR", {maximumFractionDigits: p});
	const escape = value => frappe.utils.escape_html(String(value ?? ""));
	function signature(frm) {
		const d = frm.doc;
		return JSON.stringify({doc: d, dirty: frm.is_dirty(), fresh: frm.is_new(),
			save_disabled: frm.save_disabled, read_only: frm.read_only, permissions: frm.perm,
			roles: frappe.user_roles, user: frappe.session?.user});
	}

	// Public API response is checked against the exact saved demand rows. Never infer
	// fulfillment from transferred_qty, stock balances, or unsigned/cancelled exports.
	function validateMaterials(doc, payload) {
		if (!payload || typeof payload.fully_transferred !== "boolean" ||
			!Array.isArray(payload.fulfillment) || !Array.isArray(payload.shortfalls)) return null;
		const demands = (doc.items || []).filter(r => finite(r.required_qty) && number(r.required_qty) > 0);
		const byName = new Map(demands.map(r => [r.name, r]));
		if (byName.size !== demands.length || payload.fulfillment.length !== demands.length) return null;
		const names = new Set();
		const rows = [];
		for (const r of payload.fulfillment) {
			const own = byName.get(r.name);
			if (!own || names.has(r.name) || own.item_code !== r.item_code ||
				![r.required_qty, r.effective_transferred_qty, r.shortfall_qty].every(v => v != null && finite(v)) ||
				number(r.required_qty) !== number(own.required_qty) || number(r.shortfall_qty) < 0 ||
				number(r.effective_transferred_qty) < 0 ||
				Math.abs(number(r.shortfall_qty) - Math.max(0, number(r.required_qty) - number(r.effective_transferred_qty))) > 1e-10) return null;
			names.add(r.name);
			rows.push({name: r.name, idx: own.idx || (doc.items || []).indexOf(own) + 1,
				item_code: r.item_code, item_name: own.item_name || "", uom: own.stock_uom || own.uom || "",
				required_qty: number(r.required_qty), displayed_transferred_qty: number(own.transferred_qty),
				effective_transferred_qty: number(r.effective_transferred_qty),
				allocated_qty: Math.min(number(r.required_qty), number(r.effective_transferred_qty)),
				shortfall_qty: number(r.shortfall_qty)});
		}
		const shortages = rows.filter(r => r.shortfall_qty > 0);
		const reported = new Set(payload.shortfalls.map(r => r.name));
		if (reported.size !== payload.shortfalls.length || reported.size !== shortages.length ||
			shortages.some(r => !reported.has(r.name)) || payload.fully_transferred !== !shortages.length) return null;
		return {fully_transferred: payload.fully_transferred, rows, shortages};
	}

	// Mirrors JobCard.is_within_overproduction: extra completed qty passes within the allowance, but
	// only without semi-finished goods tracking, pending qty and process loss.
	function withinOverproduction(d, accounted, p) {
		if (yes(d.track_semi_finished_goods) || number(d.pending_qty) || number(d.process_loss_qty)) return false;
		const planned = number(d.for_quantity);
		const allowed = planned + planned * number(d.__onload?.overproduction_percentage) / 100;
		return round(planned, p) < accounted && accounted <= round(allowed, p);
	}

	// Pure report builder; all I/O is isolated in collect().
	function analyze(input) {
		const d = input.doc, e = input.env, checks = [], logs = d.time_logs || [];
		const add = (id, group, status, title, detail, action = "") => checks.push({id, group, status, title, detail, action});
		const gate = (id, status, title, detail, action) => add(id, "visibility", status, title, detail, action);
		const pre = (id, status, title, detail, action) => add(id, "submission", status, title, detail, action);
		const drafting = Number(d.docstatus) === 0;
		const needsMaterials = !!(d.items || []).length && !yes(d.skip_material_transfer) && !yes(d.is_corrective_job_card);
		const subcontracted = yes(d.is_subcontracted);
		let materials = null;

		if (![0, 1, 2].includes(Number(d.docstatus)) || d.docstatus == null)
			gate("docstatus", "unknown", "وضعیت ثبت سند", "docstatus در دسترس نیست؛ Status جایگزین آن نیست.");
		else gate("docstatus", drafting ? "pass" : "block", "وضعیت ثبت سند",
			drafting ? "کارت پیش‌نویس است." : Number(d.docstatus) === 1 ? "کارت قبلاً سابمیت شده است." : "کارت لغو شده است.");
		gate("saved", e.isNew ? "block" : e.dirty ? "block" : "pass", "ذخیره‌شدن فرم",
			e.isNew ? "کارت هنوز برای اولین بار ذخیره نشده است." : e.dirty ? "تغییرات ذخیره‌نشده دارید؛ فرم ابتدا Save را نشان می‌دهد." : "فرم تغییر ذخیره‌نشده ندارد.",
			e.isNew || e.dirty ? "ابتدا تغییرات معتبر را ذخیره و دوباره بررسی کنید." : "");
		if (e.submitPermission == null) gate("permission", "unknown", "مجوز Submit", "مجوز مؤثر کاربر از فرم دریافت نشد.");
		else gate("permission", e.submitPermission ? "pass" : "block", "مجوز Submit",
			e.submitPermission ? "فرم برای کاربر فعلی مجوز Submit گزارش می‌کند." : "فرم برای کاربر فعلی مجوز Submit ندارد.",
			e.submitPermission ? "" : "مدیر سیستم مجوز نقش و محدودیت‌های همین کاربر را بررسی کند.");
		if (e.submittable == null) gate("submittable", "unknown", "قابلیت Submit نوع سند", "متادیتای نوع سند در دسترس نیست.");
		else gate("submittable", e.submittable ? "pass" : "block", "قابلیت Submit نوع سند", e.submittable ? "نوع سند قابل سابمیت است." : "متادیتای نوع سند اجازه Submit نمی‌دهد.");

		if (e.workflow == null) gate("workflow", "unknown", "گردش کار", "وجود Workflow فعال مشخص نشد.");
		else if (!e.workflow) gate("workflow", "pass", "گردش کار", "Workflow فعال جای دکمه استاندارد را نگرفته است.");
		else {
			const available = input.workflowActions?.ok ? input.workflowActions.actions : null;
			gate("workflow", "block", "گردش کار", "Workflow فعال است؛ اقدام مجاز از منوی Actions انجام می‌شود." +
				(e.workflowState ? " وضعیت فعلی: " + e.workflowState : ""), "از اقدام مجاز گردش کار استفاده کنید.");
			if (available) add("workflow.actions", "context", available.length ? "info" : "warn", "اقدام‌های گردش کار برای این کاربر",
				available.length ? available.join("، ") : "در شرایط فعلی اقدام قابل‌نمایشی برای این کاربر پیدا نشد.");
			else add("workflow.actions", "context", "unknown", "اقدام‌های گردش کار", "دریافت اقدام‌های مجاز ممکن نشد.");
		}

		const wo = input.workOrder?.ok ? input.workOrder.doc : null;
		const closedByOnload = yes(d.__onload?.work_order_closed);
		const closedByServer = wo && ["Closed", "Stopped"].includes(wo.status);
		if (closedByOnload || closedByServer) gate("work_order.closed", "block", "وضعیت Work Order",
			"ورک‌اردر " + (wo?.status === "Stopped" ? "متوقف" : wo?.status === "Closed" ? "بسته" : "بسته یا متوقف") + " است؛ فرم استاندارد ذخیره را غیرفعال می‌کند.", "وضعیت ورک‌اردر را با مسئول تولید بررسی کنید.");
		else if (d.work_order && !wo) gate("work_order.closed", "unknown", "وضعیت Work Order", "وضعیت زنده ورک‌اردر خوانده نشد؛ ممکن است دسترسی کافی نباشد.");
		else gate("work_order.closed", "pass", "وضعیت Work Order", d.work_order ? "ورک‌اردر بسته یا متوقف نیست." : "کارت به ورک‌اردر متصل نیست.");
		if (e.saveDisabled && !(closedByOnload || closedByServer)) gate("save.disabled", "block", "ذخیره غیرفعال است", "فرم ذخیره را غیرفعال کرده؛ علت اختصاصی از داده‌های فعلی مشخص نیست.", "تنظیمات فرم و سفارشی‌سازی فعال بررسی شود.");
		if (e.readOnly) add("readonly", "context", "warn", "فرم فقط‌خواندنی است", "محدودیت گردش کار یا دسترسی می‌تواند اقدام‌های فرم را محدود کند.");
		if (e.printView || e.formHidden) gate("form.view", "block", "نمای فعلی فرم", "فرم در نمای چاپ یا حالت پنهان است؛ نوار ابزار می‌تواند Edit را جای Submit نشان دهد.", "به نمای ویرایش فرم برگردید.");
		if (!e.primary) add("primary.observation", "visibility", "unknown", "مشاهده دکمه فعلی", "وضعیت دکمه بالای فرم قابل خواندن نبود.");

		if (subcontracted) gate("subcontracted", "unknown", "مسیر کارمزدی", "کد استاندارد این کارت از مسیر کارمزدی عبور می‌کند؛ شرط‌های تولید داخلی به‌تنهایی علت قطعی نمایش دکمه نیستند.");
		if (!needsMaterials) gate("materials", "info", "انتقال مواد در شرط نمایش", yes(d.is_corrective_job_card) ?
			"کارت اصلاحی است؛ مرحله انتقال مواد در شرط استاندارد نمایش Submit نیست. کنترل‌های اختصاصی اصلاحی هنگام ثبت همچنان برقرارند." :
			yes(d.skip_material_transfer) ? "Skip Material Transfer فعال است؛ این مرحله در شرط نمایش نیست." : "جدول مواد خالی است؛ مرحله انتقال در شرط نمایش نیست.");
		else if (e.isNew || e.dirty) gate("materials", "unknown", "انتقال مواد", "محاسبه سرور مربوط به نسخه ذخیره‌شده است؛ برای فرم ذخیره‌نشده نتیجه قطعی نمی‌دهیم.");
		else {
			materials = input.material?.ok ? validateMaterials(d, input.material.payload) : null;
			if (!materials) gate("materials", "unknown", "انتقال مواد", "محاسبه معتبر و هم‌نسخه از اکستنشن دریافت نشد؛ ستون انتقال‌یافته به‌تنهایی کافی نیست.", "دوباره بررسی کنید؛ اگر تکرار شد، دسترسی و خطای API بررسی شود.");
			else {
				gate("materials", materials.fully_transferred ? "pass" : "block", "انتقال مواد با احتساب جایگزین و برگشت",
					materials.fully_transferred ? "تمام ردیف‌های دارای نیاز در محاسبه زنده اکستنشن پوشش داده شده‌اند." : materials.shortages.length + " ردیف در محاسبه اکستنشن کسری دارد؛ جزئیات پایین آمده است.",
					materials.fully_transferred ? "" : "ارتباط کالای اصلی و جایگزین، اسناد انتقال فعال و برگشت‌ها را بررسی کنید.");
				const conflicts = materials.shortages.filter(r => r.displayed_transferred_qty >= r.required_qty);
				if (conflicts.length) add("materials.conflict", "context", "warn", "اختلاف انتقال نمایشی با انتقال قابل‌احتساب",
					"برای کالاهای " + conflicts.map(r => r.item_code).join("، ") + " ستون انتقال کافی است ولی اکستنشن کسری حساب می‌کند؛ ارتباط جایگزین یا وضعیت اسناد باید بررسی شود.",
					"قبل از هر انتقال جدید، علت اختلاف را بررسی کنید.");
				const cached = d.__onload?.ee_materials_fully_transferred;
				if (typeof cached === "boolean" && cached !== materials.fully_transferred)
					add("materials.cached", "context", "warn", "اطلاعات انتقال در فرم قدیمی است", "نتیجه زنده با پرچم فعلی فرم فرق دارد؛ دکمه ممکن است هنوز از نتیجه قبلی اثر گرفته باشد.", "فرم را مجدداً بارگذاری و بررسی کنید.");
			}
		}

		const timingEnforced = d.__onload && Object.hasOwn(d.__onload, "enforce_time_logs") ? yes(d.__onload.enforce_time_logs) : null;
		const sum = number(d.total_completed_qty) + number(d.process_loss_qty) + number(d.pending_qty);
		const quantityValid = [d.for_quantity, d.total_completed_qty, d.process_loss_qty, d.pending_qty].every(finite);
		if (!subcontracted) {
			gate("job.started", logs.length ? "pass" : "block", "شروع کار", logs.length ? logs.length + " ردیف Time Log ثبت شده است." : "هیچ ردیف Time Log ثبت نشده است.", logs.length ? "" : "گزارش شروع و انجام کار را ثبت کنید.");
			if (!logs.length) gate("job.end", "info", "زمان پایان", "ابتدا باید ردیف زمان ثبت شود.");
			else if (logs.at(-1).to_time) gate("job.end", "pass", "زمان پایان آخرین ردیف", "زمان پایان آخرین Time Log ثبت شده است.");
			else if (timingEnforced === false) gate("job.end", "pass", "زمان پایان آخرین ردیف", "زمان پایان خالی است؛ Enforce Time Logs غیرفعال است و این شرط دکمه را مخفی نمی‌کند.");
			else gate("job.end", timingEnforced === true ? "block" : "unknown", "زمان پایان آخرین ردیف",
				timingEnforced === true ? "زمان پایان آخرین ردیف خالی و ثبت زمان اجباری است." : "زمان پایان خالی است و تنظیم اجباری‌بودن زمان در دسترس نیست.", "ثبت پایان واقعی کار و تنظیم Manufacturing Settings بررسی شود.");
			if (!quantityValid || !Number.isInteger(e.qtyPrecision)) gate("job.quantity", "unknown", "پوشش مقدار برنامه", "مقدارها یا دقت محاسبه معتبر در دسترس نیست.");
			else {
				const done = !number(d.for_quantity) || round(sum, e.qtyPrecision) >= round(number(d.for_quantity), e.qtyPrecision);
				gate("job.quantity", done ? "pass" : "block", "پوشش مقدار برنامه",
					"تکمیل‌شده " + numeric(d.total_completed_qty) + " + افت " + numeric(d.process_loss_qty) + " + معوق " + numeric(d.pending_qty) +
					" = " + numeric(sum) + "؛ مقدار برنامه " + numeric(d.for_quantity) + (done ? "." : "؛ کسری " + numeric(number(d.for_quantity) - sum) + "."),
					done ? "" : "مقدار واقعی انجام کار، افت و معوق را در Complete Job تعیین کنید.");
			}
		}

		if (!e.isNew && !e.dirty && drafting) {
			if (!input.serverDoc?.ok) gate("snapshot", "unknown", "تازگی اطلاعات کارت", "نسخه ذخیره‌شده کارت برای مقایسه خوانده نشد.");
			else if (input.serverDoc.doc.name !== d.name || input.serverDoc.doc.modified !== d.modified || input.serverDoc.doc.docstatus !== d.docstatus)
				gate("snapshot", "unknown", "تازگی اطلاعات کارت", "اطلاعات سرور با فرم یکسان نیست؛ نتیجه نیاز به بارگذاری مجدد دارد.", "فرم را مجدداً بارگذاری کنید.");
			else gate("snapshot", "pass", "تازگی اطلاعات کارت", "شناسه، زمان آخرین تغییر و وضعیت ثبت با نسخه سرور تطبیق دارند.");
		}
		if (!e.activeSteps) gate("active.steps", "unknown", "شرط‌های فعال فرم", "خواندن get_job_steps فرم ممکن نشد؛ ممکن است کد فرم هنوز کامل بارگذاری نشده باشد.");
		else if (!subcontracted && !e.dirty && !e.isNew && drafting && !(closedByOnload || closedByServer)) {
			const failed = e.activeSteps.slice(0, -1).filter(s => s.done === false);
			if (failed.length) gate("active.steps", "block", "مراحل محاسبه‌شده در فرم فعلی", failed.map(s => s.label).join("، ") + " هنوز در فرم ناتمام است.", "اگر نتیجه زنده متفاوت است، فرم را مجدداً بارگذاری کنید.");
			else if (e.activeSteps.slice(0, -1).some(s => typeof s.done !== "boolean")) gate("active.steps", "unknown", "شرط‌های فعال فرم", "نتیجه بعضی مرحله‌ها قابل تفسیر نیست.");
			else gate("active.steps", "pass", "مراحل محاسبه‌شده در فرم فعلی", "همه مرحله‌های پیش از Submit در فرم فعلی کامل‌اند.");
		}

		// These conditions are server submission checks, not all visibility gates.
		if (!subcontracted) {
			if (quantityValid && Number.isInteger(e.completedPrecision)) {
				const p = e.completedPrecision;
				const serverSum = round(round(number(d.total_completed_qty), p) + round(number(d.process_loss_qty), p) + round(number(d.pending_qty), p), p);
				const equal = !number(d.for_quantity) || serverSum === round(number(d.for_quantity), p);
				const extra = !equal && withinOverproduction(d, serverSum, p);
				pre("quantity.equal", equal || extra ? "pass" : "block", "برابری مقدارها هنگام ثبت نهایی",
					equal ? "جمع مقدارها با مقدار برنامه برابر است." :
					extra ? "تولید بیش از برنامه در محدودهٔ مجاز Overproduction است." :
					"جمع مقدارها باید برابر مقدار برنامه باشد؛ تولید بیشتر فقط بدون معوق، بدون ضایعات و در محدودهٔ مجاز Overproduction پذیرفته می‌شود.");
			} else pre("quantity.equal", "unknown", "برابری مقدارها هنگام ثبت نهایی", "دقت یا مقدار معتبر در دسترس نیست.");
			const incomplete = logs.filter(r => !r.from_time || !r.to_time);
			pre("logs.all", !logs.length ? "block" : !incomplete.length || timingEnforced === false ? "pass" : timingEnforced === true ? "block" : "unknown",
				"زمان تمام ردیف‌ها هنگام ثبت نهایی", !logs.length ? "جدول Time Log خالی است." : !incomplete.length ? "تمام ردیف‌ها شروع و پایان دارند." : timingEnforced === false ?
					"کنترل اجباری شروع و پایان زمان غیرفعال است." : "ردیف‌های ناقص: " + incomplete.map(r => r.idx || logs.indexOf(r) + 1).join("، "));
		}
		pre("paused", d.is_paused == null ? "unknown" : yes(d.is_paused) ? "block" : "pass", "توقف موقت کارت",
			d.is_paused == null ? "فیلد توقف موقت در دسترس نیست." : yes(d.is_paused) ? "کارت On Hold است؛ ابتدا ادامه و تکمیل کار ثبت شود." : "کارت On Hold نیست.");
		if (wo && Number(wo.docstatus) === 2) pre("wo.cancelled", "block", "ورک‌اردر لغوشده", "ورک‌اردر مرتبط لغو شده است.");
		add("limits", "submission", "info", "دامنه بررسی", "کنترل‌های QC، ترتیب عملیات، اعتبارسنجی‌های اختصاصی اصلاحی/دیس‌اسمبل و سایر Server Scriptها اجرا نشده‌اند؛ این گزارش تضمین موفقیت ثبت نهایی نیست.");
		if (input.changed) gate("changed", "unknown", "فرم هنگام بررسی تغییر کرد", "نتیجه مربوط به لحظه شروع بررسی است و دیگر نتیجه جاری محسوب نمی‌شود.", "بررسی را دوباره اجرا کنید.");
		const blockers = checks.filter(c => c.group === "visibility" && c.status === "block");
		const unknown = checks.filter(c => c.group === "visibility" && c.status === "unknown");
		let result = input.changed ? "stale" : blockers.length ? "blocked" : unknown.length ? "unknown" : "no_known_blocker";
		if (result === "no_known_blocker" && e.primary?.isSubmit === false) {
			add("unexplained", "visibility", "unknown", "دکمه با شرط‌های بررسی‌شده تطبیق ندارد", "مانع شناخته‌شده‌ای پیدا نشد ولی دکمه Submit دیده نمی‌شود؛ خطای جاوااسکریپت، ترتیب بارگذاری یا سفارشی‌سازی دیگری باید بررسی شود.");
			result = "unknown";
		}
		return {checked_at: input.checkedAt || new Date().toISOString(), job_card: d.name,
			work_order: d.work_order || "", result, primary: e.primary || null, checks, materials,
			snapshot: {docstatus: d.docstatus, modified: d.modified, status: d.status, dirty: e.dirty,
				is_new: e.isNew, for_quantity: d.for_quantity, total_completed_qty: d.total_completed_qty,
				process_loss_qty: d.process_loss_qty, pending_qty: d.pending_qty,
				qty_precision: e.qtyPrecision, completed_precision: e.completedPrecision,
				enforce_time_logs: timingEnforced, corrective: yes(d.is_corrective_job_card),
				disassembly: yes(d.custom_disassembly_job_card), subcontracted}};
	}

	function primary(frm) {
		try {
			const b = frm.page.btn_primary;
			// Espresso buttons also contain loading/responsive text spans; their
			// combined .text() is not the action label. Page.set_action sets this.
			const explicit = b?.attr?.("data-label");
			const label = String(explicit || b?.find?.(".es-button__label")?.first?.()?.text?.() || b?.text?.() || "").trim();
			const visible = !!(b?.length && b.is(":visible"));
			// The toolbar status may still say Submit after another script replaced
			// the actual button. Visibility follows the rendered button itself.
			return {visible, label, isSubmit: visible && (label === __("Submit") || label === "Submit")};
		} catch (_) { return null; }
	}
	function capture(frm) {
		let workflow = null, workflowState = "", activeSteps = null, submittable = null;
		let qtyPrecision = null, completedPrecision = null;
		try { workflow = !!frm.toolbar.has_workflow(); } catch (_) { /* unknown */ }
		try { workflowState = frm.doc[frappe.workflow.get_state_fieldname("Job Card")] || ""; } catch (_) { /* unknown */ }
		try { submittable = !!frappe.model.is_submittable("Job Card"); } catch (_) { /* unknown */ }
		try {
			const steps = frm.events.get_job_steps(frm, !!(frm.doc.items || []).length);
			if (Array.isArray(steps) && steps.length >= 2 && steps.at(-1)?.label === __("Submit"))
				activeSteps = steps.map(s => ({label: String(s.label || ""), done: s.done}));
		} catch (_) { /* unknown */ }
		try { qtyPrecision = precision("for_quantity", frm.doc); completedPrecision = precision("total_completed_qty", frm.doc); } catch (_) { /* unknown */ }
		const permission = frm.perm?.[0]?.submit;
		return {doc: clone(frm.doc), env: {isNew: !!frm.is_new(), dirty: !!frm.is_dirty(),
			workflow, workflowState, submittable, activeSteps, qtyPrecision, completedPrecision,
			submitPermission: permission == null ? null : yes(permission),
			saveDisabled: !!frm.save_disabled, readOnly: !!frm.read_only, primary: primary(frm),
			printView: frm.page?.current_view_name === "print", formHidden: !!frm.hidden}};
	}
	function deadline(promise) {
		let timer;
		return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("timeout")), 15000); })]).finally(() => clearTimeout(timer));
	}
	async function read(method, args) {
		try {
			const r = await deadline(new Promise((resolve, reject) => {
				const request = frappe.call({method, args, silent: true, callback: resolve, error: reject});
				if (request?.then) request.then(resolve, reject);
			}));
			return r?.message == null ? {ok: false} : {ok: true, payload: r.message, doc: r.message};
		} catch (_) { return {ok: false}; }
	}
	async function collect(frm) {
		const start = signature(frm), input = capture(frm), d = input.doc, e = input.env;
		const requests = [
			!e.isNew && !e.dirty ? read("frappe.client.get", {doctype: "Job Card", name: d.name}) : Promise.resolve({ok: false}),
			d.work_order ? read("frappe.client.get", {doctype: "Work Order", name: d.work_order}) : Promise.resolve({ok: false}),
			!e.isNew && !e.dirty && (d.items || []).length && !yes(d.skip_material_transfer) && !yes(d.is_corrective_job_card) ?
				read(MATERIAL_API, {job_card: d.name}) : Promise.resolve({ok: false}),
			(async () => {
				if (!e.workflow || e.isNew || e.dirty) return {ok: false};
				try {
					const transitions = await deadline(frappe.workflow.get_transitions(clone(d)));
					if (!Array.isArray(transitions)) return {ok: false};
					return {ok: true, actions: transitions.filter(t => (frappe.user_roles || []).includes(t.allowed) &&
						(frappe.session.user === "Administrator" || yes(t.allow_self_approval) || frappe.session.user !== d.owner)).map(t => t.action)};
				} catch (_) { return {ok: false}; }
			})()
		];
		[input.serverDoc, input.workOrder, input.material, input.workflowActions] = await Promise.all(requests);
		input.changed = start !== signature(frm);
		return analyze(input);
	}

	const COLORS = {pass: "#166534", block: "#b91c1c", unknown: "#92400e", warn: "#92400e", info: "#475569"};
	const LABELS = {pass: "برقرار", block: "مانع", unknown: "بررسی نشد", warn: "نیاز به توجه", info: "اطلاع"};
	function render(report) {
		const headings = {blocked: "علت‌های پنهان‌شدن Submit پیدا شد", unknown: "بررسی کامل نیست؛ موارد زیر را ببینید",
			stale: "فرم تغییر کرده؛ بررسی را دوباره اجرا کنید", no_known_blocker: "مانعی در شرط‌های بررسی‌شده پیدا نشد"};
		const group = (key, title) => {
			const order = {block: 0, unknown: 1, warn: 2, pass: 3, info: 4};
			const rows = report.checks.filter(c => c.group === key).sort((a, b) => order[a.status] - order[b.status]);
			if (!rows.length) return "";
			return `<h4>${title}</h4><div>${rows.map(c => `<div style="border-bottom:1px solid #e2e8f0;padding:10px 0;overflow-wrap:anywhere">
				<b style="color:${COLORS[c.status]}">${LABELS[c.status]}</b> — <b>${escape(c.title)}</b>
				<div>${escape(c.detail)}</div>${c.action ? `<div style="color:#475569">اقدام: ${escape(c.action)}</div>` : ""}</div>`).join("")}</div>`;
		};
		const rows = report.materials?.rows || [];
		const table = rows.length ? `<h4 style="margin-top:20px">جزئیات انتقال مواد</h4><p>«تخصیص به ردیف» از محاسبه اکستنشن می‌آید و در ردیف‌های تکراری از دوباره‌شماری جلوگیری می‌کند. انتقال نمایشی، تأمین مؤثر را ثابت نمی‌کند.</p>
			<div style="overflow:auto;max-height:360px"><table class="table table-bordered" style="font-size:12px"><thead><tr>
			<th>ردیف</th><th>کالا</th><th>نیاز</th><th>انتقال نمایشی</th><th>تخصیص به ردیف</th><th>کسری</th><th>واحد</th></tr></thead><tbody>
			${rows.slice(0, 500).map(r => `<tr${r.shortfall_qty > 0 ? ' style="background:#fff1f2"' : ""}><td>${escape(r.idx)}</td>
				<td><span dir="ltr">${escape(r.item_code)}</span><br>${escape(r.item_name)}</td><td>${numeric(r.required_qty)}</td>
				<td>${numeric(r.displayed_transferred_qty)}</td><td>${numeric(r.allocated_qty)}</td><td>${numeric(r.shortfall_qty)}</td><td>${escape(r.uom)}</td></tr>`).join("")}
			</tbody></table></div>${rows.length > 500 ? "<p>۵۰۰ ردیف اول نمایش داده شده؛ فایل نتیجه تمام ردیف‌ها را دارد.</p>" : ""}` : "";
		return `<div dir="rtl" style="text-align:right;line-height:1.9"><div style="background:#f1f5f9;padding:12px;border-radius:6px">
			<b>${headings[report.result]}</b><div>کارت: <span dir="ltr">${escape(report.job_card)}</span></div>
			<div>دکمه اصلی فعلی: ${report.primary?.visible ? escape(report.primary.label) : "قابل مشاهده نیست"}</div>
			<div>این گزارش علت نمایش دکمه را بررسی می‌کند؛ جزئیات کنترل‌های ثبت نهایی پایین آمده است.</div></div>
			${group("visibility", "شرط‌های نمایش Submit")}${group("context", "توضیح‌های تکمیلی")}${table}
			${group("submission", "کنترل‌های جداگانه هنگام ثبت نهایی")}
			<p style="margin-top:16px"><button class="btn btn-default btn-sm" data-submit-diagnostics-download>دریافت نتیجه بررسی</button>
			<button class="btn btn-default btn-sm" data-submit-diagnostics-transfers>مشاهده اسناد انتقال مرتبط</button></p>
			<small>نتیجه مربوط به زمان اجرای همین بررسی است.</small></div>`;
	}
	function download(report) {
		const blob = new Blob([JSON.stringify(report, null, 2)], {type: "application/json;charset=utf-8"});
		const url = URL.createObjectURL(blob), a = document.createElement("a");
		a.href = url; a.download = "job-card-submit-" + String(report.job_card || "new").replace(/[^a-z0-9_-]/gi, "_") + ".json";
		document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
	}
	function open(frm) {
		let running = false, closed = false;
		const dialog = new frappe.ui.Dialog({title: TITLE, size: "extra-large",
			fields: [{fieldname: "results", fieldtype: "HTML"}], primary_action_label: "بررسی دوباره",
			primary_action: execute, onhide() { closed = true; }});
		async function execute() {
			if (running) return;
			running = true; dialog.disable_primary_action();
			dialog.fields_dict.results.$wrapper.html('<div dir="rtl">در حال بررسی اطلاعات فرم و محاسبه زنده انتقال مواد…</div>');
			try {
				const report = await collect(frm);
				if (closed) return;
				const wrapper = dialog.fields_dict.results.$wrapper;
				wrapper.html(render(report));
				wrapper.find("[data-submit-diagnostics-download]").on("click", () => download(report));
				wrapper.find("[data-submit-diagnostics-transfers]").on("click", () => {
					if (!report.job_card || frm.is_new()) return;
					dialog.hide();
					frappe.set_route("List", "Stock Entry", {job_card: report.job_card, purpose: "Material Transfer for Manufacture"});
				});
			} catch (_) {
				if (!closed) dialog.fields_dict.results.$wrapper.html('<div dir="rtl" class="alert alert-warning">بررسی کامل نشد؛ نتیجه آماده‌بودن صادر نشده است. فرم را دوباره بارگذاری و بررسی کنید.</div>');
			} finally { running = false; if (!closed) dialog.enable_primary_action(); }
		}
		dialog.show(); execute();
	}
	function installVisibility(frm) {
		const previous = frm.__submit_diagnostics;
		if (previous) {
			previous.observer?.disconnect();
			clearTimeout(previous.timer);
		}
		const state = {observer: null, timer: null};
		frm.__submit_diagnostics = state;
		function sync() {
			if (frm.__submit_diagnostics !== state) return;
			const button = primary(frm);
			// Only Draft cards without a visible Submit button need diagnostics.
			if (frm.doc.docstatus != null && Number(frm.doc.docstatus) === 0 && !button?.isSubmit) {
				frm.add_custom_button(__(TITLE), () => open(frm));
			} else {
				frm.remove_custom_button(__(TITLE));
			}
		}
		function schedule() {
			clearTimeout(state.timer);
			state.timer = setTimeout(sync, 0);
		}
		// Core, Workflow and the extension can change the primary action after
		// refresh has finished. Observe only that action and ancestor visibility;
		// adding/removing our own custom button cannot feed this observer loop.
		const node = frm.page.btn_primary?.[0];
		if (node && typeof MutationObserver !== "undefined") {
			state.observer = new MutationObserver(schedule);
			state.observer.observe(node, {attributes: true, attributeFilter: ["class", "style", "hidden", "data-label"],
				childList: true, characterData: true, subtree: true});
			let ancestor = node.parentElement;
			while (ancestor && ancestor !== document.body) {
				state.observer.observe(ancestor, {attributes: true, attributeFilter: ["class", "style", "hidden"]});
				ancestor = ancestor.parentElement;
			}
		}
		if (typeof $ !== "undefined" && frm.wrapper) {
			$(frm.wrapper).off("dirty.submit_diagnostics").on("dirty.submit_diagnostics", schedule);
		}
		sync();
		// Covers final synchronous toolbar updates in the current refresh turn.
		schedule();
	}
	frappe.ui.form.on("Job Card", {
		refresh(frm) {
			if ((frappe.boot.manufacturing_extension || {}).job_card_tools) installVisibility(frm);
		}
	});
})();

// Traceability reports, opened for this Job Card.
(() => {
	const GROUP = __("گزارش");
	// Reports kept on the site; a button shows only if the user can open its report.
	const REPORTS = [
		{
			report: "ردیابی کارت کار - مواد، بچ و موجودی",
			button: "گزارش ردیابی مواد و موجودی",
			title: "انتخاب قلم برای گزارش ردیابی",
		},
		{
			report: "ردیابی کارت کار به تفکیک بچ",
			button: "ردیابی به تفکیک بچ",
			title: "انتخاب قلم و بچ برای ردیابی",
			by_batch: true,
		},
		{
			report: "کسری اسناد انبار کارت کار",
			button: "کسری اسناد انبار (ثبت‌نشده)",
			title: "انتخاب قلم برای گزارش کسری",
			options: { only_missing: 1 },
		},
		{
			report: "کسری اسناد انبار کارت کار به تفکیک بچ",
			button: "کسری اسناد انبار به تفکیک بچ",
			title: "انتخاب قلم و بچ برای گزارش کسری",
			by_batch: true,
			options: { only_missing: 0 },
		},
	];

	frappe.ui.form.on("Job Card", {
		refresh(frm) {
			if (!(frappe.boot.manufacturing_extension || {}).job_card_tools || frm.is_new()) return;
			for (const entry of REPORTS) {
				if (!(entry.report in (frappe.boot.allowed_reports || {}))) continue;
				frm.add_custom_button(__(entry.button), () => pick_item(frm, entry), GROUP);
			}
		},
	});

	function pick_item(frm, { report, title, by_batch, options }) {
		const open = (filters) =>
			frappe.set_route("query-report", report, { job_card: frm.doc.name, ...filters, ...options });
		const rows = frm.doc.items || [];
		if (!rows.length) {
			if (by_batch) frappe.msgprint(__("این کارت کار قلمی ندارد."));
			else open({ item_code: "" });
			return;
		}

		const esc = (value) => frappe.utils.escape_html(value || "");
		const items = rows.map((row) => `${esc(row.item_code)}&nbsp;&nbsp;—&nbsp;&nbsp;${esc(row.item_name)}`);
		const codes = rows.map((row) => row.item_code);
		const fields = [
			{
				fieldname: "item_code",
				fieldtype: "Select",
				label: __("کد کالا"),
				options: by_batch ? codes : ["", ...codes],
				default: by_batch ? codes[0] : "",
				reqd: by_batch ? 1 : 0,
			},
		];
		if (by_batch) {
			fields.push({
				fieldname: "batch_no",
				fieldtype: "Link",
				options: "Batch",
				label: __("بچ"),
				reqd: 1,
				get_query: () => ({ filters: { item: dialog.get_value("item_code") } }),
			});
		} else {
			items.unshift(__("گزینه خالی = همه اقلام"));
		}
		fields.push({
			fieldname: "items_help",
			fieldtype: "HTML",
			options: `<div class="text-muted small">${items.join("<br>")}</div>`,
		});

		const dialog = new frappe.ui.Dialog({
			title: __(title),
			fields,
			primary_action_label: __("نمایش گزارش"),
			primary_action({ item_code, batch_no }) {
				dialog.hide();
				open(by_batch ? { item_code, batch_no } : { item_code: item_code || "" });
			},
		});
		dialog.show();
	}
})();
