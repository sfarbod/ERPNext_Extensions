# erpnext_extensions 5.8.36 — Leftover draft bundles no longer zero a transfer's batch rate

## 1. Release overview

Version **5.8.36** works around an ERPNext defect (upstream issue #72799) that can set
the rate and amount of a submitted inward Serial and Batch Bundle to 0 during a
Repost Item Valuation (RIV). The Stock Ledger Entry of the same row stays correct.

There is no schema change, no patch and no change to accounting rules.

## 2. Root cause

`SerialandBatchBundle.get_transfer_rates` takes the inward rate of a transfer from the
outward bundles of the same row. It skips cancelled bundles but not drafts. A draft left
over from an earlier save usually has rate 0 and can replace the submitted rate.

## 3. Fix

`stock_extensions/transfer_bundle_draft_rate.py` wraps that method. When a row has both
submitted and draft outward bundles, the rates come from the submitted ones only. In every
other case the ERPNext result is returned unchanged.

The wrapper is temporary. It is not installed when ERPNext already checks `docstatus` in
that method, or does not have the method.

## 4. Validation

Tested on 5.8.17 with this patch, ERPNext 16.63 / Frappe 16.65, on a copy of real data.
On the 5.8.35 code base only the unit tests were run.

| | Before | After |
|---|---|---|
| 575 inward bundles with a leftover draft: rate would become 0 | 402 | 0 |
| Same 575: another wrong rate | 55 | 0 |
| Bundles set to 0 by one heavy repost | 9 | 0 |

- 3,000 random inward bundles without a leftover draft: identical rates before and after.
- The heavy repost was run through the RIV code and rolled back.
- 5 new unit tests in `test_transfer_bundle_draft_rate.py`.
- Bundles that an earlier repost already set to 0 are not repaired by this release.

## 5. Deployment

1. Deploy `erpnext_extensions` 5.8.36.
2. Restart the web and background workers. No `bench migrate` step is needed for this
   release itself.
3. Confirm the installed app version is `5.8.36` before running queued reposts.

Rollback: deploy 5.8.35 and restart the workers.
