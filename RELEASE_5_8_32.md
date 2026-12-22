# erpnext_extensions 5.8.32 — Increase transactional Title character limit

## 1. Release overview

Version **5.8.32** raises the Title field limit on ERPNext transactional
documents from **140** to **300** characters.

The Desk error (`Value too big` / Persian equivalent) is Frappe's
`CharacterLengthExceededError`. The message states that the value will be
truncated because the maximum allowed characters is 140. Frappe does **not**
silently truncate: save is rejected.

This document records development/test validation only. It does not deploy,
tag, push, merge, or migrate production.

## 2. Existing 140-character restriction

| Layer | Location | Limit |
|---|---|---|
| Core constant | `frappe.database.database.Database.VARCHAR_LEN` | **140** |
| DocType field | ERPNext `title` is `Data` with no explicit `length` | inherits 140 |
| Database | `tabJournal Entry.title`, `tabPayment Entry.title`, … | `varchar(140)` |
| Backend | `Document._validate_length` → `throw_length_exceeded_error` | 140 |
| Frontend | `ControlData` sets `maxlength` to `df.length \|\| 140` | 140 |

`erpnext_extensions` did not previously redefine this limit. The only custom
Title field in this app is `Account Explorer Level.title`, which is unrelated.

Journal Entry and Payment Entry use `title` as `title_field`. This site already
shows Title in list view for Journal Entry, Payment Entry, and Purchase Invoice.
Payment Entry Internal Transfer builds `title = paid_from + " - " + paid_to`.
Live titles already reach **136** characters.

## 3. New maximum length

**300 characters.**

- Covers worst-case Payment Entry Internal Transfer (`140 + 3 + 140 = 283`)
- Matches existing ERPNext `Common Code.title` length 300
- Remains inside Frappe's Data varchar ceiling of 1000
- Existing shorter titles are unchanged and are not truncated

Documents updated:

Journal Entry, Payment Entry, Sales Invoice, Purchase Invoice, POS Invoice,
Delivery Note, Purchase Receipt, Purchase Order, Sales Order, Quotation,
Supplier Quotation, Request for Quotation, Material Request, Subcontracting
Order, Subcontracting Receipt, Subcontracting Inward Order, Asset
Capitalization, Timesheet.

Unrelated titles (Workspace, LMS, Insights, Wiki, Account Explorer Level)
keep the core 140-character default.

## 4. Migration

| Patch | Purpose |
|---|---|
| `set_title_field_length_metadata_v5832` | Property Setter `length=300` |
| `expand_title_field_length_v5832` | `ALTER ... VARCHAR(300)` + schema assert |

`after_migrate` re-applies the same ensure helper. Both patches are idempotent.

Naming series, autoname, and GL posting are unchanged.

`__global_search.title` remains `varchar(140)`. Global search still stores a
truncated copy of titles longer than 140. That is existing Frappe behaviour
and is independent of the document Title column.

## 5. Tests

`erpnext_extensions/tests/test_title_field_length_v5832.py` now contains 13
automated tests:

- Schema / metadata 300 on all present target DocTypes
- Idempotent patch execution
- JE title at 140
- JE title at 141
- JE title at 300 with submit, reload, and GL
- JE title at 301 rejected (`CharacterLengthExceededError`)
- Existing JE titles preserved
- Payment Entry Internal Transfer title equals `paid_from + " - " + paid_to`
- Payment Entry Internal Transfer with two 140-character Bank accounts:
  generated title length **283**, save, submit, reload, list query, and GL
- Sales Invoice title save of 200 characters, reload, and list query
- Purchase Invoice title save of 200 characters, reload, and list query
- Workspace title remains 140
- Account Explorer Level title remains 140

The Internal Transfer 283-character test uses the real Payment Entry lifecycle.
It creates two Bank accounts whose `Account.name` values are 140 characters,
inserts and submits the Payment Entry, reloads from the database, and checks
the list query and GL entries. It does not write the title with `db.set_value`.

Command used on both runtimes:

```
bench --site <site> run-tests --app erpnext_extensions \
  --module erpnext_extensions.tests.test_title_field_length_v5832 \
  --skip-before-tests
```

## 6. Compatibility

Installed versions verified before testing:

| Bench | ERPNext | Frappe | Site |
|---|---|---|---|
| `/workspace/development/frappe-bench` | 16.64.0 | 16.67.1 | `development.localhost` |
| `/workspace/development/frappe-bench-1660` | 16.60.0 | 16.60.2 | `ee1660.localhost` |

No ERPNext or Frappe core files were modified.

## 7. Verification results

### ERPNext 16.64.0 / Frappe 16.67.1

Site `development.localhost` after `bench migrate`:

- All 18 intended transactional Title columns are `varchar(300)`.
- All 18 corresponding Property Setters have `length=300`.
- `tabWorkspace.title`, `tabAccount Explorer Level.title`, and
  `__global_search.title` remain `varchar(140)`.
- Existing Payment Entry titles remain intact (current maximum stored length 136).
- `test_title_field_length_v5832.py`: **13/13 OK**, including the Internal
  Transfer 283-character lifecycle test.
- Re-running `bench migrate` left the same schema, Property Setters, and
  patch log. Re-running the 13 tests after that migrate: **13/13 OK**.
- Functional Journal Entry regression: submit posted 2 GL rows, debit = credit.
- Functional Payment Entry Internal Transfer regression: generated title
  matched `paid_from + " - " + paid_to`, submit posted 2 GL rows, naming
  series unchanged.

### ERPNext 16.60.0 / Frappe 16.60.2

Site `ee1660.localhost` was still on `varchar(140)` before this verification.
A Journal Entry titled `pre-migrate title v5832` was stored before migrate.

After overlay of the v5.8.32 files and `bench migrate`:

- Both title patches executed successfully.
- All 18 intended transactional Title columns became `varchar(300)`.
- All 18 Property Setters have `length=300`.
- `tabWorkspace.title` and `__global_search.title` remain `varchar(140)`.
- The pre-migrate Journal Entry title was preserved.
- `test_title_field_length_v5832.py`: **13/13 OK**, including the Internal
  Transfer 283-character lifecycle test.
- A second `bench migrate` remained idempotent. Re-running the 13 tests after
  that migrate: **13/13 OK**.
- Functional Journal Entry regression: submit posted 2 balanced GL rows.
- Functional Payment Entry Internal Transfer regression: generated title
  matched the account names and submit posted 2 GL rows.
- A 301-character Journal Entry title was rejected with
  `CharacterLengthExceededError`.

## 8. Rollback limitation

Rollback to `varchar(140)` is safe only if every stored transactional title is
at most 140 characters. After any title longer than 140 has been saved,
shrinking the column would truncate or reject those values. MariaDB `ALTER`
also issues an implicit commit, so the column change is not rolled back with
the surrounding transaction.

## 9. Release status

The Title length increase is implemented and verified on ERPNext 16.64.0 /
Frappe 16.67.1 and ERPNext 16.60.0 / Frappe 16.60.2.

Production migrate, push, tag, and deploy are out of scope for this change set.
This release is committed locally only. Nothing was pushed, tagged, merged,
or deployed.
