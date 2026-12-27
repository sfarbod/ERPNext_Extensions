// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
const CUTOVER = "erpnext_extensions.manufacturing_extension.cutover";

frappe.ui.form.on("Manufacturing Extension Settings", {
	refresh(frm) {
		frappe.call({ method: `${CUTOVER}.preview` }).then(({ message }) => {
			render_status(frm, message);
			frm.clear_custom_buttons();
			const on = message.features.filter((row) => row.enabled);
			const off = message.features.filter((row) => !row.enabled);
			if (off.length) add_feature_button(frm, __("Enable Features"), "apply", off);
			if (on.length) add_feature_button(frm, __("Roll Back Features"), "rollback", on);
			for (const [group, label] of [
				["retired_now", __("Disable Obsolete Scripts")],
				["retired_after_test", __("Disable Scripts ERPNext Covers (Test First)")],
			]) {
				if (message.retire[group].length) add_retire_button(frm, label, "retire", group);
				if (JSON.parse(frm.doc.cutover_log || "{}")[group]?.length) {
					add_retire_button(frm, __("Undo: {0}", [label]), "restore_retired", group);
				}
			}
		});
	},
});

function render_status(frm, data) {
	const escape = frappe.utils.escape_html;
	const rows = data.features.map((row) => {
		const state = row.enabled ? __("App") : row.live_scripts.length ? __("Site scripts") : __("Off");
		const clash = row.enabled && row.live_scripts.length ? ` ⚠ ${__("Scripts still active")}` : "";
		const scripts = row.live_scripts.map(([, name]) => `<div>${escape(name)}</div>`).join("");
		return `<tr><td>${escape(row.label)}</td><td>${state}${clash}</td><td>${scripts}</td></tr>`;
	});
	frm.get_field("intro").$wrapper.html(`<table class="table table-bordered">
		<thead><tr><th>${__("Feature")}</th><th>${__("Runs From")}</th><th>${__("Active Site Scripts")}</th></tr></thead>
		<tbody>${rows.join("")}</tbody></table>`);
}

function run(frm, method, args) {
	return frappe
		.call({ method: `${CUTOVER}.${method}`, type: "POST", args, freeze: true })
		.then(() => frm.reload_doc());
}

function add_feature_button(frm, label, method, features) {
	frm.add_custom_button(label, () => {
		const dialog = new frappe.ui.Dialog({
			title: label,
			fields: [
				{
					fieldname: "features",
					fieldtype: "MultiCheck",
					options: features.map((row) => ({ label: row.label, value: row.key })),
				},
			],
			primary_action_label: label,
			primary_action() {
				const chosen = dialog.get_values()?.features || [];
				if (!chosen.length) return;
				dialog.hide();
				run(frm, method, { features: chosen });
			},
		});
		dialog.show();
	});
}

function add_retire_button(frm, label, method, group) {
	frm.add_custom_button(label, () => run(frm, method, { group }), __("Scripts Without Replacement"));
}
