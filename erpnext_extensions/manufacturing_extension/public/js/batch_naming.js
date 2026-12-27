// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

// Show the batch ID that a new batch will get. The server assigns the final number on insert.
(() => {
	frappe.ui.form.on("Batch", { item: update_batch_id, custom_batch_no: update_batch_id });

	async function update_batch_id(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).stock_entry_tools || !frm.is_new()) return;
		const { item, custom_batch_no: batch_no } = frm.doc;
		if (!item || !batch_no) return;
		const { message } = await frappe.call({
			method: "erpnext_extensions.manufacturing_extension.tools.batch_naming.preview_batch_id",
			type: "GET",
			args: { item, batch_no },
		});
		// skip an answer that arrives after another edit
		if (frm.doc.item === item && frm.doc.custom_batch_no === batch_no) frm.set_value("batch_id", message);
	}
})();
