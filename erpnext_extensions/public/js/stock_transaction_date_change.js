// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
// Loaded with the desk: Frappe does not load doctype_js for a DocType created on the site.

(() => {
	const enabled = () => (frappe.boot.manufacturing_extension || {}).date_change;

	frappe.ui.form.on("Stock Transaction Date Change", {
		setup(frm) {
			if (!enabled()) return;
			frm.set_query("voucher_no", () => ({ filters: { docstatus: 1 } }));
		},

		refresh(frm) {
			if (!enabled()) return;
			frm.trigger("render_status");

			if (!frm.is_new() && ["Pending", "Failed"].includes(frm.doc.status)) {
				frm.page.set_primary_action(__("Apply Date Change"), () => frm.trigger("apply_change"));
			}

			if (frm.doc.status === "Completed") {
				frm.disable_save();
				frm.fields.forEach((f) => {
					if (f.df.fieldtype !== "Section Break" && f.df.fieldtype !== "Column Break") {
						frm.set_df_property(f.df.fieldname, "read_only", 1);
					}
				});
				if (frm.doc.repost_item_valuation) {
					frm.add_custom_button(__("Repost Item Valuation"), () =>
						frappe.set_route("Form", "Repost Item Valuation", frm.doc.repost_item_valuation)
					);
				}
			}
			if (frm.doc.voucher_type && frm.doc.voucher_no) {
				frm.add_custom_button(__(frm.doc.voucher_type), () =>
					frappe.set_route("Form", frm.doc.voucher_type, frm.doc.voucher_no)
				);
			}
		},

		render_status(frm) {
			if (frm.is_new()) return;
			const colors = { Pending: "orange", Completed: "green", Failed: "red" };
			frm.page.set_indicator(__(frm.doc.status), colors[frm.doc.status] || "gray");
			if (frm.doc.status === "Completed" && frm.doc.repost_item_valuation) {
				frappe.db.get_value("Repost Item Valuation", frm.doc.repost_item_valuation, "status").then((r) => {
					const s = r.message && r.message.status;
					const map = { Queued: "orange", "In Progress": "blue", Completed: "green", Failed: "red", Skipped: "gray" };
					frm.set_intro(__("Date change applied. Status of the first Repost Item Valuation: {0}. The Log lists all of them.", [`<b>${__(s || "Unknown")}</b>`]),
						map[s] || "blue");
				});
			} else if (frm.doc.status === "Failed") {
				frm.set_intro(__("Validation failed – see the Log below. Fix the request and apply again."), "red");
			} else if (frm.doc.status === "Pending") {
				frm.set_intro(__("Saved. Click <b>Apply Date Change</b> to move the transaction and repost dependent documents."), "orange");
			}
		},

		voucher_type(frm) {
			if (!enabled()) return;
			if (frm.doc.voucher_no) frm.set_value("voucher_no", null);
			frm.set_value("transaction_detail", null);
			frm.set_value("current_posting_date", null);
			frm.set_value("current_posting_time", null);
		},

		voucher_no(frm) {
			if (!enabled() || !frm.doc.voucher_type || !frm.doc.voucher_no) return;
			const detail = frm.doc.voucher_type === "Stock Entry" ? "stock_entry_type" : "supplier_name";
			frappe.db.get_value(frm.doc.voucher_type, frm.doc.voucher_no, ["posting_date", "posting_time", detail]).then((r) => {
				if (!r.message) return;
				frm.set_value("current_posting_date", r.message.posting_date);
				frm.set_value("current_posting_time", r.message.posting_time);
				frm.set_value("transaction_detail", r.message[detail]);
				if (!frm.doc.new_posting_time) frm.set_value("new_posting_time", r.message.posting_time);
			});
		},

		async apply_change(frm) {
			if (frm.is_dirty()) await frm.save();

			const from = `${frappe.datetime.str_to_user(frm.doc.current_posting_date)} ${frm.doc.current_posting_time || ""}`;
			const to = `${frappe.datetime.str_to_user(frm.doc.new_posting_date)} ${frm.doc.new_posting_time || frm.doc.current_posting_time || ""}`;

			frappe.confirm(
				__("Move {0} <b>{1}</b> from <b>{2}</b> to <b>{3}</b>?<br><br>This re-dates the document, its Stock Ledger and GL entries and Serial & Batch Bundles, then reposts all dependent stock and GL entries.",
					[__(frm.doc.voucher_type), frappe.utils.escape_html(frm.doc.voucher_no), from, to]),
				() => {
					frappe.call({
						method: "erpnext_extensions.manufacturing_extension.tools.date_change.apply",
						type: "POST",
						args: { name: frm.doc.name },
						freeze: true,
						freeze_message: __("Applying date change and queuing repost..."),
						callback(r) {
							const m = r.message || {};
							frm.reload_doc();
							if (m.ok) {
								frappe.msgprint({
									title: __("Date change applied"),
									indicator: "green",
									message: __("{0} moved to {1}.<br>Repost Item Valuation queued: <b>{2}</b>.",
										[m.voucher_no, m.new, m.reposts.join(", ")].map(frappe.utils.escape_html)),
								});
							} else if (m.errors) {
								frappe.msgprint({
									title: __("Negative stock check failed"),
									indicator: "red",
									message: __("Nothing was changed.") + "<br><br>" + m.errors.map(frappe.utils.escape_html).join("<br>"),
								});
							}
						},
					});
				}
			);
		},
	});
})();

if ((frappe.boot.manufacturing_extension || {}).date_change) {
	frappe.listview_settings["Stock Transaction Date Change"] = {
		add_fields: ["status"],
		get_indicator(doc) {
			const colors = { Pending: "orange", Completed: "green", Failed: "red" };
			return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
		},
	};
}
