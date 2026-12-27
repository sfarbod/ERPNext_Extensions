// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
//
// Stock Entry · lock the fields that a disassembly Job Card decides.
frappe.ui.form.on("Stock Entry", {
	async refresh(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).disassembly) return;
		const { name, job_card, docstatus } = frm.doc;
		if (!job_card || docstatus !== 0) return;
		const { message } = await frappe.db.get_value("Job Card", job_card, "custom_disassembly_job_card");
		if (!cint(message?.custom_disassembly_job_card) || frm.doc.name !== name) return;

		for (const fieldname of [
			"work_order",
			"job_card",
			"from_bom",
			"bom_no",
			"fg_completed_qty",
			"process_loss_qty",
		]) {
			frm.set_df_property(fieldname, "read_only", 1);
		}
		frm.set_intro(
			__(
				"این سند متعلق به کارت دیس‌اسمبل است. بچ خروجی‌ها را با توجه به کد همان کالا تعیین کنید. مقادیر مصرف و خروجی از کارت و انتقال‌های واقعی کنترل می‌شوند."
			),
			"blue"
		);
	},
});
