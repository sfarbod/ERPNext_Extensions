# Account Explorer v5.8.20 — Root Cause Investigation Report

**Status:** Investigation only — **no fix implemented**  
**Date:** 2026-12-15  
**Site:** `development.localhost` only  
**Git:** branch `develop`, HEAD `7c99c04c8c8621aaf927e31269e54235eec5fde2` (unchanged by this task)

---

## Executive summary

The target Journal Entries **exist**, are **submitted**, and have **valid balanced GL Entries**. They are not missing from the database and are not lost in hierarchy / terminal carry-forward / residual classification.

They disappear from Account Explorer because every related GL Entry is posted with **Finance Book = `مالی`**, while Company **اسپاد فارمد دارو** has **`default_finance_book = NULL`**.

Account Explorer’s default finance-book filter (`include_default_finance_book_entries = 1` and no Finance Book selected) then allows only empty/null finance books:

```text
allowed = [""]   # because company default is NULL
WHERE finance_book IN ('') OR finance_book IS NULL
```

Result:

| Document | In DB | In AE (default filters) | In AE (Finance Book = مالی) |
| --- | --- | --- | --- |
| `ACC-JV-1405-182340` (Revaluation) | Yes, submitted, 2 GL rows | **Excluded** (0 GL kept by filter) | **Included** |
| `ACC-JV-1405-147807` (Depreciation) | Yes, submitted, 2 GL rows | **Excluded** | **Included** |

This is **independent of v5.7.43 terminal L3/L4/L5 carry-forward**. It is a finance-book scoping issue (configuration + AE default filter semantics + weak UX discoverability).

**Do not implement a fix until explicitly approved.**

---

## 1. Backup restoration verification

| Item | Result |
| --- | --- |
| Source backup | `20261215_104446-erp_espadpharmed_com-database.sql.gz` |
| Location found | `sites/development.localhost/private/backups/` |
| Integrity | `gzip -t` OK; MariaDB dump; Frappe metadata version **16.60.2** |
| Target site | **`development.localhost` only** (no production site present) |
| Pre-restore safety backup | `sites/preserved_dev_backups/v5820_restore_20261215_073347/pre_restore_safety/20261215_110348-development_localhost-database.sql.gz` (590 MiB, gzip OK) + site_config JSON |
| Preserved source copy | Same preserve folder (593 MiB) |
| Restore command | `bench --site development.localhost restore … --force --mariadb-root-password …` |
| Restore result | **Success** — “Site development.localhost has been restored” |
| DB identity after restore | `_19b2f83259cbf92a` (site DB; dump content from prod `_d19c1b5d2c65368a`) |
| Migrate | `bench --site development.localhost migrate` completed (flow-server socket warning only; unrelated) |
| Site health | `frappe.ping` → HTTP 200 |

### Version compatibility note

| Layer | Version |
| --- | --- |
| Backup Frappe metadata | 16.60.2 |
| Installed Frappe code (bench) | 16.65.0 |
| Installed ERPNext code | 16.63.0 |
| `erpnext_extensions` package / HEAD | **5.8.19** / `7c99c04` |
| Post-restore `bench list-apps` (DB-recorded) | frappe 16.60.2, erpnext 16.60.0, erpnext_extensions 5.8.19 |

Migrate completed successfully; site is operational for read-only investigation. No application upgrade beyond minimal migrate was performed. **No version bump to 5.8.20 was made** (investigation-only).

---

## 2. Environment and application versions (investigation host)

- Branch: `develop`
- HEAD: `7c99c04c8c8621aaf927e31269e54235eec5fde2`
- Working tree: pre-existing untracked `desk_timeline_lazy` files only; **no investigation commits**; **no AE code edits**
- Unrelated sites (`i3-sandbox.localhost`, `payroll-e2e.localhost`) untouched

---

## 3. Target Journal Entry status

### `ACC-JV-1405-182340`

| Field | Value |
| --- | --- |
| Exists | Yes |
| Company | اسپاد فارمد دارو |
| Posting date | 2026-05-21 → **2026-07-23** |
| Docstatus | **1 (Submitted)** |
| Voucher type | Journal Entry |
| Finance book (header) | **مالی** |
| Remark | Revaluation Entry against 4095 worth 294902514317.0 |
| Total Debit / Credit | 294,902,514,317 / 294,902,514,317 |

Child rows:

| Account | Debit | Credit | Cost Center | Account Type |
| --- | ---: | ---: | --- | --- |
| `121001 - ساختمانها - E` | 294,902,514,317 | 0 | 1200 - سربار تولید - E | Fixed Asset |
| `311303 - مازاد تجدید ارزیابی دارایی‌ها - E` | 0 | 294,902,514,317 | 1200 - سربار تولید - E | (Equity) |

### `ACC-JV-1405-147807`

| Field | Value |
| --- | --- |
| Exists | Yes |
| Company | اسپاد فارمد دارو |
| Posting date | 2026-05-21 |
| Docstatus | **1 (Submitted)** |
| Voucher type | **Depreciation Entry** |
| Finance book (header) | **مالی** |
| Remark | Depreciation Entry against 3725 worth 103303405.0 |
| Total Debit / Credit | 103,303,405 / 103,303,405 |

Child rows:

| Account | Debit | Credit | Cost Center | Account Type |
| --- | ---: | ---: | --- | --- |
| `611302 - هزینه استهلاک تاسیسات - E` | 103,303,405 | 0 | 1200 - سربار تولید - E | Depreciation |
| `121102 - استهلاک انباشته تاسیسات - E` | 0 | 103,303,405 | 1200 - سربار تولید - E | Accumulated Depreciation |

No cancellation / amendment linkage was required for the visibility failure: both documents are active submitted vouchers with non-cancelled GL.

---

## 4. Associated GL Entry evidence

Both vouchers produce **exactly 2 GL Entries**, `is_cancelled = 0`, finance_book = **`مالی`**, company = اسپاد فارمد دارو.

| Voucher | GL rows | Debit sum | Credit sum | Cancelled |
| --- | ---: | ---: | ---: | ---: |
| ACC-JV-1405-147807 | 2 | 103,303,405 | 103,303,405 | 0 |
| ACC-JV-1405-182340 | 2 | 294,902,514,317 | 294,902,514,317 | 0 |

Direct filter proof via Account Explorer’s own helper `_apply_finance_book_filters`:

| Finance Book in AE scope | GL rows kept for `ACC-JV-1405-182340` |
| --- | ---: |
| *(none / default)* | **0** |
| `مالی` | **2** |

Voucher axis (`get_voucher_summary`) with voucher_no filter:

| Voucher | FB unset | FB = مالی |
| --- | ---: | ---: |
| ACC-JV-1405-182340 | **0 rows** | **2 rows** |
| ACC-JV-1405-147807 | **0 rows** | **2 rows** |

---

## 5. Affected accounts and hierarchy

All four accounts are **enabled**, **6-digit**, **NestedSet terminals** (`children = 0`), compatible with L3 presentation and v5.7.43 carry-forward rules:

| Account | Code | Root | Type | is_group | Children | Hierarchy issue? |
| --- | --- | --- | --- | ---: | ---: | --- |
| 121001 - ساختمانها - E | 121001 | Asset | Fixed Asset | 0 | 0 | No |
| 311303 - مازاد تجدید ارزیابی دارایی‌ها - E | 311303 | Equity | — | 0 | 0 | No |
| 121102 - استهلاک انباشته تاسیسات - E | 121102 | Asset | Accumulated Depreciation | 0 | 0 | No |
| 611302 - هزینه استهلاک تاسیسات - E | 611302 | Expense | Depreciation | 0 | 0 | No |

### FY1405 GL split (empty FB vs مالی) — independent SQL

| Account | Empty-FB debit | Empty-FB credit | مالی debit | مالی credit |
| --- | ---: | ---: | ---: | ---: |
| 121001 | 8,501,329,265,010 | 4,214,925,134,368 | **294,902,514,317** | 0 |
| 311303 | 0 | 10,834,374,405,683 | 0 | **294,902,514,317** |
| 121102 | 0 | 0 | 0 | **1,850,070,073** (incl. related dep.) |
| 611302 | 0 | 0 | **1,850,070,073** | 0 |

Accounts with **only مالی** activity in FY1405 (would show as zero / vanish under `hide_zero_rows`): **2** — `121102`, `611302`.

---

## 6. Account Explorer execution trace

```text
UI request (default Document Scope)
  → AccountExplorerQuerySpec_from_client
      status.include_default_finance_book_entries = 1 (default)
      finance_book = None
      Company.default_finance_book = NULL
  → opening_balance / voucher_summary / voucher_gl_lines
      → apply_scoped_gle_filters
          → _apply_finance_book_filters  ★ exclusion happens here
  → measures aggregated / rows built
  → hierarchy / terminal carry-forward (v5.7.43) never sees excluded GL
  → frontend receives already-filtered totals/rows
```

**Stage where movement disappears:** backend GL filter `_apply_finance_book_filters` in `gle_filters.py`, **before** hierarchy grouping, residual classification, pagination, or UI rendering.

Not caused by:

- Missing JE / missing GL
- NestedSet / account code length / terminal carry-forward
- Classification residual
- Zero-row filter alone (though it amplifies “only مالی” accounts into invisibility)
- Party / dimension filters
- Debounce / cache fingerprint (fingerprints correctly include finance_book flags, but default scope excludes the data)

---

## 7. Independent SQL vs Account Explorer

Company FY1405 non-cancelled GL by finance book:

| finance_book | GL rows | Debit sum |
| --- | ---: | ---: |
| NULL/empty | 129,441 | 243,355,622,324,525 |
| **مالی** | **352** | **297,584,577,147** |

AE account-level totals (L3, hide_zero=0):

| Scope | Period debit total |
| --- | ---: |
| Default (no FB) | 217,584,975,018,313 |
| Finance Book = مالی | 217,882,559,595,460 |
| **Difference** | **297,584,577,147** (= full مالی debit sum) |

AE L3 account figures:

| Account | Default AE | AE + FB مالی | Matches SQL empty / مالی |
| --- | --- | --- | --- |
| 121001 | empty-only figures | empty+مالی figures | Yes |
| 311303 | empty-only figures | empty+مالی figures | Yes |
| 121102 | **0 / 0** | مالی figures | Yes |
| 611302 | **0 / 0** | مالی figures | Yes |

Same exclusion applies at L4/L5 (measures source is the same filtered GL). Voucher view likewise returns 0 rows for the target vouchers unless FB = مالی.

---

## 8. Exact root cause

### A. Observed behavior

**Expected (user):** Submitted depreciation / revaluation journals and their account turnover appear in Account Explorer under company + FY filters.

**Actual:** With default AE filters, those vouchers are absent from voucher view; accounts with only `مالی` GL show zero; mixed accounts understate period turnover by the `مالی` amount.

### B. Evidence

- JE + GL SQL (sections 3–4)
- Company `default_finance_book = NULL`
- Code: `erpnext_extensions/iran_accounting/account_explorer/gle_filters.py` → `_apply_finance_book_filters`
- Runtime: filter keeps **0** GL for `ACC-JV-1405-182340` when FB unset; **2** when FB = `مالی`
- Impact population: **176** submitted JVs / **352** GL rows with FB = `مالی` (175 Depreciation Entry + 1 Journal Entry revaluation)

### C. Root cause (precise)

In `_apply_finance_book_filters`, when:

1. `document_scope.status.include_default_finance_book_entries` is true (AE default), and  
2. `document_scope.finance_book` is empty, and  
3. `Company.default_finance_book` is null/empty,

the allowed set becomes **`[""]` only**, so any GL with `finance_book = 'مالی'` is excluded.

Responsible code:

```350:368:erpnext_extensions/iran_accounting/account_explorer/gle_filters.py
def _apply_finance_book_filters(query, gle, document_scope: DocumentScope):
	company_fb = frappe.get_cached_value("Company", document_scope.company, "default_finance_book")

	if document_scope.status.include_default_finance_book_entries:
		if document_scope.finance_book:
			...
		else:
			allowed = [company_fb, ""] if company_fb else [""]
			query = query.where((gle.finance_book.isin(allowed)) | gle.finance_book.isnull())
	else:
		...
```

### D. Impact scope

| Scope | Assessment |
| --- | --- |
| Only these two JVs? | **No** — 176 JVs / 352 GL rows on FB `مالی` |
| Voucher types | Almost all are **Depreciation Entry**; one **Revaluation** Journal Entry |
| Account types | Fixed Asset / Accumulated Depreciation / Depreciation expense / Equity revaluation surplus |
| Levels | GL measures → L3/L4/L5 summaries, voucher axis, drill-down lines (all use `apply_scoped_gle_filters`) |
| Other modules | Same filter path feeds party/currency/voucher pipelines that call `apply_scoped_gle_filters` |
| v5.7.43 terminal carry-forward | **Unrelated** — hierarchy never receives excluded GL |

### E. Recommended solution (not implemented)

Prefer a layered approach after product approval:

1. **Operational / data (fast, low code risk)**  
   - Set `Company.default_finance_book = مالی` for اسپاد فارمد دارو **if** that book is the intended primary book for statutory reporting.  
   - Then default AE (`include_default_finance_book_entries`) includes `مالی` + empty.

2. **Account Explorer product changes (v5.8.20 candidate)**  
   - **UX warning:** if named finance-book GL exists in scope and current filter excludes it, show Filter Summary / banner with excluded debit/credit residual by finance book.  
   - **Safer default when company FB is null:** do not silently collapse to empty-only; either  
     - require explicit Finance Book selection, or  
     - include all non-cancelled books with a clear “All finance books” mode, or  
     - treat null company default as “unrestricted named books + empty” (needs accounting sign-off).  
   - Ensure voucher search / Analyze messages explain FB exclusion (not “document missing”).

3. **Code touch points (when approved)**  
   - `gle_filters.py` → `_apply_finance_book_filters` (primary)  
   - API metadata / defaults (`api.py` status defaults)  
   - Frontend Filter Summary / finance book control  
   - Query fingerprint already includes FB flags — keep consistent  
   - Tests: default scope with null company FB + named-book GL; voucher visibility; account understatement; regression for companies with a real default FB

4. **Accounting risks**  
   - Blindly including all finance books can mix management / statutory books.  
   - Changing company default FB affects ERPNext core reports too — coordinate with finance.  
   - Do not rewrite historical GL finance_book values as a “fix”.

---

## 9. Relation to v5.7.43 and other AE features

| Feature | Related to this defect? |
| --- | --- |
| Global L3/L4/L5 terminal carry-forward | No |
| Analyze terminal carry-forward | No |
| NestedSet hierarchy | No |
| Classification residual | No (excluded before residual) |
| Pagination / zero-row | Amplifies only-مالی zeros; not root cause |
| Dimension isolation | No |
| Party / Identifier | No |
| 6000 ms column-filter debounce | No |

---

## 10. Code locations responsible

| Location | Role |
| --- | --- |
| `iran_accounting/account_explorer/gle_filters.py` → `_apply_finance_book_filters` | **Direct exclusion** |
| `gle_filters.py` → `apply_scoped_gle_filters` | Invokes FB filter on all scoped GL queries |
| `opening_balance.py` | Account measures use scoped filters |
| `voucher_summary.py` / `voucher_gl_lines.py` | Voucher axis / lines use same filters |
| `schemas.py` / `api.py` defaults | `include_default_finance_book_entries: 1` |
| Company master `default_finance_book` | **NULL** in restored data — triggers empty-only allow-list |

---

## 11. Required regression tests (for future implementation)

1. Company with `default_finance_book` null + GL on named book → document visibility contract (warn / include / exclude) as approved.  
2. Target JVs appear when FB = `مالی`.  
3. Default scope must not understate accounts that mix empty + named FB without user-visible indication.  
4. Companies with a non-null default FB keep current ERPNext-compatible behavior.  
5. Voucher axis + account L3/L4/L5 + GL lines share identical FB semantics.  
6. Fingerprints distinguish FB scope.  
7. No regression to v5.7.43 terminal carry-forward / debounce / dimension isolation suites.

---

## 12. Accounting and data-integrity risks

- Do not “fix” by cancelling/reposting depreciation or revaluation entries.  
- Do not bulk-null `finance_book` on GL.  
- Changing company default FB is a business decision.  
- Mixing finance books without labeling can misstate reports.

---

## 13. Explicit confirmation — no changes

| Action | Performed? |
| --- | --- |
| Application code changes | **No** |
| Version bump to 5.8.20 | **No** |
| Git commit / push | **No** |
| Deploy | **No** |
| JE / GL / Account / SLE modifications | **No** |
| Production site access | **No** |
| Destructive DB cleanup | **No** |

Only: verified backup → safety backup → restore to `development.localhost` → migrate → **read-only** SQL/API probes → this report.

Temporary probe module removed after investigation.

---

## 14. Stop point

**Investigation complete.**  
Await explicit approval before implementing v5.8.20 product/configuration changes.
