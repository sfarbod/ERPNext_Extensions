# erpnext_extensions 5.8.37 — Delivery cost uses only the stock posted before the delivery

## 1. Release overview

Version **5.8.37** fixes the Physical Two-Slice batch pool. The pool had no date limit, so a
later receipt or sales return changed the cost of deliveries that were posted before it.

There is no schema change and no patch.

## 2. Root cause

`read_batch_pool` summed every submitted Serial and Batch Entry of a batch in a warehouse.
On a live submit this is usually the balance at that moment. During a Repost Item Valuation
(RIV), or on a backdated submit, it also holds the movements posted after the delivery.

Example: 100 units come in at 1,000 and all are delivered. Later, 20 units are returned at
3,000. The next RIV valued the old delivery at 1,333 instead of 1,000. The result also
changed with the state left by the previous RIV.

## 3. Fix

- `read_batch_pool` accepts `before_sle`. The pool then holds only the entries posted before
  that ledger entry. On the same posting datetime, the ledger entry created first counts
  first. This is the rule ERPNext uses in `BatchNoValuation`.
- `rewrite_outgoing_bundle_after_core` always passes the ledger entry it is valuing.
- An entry without a posting datetime raises `AllocationError`; it never uses an undated pool.
- A live submit still also checks the current balance, so a backdated delivery cannot take
  stock that a later delivery already used.
- A backdated live submit now fails when the batch only came in after the delivery date.

## 4. Validation

- 7 new unit tests in `test_batch_pool_posting_date.py`. They run the real queries on an
  in-memory SQLite database.
- Unit suite without a site: 3,015 tests before and 3,022 after, with the same 890 failures
  (those tests need a site).
- In-memory replay of 11 real batches with sales returns: the old code gave the wrong rates
  that were stored. The new code gave every delivery the average of the stock posted before it.
  Batches whose returns came back at cost did not change.

## 5. Deployment

1. Deploy `erpnext_extensions` 5.8.37 and restart the web and background workers. No
   `bench migrate` step is needed for this release itself.
2. Deploy before running queued reposts.
3. Existing wrong rates are not corrected by the deployment. They need a RIV that starts
   before the first affected delivery. This changes cost of goods sold in past periods, so
   agree it with accounting first.

Rollback: deploy 5.8.36 and restart the workers.
