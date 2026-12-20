// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

const FA_RECON_GENERATE = "Generate Report";
const FA_RECON_REBUILD = "Rebuild Report";
const FA_RECON_PREPARE_REBUILD =
	"erpnext_extensions.fixed_asset.services.reconciliation_actions.prepare_rebuild";

function fa_recon_icon(name) {
	try {
		return frappe.utils.icon(name, "sm");
	} catch (e) {
		return "";
	}
}

function fa_recon_validate_filters(report) {
	const company = report.get_filter_value("company");
	const from_date = report.get_filter_value("from_date");
	const to_date = report.get_filter_value("to_date");
	const fiscal_year = report.get_filter_value("fiscal_year");
	if (!company) {
		frappe.msgprint(__("Company is mandatory"));
		return false;
	}
	if ((!from_date || !to_date) && !fiscal_year) {
		frappe.msgprint(__("From Date, To Date or Fiscal Year is required"));
		return false;
	}
	if (!from_date || !to_date) {
		frappe.msgprint(__("From Date and To Date are required"));
		return false;
	}
	if (from_date > to_date) {
		frappe.msgprint(__("From Date cannot be after To Date"));
		return false;
	}
	return true;
}

function fa_recon_set_buttons_disabled(report, disabled) {
	(report._fa_recon_buttons || []).forEach(($btn) => {
		if ($btn && $btn.prop) {
			$btn.prop("disabled", disabled);
		}
	});
}

function fa_recon_patch_filter_values(report) {
	if (report._fa_recon_filters_patched) {
		return;
	}
	const original = report.get_filter_values.bind(report);
	report.get_filter_values = function (raise) {
		const values = original(raise) || {};
		values.generation_action = report._fa_recon_action || "Refresh";
		if (report._fa_recon_rebuild_nonce) {
			values.rebuild_nonce = report._fa_recon_rebuild_nonce;
		}
		return values;
	};
	report._fa_recon_filters_patched = true;
}

function fa_recon_set_hidden_filter(report, fieldname, value) {
	const previous = report._no_refresh;
	report._no_refresh = true;
	const filter = report.get_filter(fieldname);
	if (filter) {
		filter.set_value(value);
		filter.value = value;
	}
	report._no_refresh = previous;
}

function fa_recon_wait_until_loaded(report, timeout_ms) {
	const started = Date.now();
	return new Promise((resolve, reject) => {
		const timer = setInterval(() => {
			const loading_visible =
				report.$loading && report.$loading.is && report.$loading.is(":visible");
			if (!loading_visible) {
				clearInterval(timer);
				resolve();
				return;
			}
			if (Date.now() - started > timeout_ms) {
				clearInterval(timer);
				reject(new Error(__("Fixed Asset Reconciliation timed out")));
			}
		}, 250);
	});
}

function fa_recon_guard_refresh(report) {
	if (report._fa_recon_guarded) {
		return;
	}
	const original_refresh = report.refresh.bind(report);
	report._fa_recon_original_refresh = original_refresh;
	report.refresh = function () {
		if (report._fa_recon_busy) {
			frappe.show_alert({
				message: __("Fixed Asset Reconciliation is already running. Please wait."),
				indicator: "orange",
			});
			return Promise.resolve();
		}
		report._fa_recon_busy = true;
		fa_recon_set_buttons_disabled(report, true);
		const finish = (ok, err) => {
			report._fa_recon_busy = false;
			report._fa_recon_action = "Refresh";
			fa_recon_set_buttons_disabled(report, false);
			frappe.dom.unfreeze();
			if (!ok && err) {
				frappe.msgprint({
					title: __("Report failed"),
					message: err.message || String(err),
					indicator: "red",
				});
			}
		};
		let result;
		try {
			result = original_refresh.apply(report, arguments);
		} catch (err) {
			finish(false, err);
			throw err;
		}
		if (result && typeof result.then === "function") {
			return result
				.then((value) => {
					finish(true);
					return value;
				})
				.catch((err) => {
					finish(false, err);
					throw err;
				});
		}
		return fa_recon_wait_until_loaded(report, 130000)
			.then(() => finish(true))
			.catch((err) => {
				finish(false, err);
				throw err;
			});
	};
	report._fa_recon_guarded = true;
}

async function fa_recon_run_action(report, action) {
	if (report._fa_recon_busy) {
		frappe.show_alert({
			message: __("Fixed Asset Reconciliation is already running. Please wait."),
			indicator: "orange",
		});
		return;
	}
	if (!fa_recon_validate_filters(report)) {
		return;
	}
	const freeze_label =
		action === FA_RECON_REBUILD
			? __("Rebuilding Fixed Asset Reconciliation from latest ERPNext data...")
			: __("Generating Fixed Asset Reconciliation...");
	frappe.dom.freeze(freeze_label);
	fa_recon_set_buttons_disabled(report, true);
	try {
		report._fa_recon_action = action;
		if (action === FA_RECON_REBUILD) {
			await frappe.xcall(FA_RECON_PREPARE_REBUILD, {
				filters: report.get_filter_values(),
			});
			report._fa_recon_rebuild_nonce = String(Date.now());
			fa_recon_set_hidden_filter(report, "rebuild_nonce", report._fa_recon_rebuild_nonce);
		}
		fa_recon_set_hidden_filter(report, "generation_action", action);
		const refresh_result = report.refresh();
		if (refresh_result && typeof refresh_result.then === "function") {
			await refresh_result;
		} else {
			await fa_recon_wait_until_loaded(report, 130000);
		}
		const generated_at = frappe.datetime.now_datetime();
		frappe.show_alert({
			message:
				action === FA_RECON_REBUILD
					? __("Fixed Asset Reconciliation rebuilt at {0}", [generated_at])
					: __("Fixed Asset Reconciliation generated at {0}", [generated_at]),
			indicator: "green",
		});
	} catch (err) {
		report._fa_recon_action = "Refresh";
		report._fa_recon_busy = false;
		frappe.dom.unfreeze();
		fa_recon_set_buttons_disabled(report, false);
		frappe.msgprint({
			title: action === FA_RECON_REBUILD ? __("Rebuild failed") : __("Generate failed"),
			message: (err && err.message) || __("Fixed Asset Reconciliation could not be completed."),
			indicator: "red",
		});
	}
}

function fa_recon_decorate_button($btn, icon, label) {
	if ($btn && $btn.html) {
		$btn.html(`${fa_recon_icon(icon)}<span class="ml-1">${label}</span>`);
		$btn.attr("title", label);
		$btn.attr("aria-label", label);
	}
}

function fa_recon_add_buttons(report) {
	const generate_label = __("Generate Report");
	const rebuild_label = __("Rebuild Report");
	const $generate = report.page.add_inner_button(generate_label, () =>
		fa_recon_run_action(report, FA_RECON_GENERATE)
	);
	const $rebuild = report.page.add_inner_button(rebuild_label, () => {
		if (report._fa_recon_busy) {
			frappe.show_alert({
				message: __("Fixed Asset Reconciliation is already running. Please wait."),
				indicator: "orange",
			});
			return;
		}
		frappe.confirm(
			__(
				"Rebuild the Fixed Asset Reconciliation report using the latest ERPNext data? This may take several seconds."
			) +
				"<br><br>" +
				__(
					"This operation recalculates the report only. It does not modify accounting documents or Asset records."
				),
			() => fa_recon_run_action(report, FA_RECON_REBUILD)
		);
	});
	fa_recon_decorate_button($generate, "play", generate_label);
	fa_recon_decorate_button($rebuild, "refresh-cw", rebuild_label);
	report._fa_recon_buttons = [$generate, $rebuild];
	if ($generate && $generate.addClass) {
		$generate.addClass("btn-primary");
	}
}

frappe.query_reports["Fixed Asset Reconciliation"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "fiscal_year",
			label: __("Fiscal Year"),
			fieldtype: "Link",
			options: "Fiscal Year",
			default: erpnext.utils.get_fiscal_year(frappe.datetime.get_today()),
			on_change: function () {
				const fy = frappe.query_report.get_filter_value("fiscal_year");
				if (!fy) {
					return;
				}
				frappe.db.get_value("Fiscal Year", fy, ["year_start_date", "year_end_date"]).then((r) => {
					if (!r.message) {
						return;
					}
					frappe.query_report.set_filter_value("from_date", r.message.year_start_date);
					frappe.query_report.set_filter_value("to_date", r.message.year_end_date);
				});
			},
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.get_today(),
		},
		{
			fieldname: "reconciliation_mode",
			label: __("Reconciliation Mode"),
			fieldtype: "Select",
			options: "Period Movement\nCumulative Balance",
			default: "Period Movement",
		},
		{
			fieldname: "view",
			label: __("View"),
			fieldtype: "Select",
			options:
				"Exception Register\nReconciliation Summary\nRegister vs GL\nDepreciation Reconciliation",
			default: "Exception Register",
		},
		{
			fieldname: "asset_category",
			label: __("Asset Category"),
			fieldtype: "Link",
			options: "Asset Category",
		},
		{
			fieldname: "fixed_asset_account",
			label: __("Fixed Asset Account"),
			fieldtype: "Link",
			options: "Account",
			get_query: () => ({ filters: { account_type: "Fixed Asset", is_group: 0 } }),
		},
		{
			fieldname: "accumulated_depreciation_account",
			label: __("Accumulated Depreciation Account"),
			fieldtype: "Link",
			options: "Account",
			get_query: () => ({ filters: { account_type: "Accumulated Depreciation", is_group: 0 } }),
		},
		{
			fieldname: "depreciation_expense_account",
			label: __("Depreciation Expense Account"),
			fieldtype: "Link",
			options: "Account",
			get_query: () => ({ filters: { account_type: "Depreciation", is_group: 0 } }),
		},
		{
			fieldname: "exception_type",
			label: __("Exception Type"),
			fieldtype: "Select",
			options:
				"\nPurchase Receipt without Fixed Asset\nFixed Asset without Purchase Receipt\nAsset Category and GL Account Mapping Mismatch\nFixed Asset Register versus GL Reconciliation\nDepreciation Reconciliation\nReconciliation Summary",
		},
		{
			fieldname: "exception_status",
			label: __("Exception Status"),
			fieldtype: "Select",
			options: "\nOpen\nNeeds Review\nExplained\nResolved",
		},
		{
			fieldname: "priority",
			label: __("Priority"),
			fieldtype: "Select",
			options: "\nCritical\nHigh\nMedium\nLow",
		},
		{
			fieldname: "generation_action",
			label: __("Generation Action"),
			fieldtype: "Data",
			hidden: 1,
			default: "Refresh",
		},
		{
			fieldname: "rebuild_nonce",
			label: __("Rebuild Nonce"),
			fieldtype: "Data",
			hidden: 1,
		},
	],
	onload: function (report) {
		report.ignore_prepared_report = true;
		fa_recon_patch_filter_values(report);
		fa_recon_guard_refresh(report);
		fa_recon_add_buttons(report);
	},
	formatter: function (value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "priority" && data && data.priority) {
			const colors = { Critical: "red", High: "orange", Medium: "blue", Low: "gray" };
			const color = colors[data.priority] || "gray";
			value = `<span class="indicator-pill ${color}">${data.priority}</span>`;
		}
		if (column.fieldname === "calculated_status" && data && data.calculated_status === "Open") {
			value = `<span class="indicator-pill red">${data.calculated_status}</span>`;
		}
		return value;
	},
};
