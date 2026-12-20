# erpnext_extensions 5.8.26

## Fixed Asset Reconciliation & Exception Report

### Environment

- Prior version: **5.8.25** → **5.8.26**
- Site: `development.localhost`
- ERPNext: 16.63.0
- Frappe: 16.65.0

### What was added

Read-only Script Report **Fixed Asset Reconciliation** covering:

1. Purchase Receipt / Purchase Invoice without a matching Asset
2. Fixed Asset without a Purchase Receipt, with opening-balance classification
3. Asset Category vs actual GL account mapping
4. Asset Register vs GL, including shared-account aggregation
5. Depreciation reconciliation at Asset, Category and GL level
6. Reconciliation summary with non-additive totals

Desk actions:

- **Generate Report** recalculates from the selected filters and shows the generation timestamp, company, fiscal year, dates, and reporting mode.
- **Rebuild Report** asks for confirmation, invalidates reconciliation document caches, and recalculates from current ERPNext data.

The report stays a live Script Report. Prepared Report automation is disabled only for Fixed Asset Reconciliation because generation exceeds Frappe's 15-second threshold.

Review follow-up is stored only in **Fixed Asset Reconciliation Review**. Calculated exceptions always refresh from live ERPNext data. Rebuild does not delete or reset review records.

### Safety

No accounting documents, Assets, category mappings, or GL entries are changed by the report.
