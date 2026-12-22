# erpnext_extensions 5.8.31 — Duplicate batch quantity aggregation for Delivery Note returns

## 1. Release overview

The only business objective of release **5.8.31** is to allow a Return Delivery
Note to be submitted when the original Delivery Note contains multiple Serial
and Batch Bundle entries for the same Batch.

Incident:

- Original Delivery Note: `MAT-DN-2026-00387`
- Return Delivery Note: `MAT-DN-2026-00454`
- Batch: `9258-20100043-SO262033T121`
- Original delivered quantity: **1,976**
- Bundle entries for the same Batch: **793 + 1,183**
- Correct return quantity: **1,976**

Application version: `erpnext_extensions.__version__ == "5.8.31"`.

This document records development/test validation only. It does not deploy, tag,
push, merge, or migrate production.

## 2. Root cause and correction

ERPNext Core is unchanged.

Core `get_batches_from_bundle()` builds the result with
`frappe._dict(entries)`. When the same Batch appears on more than one Serial
and Batch Entry row, the later quantity overwrites the earlier one:

```text
[("9258-20100043-SO262033T121", -793), ("9258-20100043-SO262033T121", -1183)]
Core last-wins result: {"9258-20100043-SO262033T121": -1183}
Required aggregated result: {"9258-20100043-SO262033T121": -1976}
```

Return validation uses that helper in
`SerialandBatchBundle.get_batch_qty_left_to_return()`. With the last-wins
dictionary, a 1,976 return against delivered 1,976 is rejected because only
1,183 appears available.

The fix replaces the shared helper through the existing monkey-patch
architecture:

- signed quantities are summed by Batch number
- first-seen Batch order is preserved
- function signature `(serial_and_batch_bundle, batches=None)` is unchanged
- empty bundle names still return `[]`
- empty entry sets still return `frappe._dict({})`
- already-imported Delivery Note, Pick List, Purchase Receipt, Serial and Batch
  Bundle, and sales/purchase-return consumers are rebound on every
  `apply_monkey_patches()`

Physical Two-Slice is the writer that stores two outward rows for one Batch.
The aggregation restores the delivered quantity those two rows represent.

## 3. Files included in this fix

| File | Role |
|---|---|
| `erpnext_extensions/iran_accounting/domain/batch_qty_aggregation.py` | Aggregating `get_batches_from_bundle` helper and consumer rebinding |
| `erpnext_extensions/iran_accounting/integration/monkey_patches.py` | Registers and reapplies the helper patch |
| `erpnext_extensions/iran_accounting/tests/test_batch_qty_aggregation_v5829.py` | Duplicate-batch Return Delivery Note regressions |
| `erpnext_extensions/__init__.py` | Version `5.8.31` |
| Current-version assertions in 5.8.25–5.8.27 tests | Expect `5.8.31` |
| `RELEASE_5_8_31.md` | These notes |

The committed `monkey_patches.py` change is limited to registering and
reapplying the aggregation helper. Unrelated working-tree edits in that file
remain uncommitted.

Other uncommitted working-tree files are outside this business objective and
were not modified for this scoped release.

## 4. Compatibility

| Bench | ERPNext | Frappe | Test site |
|---|---|---|---|
| Primary | **16.64.0** | **16.67.1** | `ee5829-1664.localhost` |
| Isolated | **16.60.0** | **16.60.2** | `ee5829-1660.localhost` |

Both installed Core versions still contain the last-wins
`return frappe._dict(entries)` implementation. The same aggregating helper is
installed on both runtimes.

## 5. Verified Return Delivery Note behaviour

Disposable sites recreated the incident quantities. The historical documents
were not copied onto those sites.

| Requirement | 16.64.0 | 16.60.0 |
|---|---|---|
| `get_batches_from_bundle()` aggregates duplicate Batch entries | passed | passed |
| 793 + 1,183 returns 1,976 | passed | passed |
| Return Delivery Note of 1,976 against delivered 1,976 is allowed | passed | passed |
| Return of 1,977 is rejected | passed | passed |
| Previous submitted return of 500 then remaining 1,476 is allowed | passed | passed |
| Previous submitted return of 500 then 1,477 is rejected | passed | passed |
| Cancelled return does not reduce remaining quantity | passed | passed |
| Multiple different Batches remain independent | passed | passed |
| Single-entry Batch return behaviour unchanged | passed | passed |
| Pick List absolute quantity uses the aggregated Batch qty | passed | passed |

Aggregation suite: **26 run, 25 passed, 1 skipped** on each disposable site.
The skipped test is the historical incident bundle, which is not present on the
disposable sites.

## 6. Actual incident verification

The historical documents and bundle are present on `development.localhost`.
They were inspected read-only. Nothing was submitted, cancelled, or saved.

Observed bundle rows:

```text
ced4d586fb6875f89f56 idx 1: 9258-20100043-SO262033T121  -793
ced4d586fb6875f89f56 idx 2: 9258-20100043-SO262033T121  -1183
```

Results:

- patched `get_batches_from_bundle()` returned `-1976`
- available return quantity was `1976`
- return of `1976` was accepted by `validate_returned_batch_qty()`
- return of `1977` was rejected: only `1976.0` was delivered and not returned yet
- `test_original_incident_bundle_aggregates_to_1976` passed
- `MAT-DN-2026-00387` remained submitted
- `MAT-DN-2026-00454` remained draft
- bundle slices remained `-793` and `-1183`

A disposable copy of those historical documents was not available.

## 7. Normal Delivery Note and Pick List behaviour

| Suite | 16.64.0 | 16.60.0 |
|---|---|---|
| Delivery Note | 195 run, 190 passed, 5 errors unrelated to this aggregation defect | 140 run, 139 passed, 1 error unrelated to this aggregation defect |
| Pick List | 157 / 157 | 134 / 134 |
| Physical Two-Slice | 7 / 7 | 7 / 7 |
| Physical Two-Slice Pick List pool | 5 / 5 | 5 / 5 |

The remaining Delivery Note errors raise `Missing Return Valuation Rate` on
linked billed-return fixtures. They do not report an under-counted Batch
quantity and are outside this release objective.

## 8. Out of scope

Existing accounting-policy differences around standalone credit-note valuation,
zero outgoing valuation, and related Core Sales Invoice tests are unrelated to
this Return Delivery Note aggregation fix. They were not investigated, changed,
or treated as blockers for 5.8.31.

## 9. Release status

The duplicate Batch aggregation defect is fixed and verified for the Return
Delivery Note use case on ERPNext 16.64.0 / Frappe 16.67.1 and ERPNext 16.60.0 /
Frappe 16.60.2. Full return of 1,976 is allowed, over-return of 1,977 is
rejected, previous and cancelled returns are handled correctly, and normal Pick
List behaviour is unchanged.

This scoped release is **READY FOR RELEASE**.

No production database, production deployment, historical incident document, or
ERPNext Core source was changed. Nothing was pushed, merged, tagged, or
committed.
