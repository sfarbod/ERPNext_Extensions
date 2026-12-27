# erpnext_extensions 5.9.0: Manufacturing Extension

Moves the site scripts for Stock Entry, Work Order, Job Card and Subcontracting into the app, in
`erpnext_extensions/manufacturing_extension/`, checked against ERPNext 16.64.1.

## Nothing changes until you switch it on

After `bench migrate` every feature is off and the site scripts keep running. Open **Manufacturing
Extension Settings** as System Manager and switch features on one at a time. Switching one on disables
exactly the site scripts it replaces, in the same transaction. Switching it off enables them again.

Never enable a replaced script by hand while its feature is on: the logic would run twice.

## Features

| Feature | What it does |
| --- | --- |
| Job Card material flow | Material balance on Job Card Items, Manufacture checks, cancel guard |
| Work Order batch size | Batch size and whole-number quantities |
| Item alternatives | Alternatives limited by finished product |
| Accounts and departments | Difference accounts, header department, subcontracting accounts |
| Component returns | Returns from submitted Job Cards |
| Corrective Job Cards | Full corrective flow for semi-finished goods |
| Disassembly | Disassembly Job Cards and their cost allocation |
| Job Card tools | Split, edit, quantity sync, diagnostics |
| Posting date change | Move a Stock Entry or Purchase Receipt to another date |
| Work Order tools | Batch change, route tracker, consolidated voucher |
| Stock Entry tools | Export, cancel dependencies, repack, item over, issue returns, batch numbers |

## Settings to fill in before switching on

* Accounts and departments: account per Stock Entry Type and company, clearing and service account per company.
* Work Order tools: account numbers for WIP, semi-finished, finished and scrap.
* Stock Entry tools: print format for the export.

## Behaviour that differs from the scripts

* Checks that ERPNext 16.64 makes itself are left to it: pending quantity, registered alternatives,
  returned quantity and excess transfer.
* The header department is set when a document is saved, not by a nightly job, so ledger entries carry it
  from the start. This covers Stock Entry, Subcontracting Receipt, Purchase Receipt and Delivery Note.
* Changing For Quantity on a corrective card keeps the card's own materials.
* The guard against old Manufacture drafts recognises every version of the Job Card edit marker. Drafts
  made before an edit by the newer edit script were not blocked before.
* Earlier disassembly transfers that were submitted with a finished quantity of zero get their quantity
  filled in when the card is submitted; the card gets a comment listing the entries.
* The consolidated voucher needs read access to GL Entry.

## Fixes outside the new module

* The accounting ledger preview is left to ERPNext when it has the 16.64 signature.
* Subcontracting Receipt balancing uses ERPNext's costing quantity (rejected and lost units included).
* The Pending Qty block on semi-finished Job Cards is off when ERPNext subtracts Pending Qty itself.
* The alternative-item shortage check follows ERPNext's shared rounding.
* Component returns from submitted cards work on 16.62 to 16.64, only while the feature is on.
* Job Card evidence no longer fails on sites without some custom fields.

## Rollback

Switch the feature off in the settings. If the app itself is downgraded, switch every feature off first.
