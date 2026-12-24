# erpnext_extensions 5.8.35 — Thread-safe worker bootstrap and fewer queries during repost

## 1. Release overview

Version **5.8.35** fixes one reliability defect and one performance problem:

1. HTTP 500 on the first parallel requests to a cold gunicorn `gthread` worker.
2. Repeated lookups of constant values while a Repost Item Valuation (RIV) runs.

There is no schema change, no patch and no change to accounting rules.

## 2. Worker bootstrap

### Root cause

- `worker/guard.py` read modules from `sys.modules`, which also returns a module
  that another thread is still executing. Its functions looked missing and the
  request failed with `ImportError: canonical module ... incomplete after reload`.
- `apply_monkey_patches()` set `_PATCHED = True` before the patches ran. A second
  thread skipped them and could handle its request on partly patched ERPNext,
  without any error.

### Fix

- Modules are loaded with `importlib.import_module`, which waits for a running
  import.
- `ensure_runtime_ready()`, `bootstrap.apply()` and `apply_monkey_patches()` share
  one re-entrant lock (`RUNTIME_LOCK`).

## 3. Repost lookups

`Stock Entry.purpose` and `Item.custom_main_item_code` are read with `cache=True`
while `frappe.flags.through_repost_item_valuation` is set
(`domain/riv_lookup_cache.py`). This uses Frappe's own `db.value_cache`, which is
cleared on commit, rollback and document save. Outside a repost nothing changes.
Rates, amounts and SLE/SABE values are not cached.

## 4. Validation

Measured on 5.8.17 with the same patch, ERPNext 16.63 / Frappe 16.65, on a copy
of real data. On the 5.8.34 code base only the unit tests were run.

| | Before | After |
|---|---|---|
| Failed requests on cold workers (4 starts x 48 parallel) | 60 of 192 | 0 of 192 |
| Queries in heavy reposts | 160k - 1.59M | about 25% fewer |
| Time of heavy reposts | 106 s - 1068 s | about 11-14% shorter |

- New tests: `test_runtime_bootstrap_threads.py` (2) and
  `test_riv_lookup_cache.py` (3).
- The heavy reposts were run and rolled back. One small repost was also run and
  committed through a background worker (5.8.17 with this patch): it completed and
  the voucher's GL entries balance. A
  heavy repost was committed by a background worker on two identical database
  copies: 118 s without the patch, 97 s with it, and the same SLE, GL, SABE, SABB,
  Bin and Stock Entry values.
- Known and unchanged: a repost is not fully deterministic. Two runs of the
  unpatched code differed by 1 IRR in the unit rate of one standalone sales return.

## 5. Deployment

1. Deploy `erpnext_extensions` 5.8.35.
2. Restart the web and background workers. No `bench migrate` step is needed for
   this release itself.
3. Confirm the installed app version is `5.8.35`.

Rollback: deploy 5.8.34 and restart the workers.
