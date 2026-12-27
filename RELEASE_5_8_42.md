# erpnext_extensions 5.8.42 — IRR whole-rial rounding for Exchange Rate Revaluation and Journal Entry

## 1. Release overview

Version **5.8.42** adds unified Iranian Rial rounding for
**Exchange Rate Revaluation** and **Journal Entry**. The hooks run only for
IRR companies and only after the standard ERPNext controller calculations.

Company-currency amounts are stored as whole rials. Foreign-currency amounts
such as EUR `811.15` and USD `10.50` keep their Currency-master precision.

There is no schema change. ERPNext and Frappe core files are not patched.
Company, Currency, and System Settings are unchanged.

Application version: `erpnext_extensions.__version__ == "5.8.42"`.

## 2. Release metadata

| Item | Value |
|---|---|
| Version | `5.8.42` |
| Branch | `develop` |
| Commit | `fa01f80948609b0d0671677e9dca367261fc9c09` |
| Commit message | `fix(iran-accounting): enforce IRR rounding for ERR and Journal Entry` |
| Push status | Not pushed |
| Deployment status | Not deployed |

Production was not migrated, deployed, tagged, or pushed.

## 3. Root cause

ERPNext child DocTypes for Exchange Rate Revaluation Account and Journal Entry
Account have no `company` field, so the server stores those currency amounts
at precision 2. Desk displays the same fields at the parent company IRR
precision of 0.

For EUR `811.15` × rate `1,930,915`, the product is `1,566,261,702.25`.
`Journal Entry.set_amounts_in_company_currency()` writes that two-decimal
value. Desk then rewrites Debit to `1,566,261,702`, marks the form dirty, and
keeps Submit unavailable.

Existing Iran Accounting rounding already covered GL Entry and invoices.
Exchange Rate Revaluation and Journal Entry had no save-path hook.

## 4. Fix

Frappe runs the standard controller first, then `doc_events`. The new hooks
therefore round after ERPNext has already calculated balances, converted
foreign-currency amounts, and totalled the parent document.

### Exchange Rate Revaluation

Hooks: `validate` and `before_submit`.

For IRR companies only:

- Round `balance_in_base_currency`, `new_balance_in_base_currency`, and
  `gain_loss` with `round_currency()` (`ROUND_HALF_UP`).
- Recompute gain/loss from the rounded balances on non-zero-balance rows.
- Round the already-calculated gain/loss on zero-balance rows.
- Recalculate `gain_loss_booked`, `gain_loss_unbooked`, and
  `total_gain_loss` from the rounded child rows.
- Leave foreign-currency balances and exchange rates unchanged.

Positive gain, negative gain, and zero-balance revaluation are all covered.

### Journal Entry

Hooks: `validate` and `before_submit`.

For IRR companies only:

- Round company-currency `debit` and `credit`.
- Round account-currency debit/credit only when the account currency is IRR.
- Preserve foreign-currency amounts, including EUR `811.15`.
- Recalculate parent totals after rounding.
- Require `total_debit == total_credit` and `difference == 0`.

The same hook covers:

- manually created FX Journal Entries
- ERR-generated Journal Entries
- Exchange Gain Or Loss Journal Entries
- reversal Journal Entries

### Balancing safety

Independent row rounding can leave a one-rial difference. In that case the
hook adjusts only an existing company exchange-gain/loss or unrealized
gain/loss row, then recalculates totals. If the document still cannot be
balanced, validation fails with a clear error. No artificial accounting rows
are created.

Non-IRR companies keep standard ERPNext behaviour.

## 5. Validation

Development site `development.localhost`: ERPNext **16.64.1** / Frappe
**16.68.0**.

Isolated 16.60 restore `hotfix1660.localhost`: ERPNext **16.60.0** / Frappe
**16.60.2**. `bench run-tests` on that restore cannot import
`persian_calendar`. The same module was run with a direct unittest loader
after a temporary overlay of the v5.8.42 files. The 16.60 app checkout was
restored afterwards.

| Check | Result |
|---|---|
| `test_irr_err_je_rounding_v5842` on 16.64.1 | 19 passed |
| Same module on 16.60.0 hotfix restore | 19 passed |
| Same module on 16.60.0 `ee1660.localhost` | 10 passed, 1 skipped (no IRR company) |
| Desk open of a newly created draft JE after async refresh | form clean, Submit available, Debit `1,566,261,702`, EUR `811.15` |
| Desk open of a newly created draft ERR after async refresh | form clean, Submit available, New Balance `1,566,261,702` |

Verified regression coverage includes:

- EUR and USD Exchange Rate Revaluation
- products ending in `.25`, `.50`, and `.75`
- positive and negative gain/loss
- zero-balance revaluation and the generated zero-balance Journal Entry
- normal revaluation Journal Entry, Exchange Gain Or Loss Journal Entry,
  manual FX Journal Entry, and reversal Journal Entry
- save/reload consistency for ERR and JE
- foreign-currency precision preservation
- parent totals matching rounded child rows
- GL values matching whole-rial JE amounts
- non-IRR company behaviour unchanged in unit tests
- Desk asynchronous refresh not dirtying the form
- Submit remaining available after a successful save

On the generated EUR revaluation Journal Entry the verified amounts were:

| Field | Value |
|---|---|
| EUR balance | `811.15` |
| IRR New Balance / JE Debit | `1,566,261,702` |
| JE Credit row 2 | `1,284,057,750` |
| JE Credit row 3 | `282,203,952` |
| Difference | `0` |
| GL debit total / credit total | `1,566,261,702` |

Non-IRR live documents were not created on the development site, which has
only an IRR company. Non-IRR behaviour was verified by unit tests that leave
fractional amounts unchanged.

The Desk checks used newly created drafts only. Those drafts were deleted
after verification.

## 6. Historical document protection

These documents were not saved, submitted, cancelled, or amended:

- `ACC-ERR-2026-00011` remains submitted, modified `2026-12-26 13:38:02`
- `ACC-JV-1405-185652` remains draft, modified `2026-12-27 13:06:42`,
  row 1 debit still `1566261702.25`

No bulk repair or migration rewrote historical ERR or Journal Entry
vouchers. The existing draft Journal Entry is corrected only by a later
explicitly authorized save.

## 7. Deployment

1. Deploy `erpnext_extensions` **5.8.42**.
2. Restart web and background workers so the new `doc_events` load. This
   release itself needs no `bench migrate`.
3. Confirm `erpnext_extensions.__version__ == "5.8.42"`.
4. Open a newly saved IRR FX Journal Entry and confirm Debit is a whole rial
   and Submit is available.

Rollback: deploy 5.8.41 and restart workers.

## 8. Out of scope

Unrelated working-tree files were not included. Production was not accessed.
No existing vouchers were automatically repaired.
