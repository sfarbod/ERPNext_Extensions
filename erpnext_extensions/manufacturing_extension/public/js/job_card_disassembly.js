// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
//
// Job Card · disassembly cards: create from a submitted card, make the Manufacture, propose factors.
(() => {
	const API = "erpnext_extensions.manufacturing_extension.disassembly.api";
	const is_enabled = () => !!(frappe.boot.manufacturing_extension || {}).disassembly;
	const is_disassembly = (frm) => !!cint(frm.doc.custom_disassembly_job_card);
	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));

	async function call(method, args, freeze_message) {
		const { message } = await frappe.call({
			method: `${API}.${method}`,
			type: "POST",
			args,
			freeze: true,
			freeze_message,
		});
		return message;
	}

	function is_saved(frm, message) {
		if (!frm.is_new() && !frm.is_dirty()) return true;
		frappe.msgprint(__(message));
		return false;
	}

	function open_unsaved(doc) {
		const [local] = frappe.model.sync(doc);
		return frappe.set_route("Form", local.doctype, local.name);
	}

	// --- Create the card --------------------------------------------------------------------

	function add_create_button(frm) {
		if (frm.doc.docstatus !== 1 || frm.doc.is_corrective_job_card || !frm.doc.finished_good) return;
		frm.add_custom_button(__("دیس‌اسمبل"), () => {
			if (!is_saved(frm, "ابتدا تغییرات کارت مبدأ را ذخیره کنید.")) return;
			frappe.prompt(
				[
					{
						fieldname: "operation",
						fieldtype: "Link",
						options: "Operation",
						label: __("عملیات دیسپک"),
						reqd: 1,
						get_query: () => ({ filters: { is_corrective_operation: 1 } }),
					},
				],
				async ({ operation }) => {
					const card = await call("create_card", { job_card: frm.doc.name, operation });
					if (card) await open_unsaved(card);
				},
				__("دیس‌اسمبل"),
				__("باز کردن کارت خام")
			);
		});
	}

	// --- Manufacture ------------------------------------------------------------------------

	async function make_manufacture(frm) {
		if (!is_saved(frm, "ابتدا کارت را ذخیره کنید.")) return;
		if (frm.doc.docstatus !== 1) {
			frappe.msgprint(__("ابتدا کارت دیس‌اسمبل را سابمیت کنید."));
			return;
		}
		if (frm._making_disassembly_entry) return;
		frm._making_disassembly_entry = true;
		try {
			const result = await call(
				"make_manufacture",
				{ job_card: frm.doc.name },
				__("آماده‌سازی سند دیس‌اسمبل…")
			);
			if (result?.existing) {
				await frappe.set_route("Form", "Stock Entry", result.existing);
			} else if (result?.doc) {
				await open_unsaved(result.doc);
			}
		} finally {
			frm._making_disassembly_entry = false;
		}
	}

	// Core's own buttons call these through frm.events, so the replacement has to sit there.
	function wrap_core_events(frm) {
		const replacements = {
			make_manufacture_stock_entry: () => make_manufacture,
			// completing the job only records the work; stock is posted from the draft
			make_time_log: (core) => (form, args, ...rest) =>
				core.call(frm.events, form, { ...(args || {}), auto_submit: 0 }, ...rest),
		};
		for (const [name, replace] of Object.entries(replacements)) {
			const core = frm.events[name];
			if (!core || core.handles_disassembly) continue;
			const replacement = replace(core);
			const wrapped = function (form, ...args) {
				return is_disassembly(form) ? replacement(form, ...args) : core.call(this, form, ...args);
			};
			wrapped.handles_disassembly = true;
			frm.events[name] = wrapped;
		}
	}

	// --- Form -------------------------------------------------------------------------------

	function configure(frm) {
		wrap_core_events(frm);
		if (!is_disassembly(frm)) return;

		const is_locked = frm.doc.docstatus === 0 ? 0 : 1;
		const properties = {
			finished_good: {
				read_only: is_locked,
				reqd: 1,
				label: __("نیمه‌ساختهٔ بازیافتی (خروجی اصلی)"),
			},
			for_quantity: { label: __("مقدار برنامه‌ریزی‌شدهٔ خروجی اصلی") },
			operation: { read_only: is_locked },
			items: { hidden: 0, read_only: is_locked },
			pending_qty: { read_only: 1 },
			work_order: { read_only: 1 },
			for_job_card: { read_only: 1 },
			for_operation: { read_only: 1 },
			skip_material_transfer: { read_only: 1 },
			backflush_from_wip_warehouse: { read_only: 1 },
		};
		for (const [fieldname, values] of Object.entries(properties)) {
			for (const [property, value] of Object.entries(values)) {
				frm.set_df_property(fieldname, property, value);
			}
		}
		frm.set_query("operation", () => ({ filters: { is_corrective_operation: 1 } }));
		frm.set_query("finished_good", () => ({
			filters: { is_stock_item: 1, disabled: 0, has_serial_no: 0 },
		}));
	}

	function add_card_buttons(frm) {
		if (frm.is_new() || frm.doc.docstatus > 1 || !frm.perm?.some((permission) => permission.write)) {
			return;
		}
		frm.add_custom_button(__("بازخوانی گردش مواد دیس‌اسمبل"), async () => {
			if (!is_saved(frm, "ابتدا تغییرات را ذخیره کنید.")) return;
			await call("sync_material_movements", { job_card: frm.doc.name });
			await frm.reload_doc();
		});
		frm.add_custom_button(__("پیشنهاد ضرایب تسهیم"), () => propose_factors(frm));
	}

	// --- Cost factors -----------------------------------------------------------------------

	const list = (lines) => `<ul>${lines.map((line) => `<li>${line}</li>`).join("")}</ul>`;

	async function propose_factors(frm) {
		if (!is_saved(frm, "ابتدا جاب‌کارد را ذخیره کنید.")) return;
		const proposal = await call("propose_factors", { job_card: frm.doc.name }, __("در حال محاسبه ضرایب…"));
		if (!proposal) return;
		if (!proposal.can_apply) {
			const reasons = [...proposal.errors];
			if (proposal.posted_manufacture.length) {
				reasons.unshift(
					"برای این جاب‌کارد سند تولید سابمیت‌شده وجود دارد و امکان تغییر ضرایب نیست."
				);
			}
			frappe.msgprint({
				title: __("علت توقف محاسبه ضرایب"),
				indicator: "orange",
				message: list(reasons.map(escape)),
			});
			return;
		}
		confirm_factors(frm, proposal);
	}

	function get_proposal_html({ rows, reject_rows, warnings }) {
		const format = (value) => Number(value).toLocaleString("en-US", { maximumFractionDigits: 9 });
		const table_rows = rows
			.map(
				(row) => `<tr>
					<td>${escape(row.idx)}</td>
					<td>${escape(row.item_code)}<br>${escape(row.item_name)}</td>
					<td>${format(row.suggested_factor)}</td>
				</tr>`
			)
			.join("");
		const rejects = reject_rows.map(
			(row) => `${escape(row.item_code)} — ${format(row.qty)} ${escape(row.stock_uom)}`
		);
		return `
			<p>ضرایب پیشنهادی محاسبه شده‌اند. برای اقلام چندبچ، بچ با بیشترین مقدار مصرف، مرجع نرخ است.
				برای ثبت ضرایب روی جاب‌کارد، تأیید کنید.</p>
			${warnings.length ? list(warnings.map(escape)) : ""}
			${
				rejects.length
					? `<p>Scrap محصول خروجی نیز در تسهیم لحاظ شده است؛ ضریب مؤثر آن در سند تولید خودکار ۱ خواهد بود:</p>
						${list(rejects)}`
					: ""
			}
			<div class="table-responsive">
				<table class="table table-bordered">
					<thead><tr><th>ردیف</th><th>کالا</th><th>ضریب پیشنهادی</th></tr></thead>
					<tbody>${table_rows}</tbody>
				</table>
			</div>`;
	}

	function confirm_factors(frm, proposal) {
		const dialog = new frappe.ui.Dialog({
			title: __("تأیید ضرایب دیسپک"),
			size: "large",
			fields: [{ fieldname: "result", fieldtype: "HTML", options: get_proposal_html(proposal) }],
			primary_action_label: __("تأیید و ثبت ضرایب"),
			async primary_action() {
				if (frm.is_dirty() || String(frm.doc.modified) !== String(proposal.modified)) {
					frappe.msgprint(__("جاب‌کارد تغییر کرده است؛ پنجره را ببندید و دوباره پیشنهاد بگیرید."));
					return;
				}
				dialog.disable_primary_action();
				try {
					await call("apply_factors", {
						job_card: frm.doc.name,
						modified: proposal.modified,
						fingerprint: proposal.fingerprint,
						reference_choices: proposal.reference_choices,
						input_choices: proposal.input_choices,
					});
				} finally {
					// after a refusal the preview is out of date, so it has to be fetched again
					dialog.hide();
				}
				await frm.reload_doc();
				frappe.show_alert({ message: __("ضرایب ثبت شد."), indicator: "green" });
			},
		});
		dialog.show();
	}

	frappe.ui.form.on("Job Card", {
		setup(frm) {
			if (!is_enabled()) return;
			wrap_core_events(frm);
		},

		refresh(frm) {
			if (!is_enabled()) return;
			configure(frm);
			if (!is_disassembly(frm)) {
				add_create_button(frm);
				return;
			}
			add_card_buttons(frm);
			// core sets some of the same properties from calls that finish after refresh
			frappe.after_ajax(() => configure(frm));
		},

		async finished_good(frm) {
			if (!is_enabled() || !is_disassembly(frm) || !frm.doc.finished_good) return;
			const { message } = await frappe.db.get_value("Item", frm.doc.finished_good, "stock_uom");
			if (message) await frm.set_value("stock_uom", message.stock_uom);
		},
	});
})();
