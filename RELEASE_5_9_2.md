# erpnext_extensions 5.9.2: component returns by row and batch, corrective overhead

## Create > Return Components

With **Component returns from Job Cards** on, ERPNext's button offers one row per Job Card row, item and
batch, with what is really left in WIP: submitted transfers less submitted returns and consumption. Drafts and
cancelled entries do not count.

* Batch and department come from the transfer. Warehouses stay ERPNext's choice.
* A substitute goes back to the Job Card row it was issued to, not to the row of the item it replaced. A return
  made any other way gets the same correction when it is saved.
* A return above the balance of its own row and batch is refused, on save and again on submit under a lock.
* Items with serial numbers keep ERPNext's own rows.

## Finishing a Job Card after a healthy return

* Move Materials is done once everything required was moved and what stayed covers the completed units. Before
  any work is reported, or when more went back, material is still asked for.
* A transfer saved without Finished Good Quantity gets it from its materials. Earlier ones are completed when
  their card is saved or submitted.

## Outputs in another unit

* An output that cannot be converted to the finished good's unit is refused when the Job Card is submitted,
  with what to enter, and no longer only at the Manufacture.
* An Output Equivalent Factor on such an output is now enough. The finished good counts as 1.

## Overhead of corrective and disassembly cards

* A card without an hour rate takes the workstation's.
* The Manufacture of a disassembly card books the card's overhead, as a corrective card's does. Before, the next
  finished good of the Work Order carried it.
* A corrective operation that is not in the Work Order's plan can no longer be made as a normal card, which got
  no overhead.

Submitted cards and entries are not changed.
