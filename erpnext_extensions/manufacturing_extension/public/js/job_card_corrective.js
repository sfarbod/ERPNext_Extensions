// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
//
// Corrective Job Cards for semi-finished goods: create one from a finished card, record its output and
// rebuild its counters. Changing For Quantity needs nothing here: the form asks the server for the
// materials, and the server keeps a corrective card's own rows.

(() => {
	const API = "erpnext_extensions.manufacturing_extension.corrective.api";
	const FIXED_FIELDS = [
		"work_order",
		"for_job_card",
		"for_operation",
		"finished_good",
		"skip_material_transfer",
		"backflush_from_wip_warehouse",
	];

	const enabled = () => !!(frappe.boot.manufacturing_extension || {}).corrective;
	const is_corrective = ({ doc }) =>
		!!(
			doc.is_corrective_job_card &&
			!doc.custom_disassembly_job_card &&
			doc.finished_good &&
			doc.for_job_card
		);
	const call = (method, args) => frappe.call({ method: `${API}.${method}`, args, freeze: true });

	async function make_manufacture(frm, submit) {
		if (frm.is_new() || frm.is_dirty()) {
			frappe.msgprint(__("ابتدا تغییرات کارت را ذخیره کنید."));
			return;
		}
		if (frm.doc.docstatus !== 1) {
			frappe.msgprint(__("ابتدا کارت اصلاحی را سابمیت کنید."));
			return;
		}
		if (frm._corrective_busy) return;
		frm._corrective_busy = true;
		try {
			const { message } = await call("make_manufacture_entry", {
				job_card: frm.doc.name,
				submit: submit ? 1 : 0,
			});
			if (message?.name) await frappe.set_route("Form", "Stock Entry", message.name);
		} finally {
			frm._corrective_busy = false;
		}
	}

	// Core calls these two through frm.events, so they are replaced there, once per form.
	function wrap_core_actions(frm) {
		if (frm._corrective_wrapped) return;
		frm._corrective_wrapped = true;

		const record_output = frm.events.make_manufacture_stock_entry;
		frm.events.make_manufacture_stock_entry = function (form, submit) {
			if (is_corrective(form)) return make_manufacture(form, submit);
			return record_output.call(this, form, submit);
		};

		const make_time_log = frm.events.make_time_log;
		frm.events.make_time_log = function (form, args) {
			// Complete Job only reports the work; the stock entry is made with Record Output
			return make_time_log.call(this, form, is_corrective(form) ? { ...args, auto_submit: 0 } : args);
		};

		frm.set_query("operation", () =>
			is_corrective(frm)
				? { filters: { is_corrective_operation: 1 } }
				: {
						query: "erpnext.manufacturing.doctype.job_card.job_card.get_operations",
						filters: { work_order: frm.doc.work_order },
				  }
		);
	}

	async function show_create_dialog(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("ابتدا کارت مبدأ را ذخیره کنید."));
			return;
		}
		const { message: info } = await call("get_rework_info", { job_card: frm.doc.name });
		if (!info) return;

		const dialog = new frappe.ui.Dialog({
			title: __("ایجاد کارت اصلاحی نیمه‌ساخته"),
			fields: [
				{
					fieldtype: "Link",
					options: "Operation",
					fieldname: "operation",
					label: __("عملیات اصلاحی"),
					reqd: 1,
					get_query: () => ({ filters: { is_corrective_operation: 1 } }),
				},
				{
					fieldtype: "Float",
					fieldname: "qty",
					label: __("مقدار ورودی اصلاحی"),
					reqd: 1,
					description: `سقف خروجی ثبت‌شدهٔ مبدأ: ${flt(
						info.maximum
					)}؛ موجودی واقعی هنگام انتقال کنترل می‌شود.`,
				},
				{
					fieldtype: "Link",
					options: "Warehouse",
					fieldname: "warehouse",
					label: __("انبار مبدأ"),
					reqd: 1,
					default: info.warehouse,
					get_query: () => ({ filters: { company: frm.doc.company, is_group: 0, disabled: 0 } }),
				},
				{
					fieldtype: "Link",
					options: "Batch",
					fieldname: "batch_no",
					label: __("بچ همان پارت"),
					default: info.batch_no,
					get_query: () => ({ filters: { item: frm.doc.finished_good } }),
				},
			],
			primary_action_label: __("ساخت کارت"),
			async primary_action(values) {
				dialog.disable_primary_action();
				try {
					const { message } = await call("create_corrective_card", {
						...values,
						job_card: frm.doc.name,
					});
					if (message?.job_card) {
						dialog.hide();
						await frappe.set_route("Form", "Job Card", message.job_card);
					}
				} finally {
					dialog.enable_primary_action();
				}
			},
		});
		dialog.show();
	}

	async function rebuild_quantities(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("ابتدا تغییرات کارت را ذخیره کنید."));
			return;
		}
		await call("rebuild_quantities", { job_card: frm.doc.name });
		await frm.reload_doc();
	}

	frappe.ui.form.on("Job Card", {
		setup(frm) {
			if (enabled()) wrap_core_actions(frm);
		},

		refresh(frm) {
			if (!enabled()) return;
			const { doc } = frm;

			if (is_corrective(frm)) {
				for (const fieldname of FIXED_FIELDS) {
					frm.set_df_property(fieldname, "read_only", 1);
				}
				if (!frm.is_new() && doc.docstatus !== 2) {
					frm.add_custom_button(
						__("تطبیق فیلدهای کارت اصلاحی"),
						() => rebuild_quantities(frm),
						__("Actions")
					);
				}
				return;
			}

			if (
				doc.docstatus === 1 &&
				!doc.is_corrective_job_card &&
				doc.finished_good &&
				doc.track_semi_finished_goods
			) {
				frm.add_custom_button(__("Corrective Job Card"), () => show_create_dialog(frm), __("Make"));
			}
		},
	});
})();
