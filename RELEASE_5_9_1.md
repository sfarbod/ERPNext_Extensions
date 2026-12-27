# erpnext_extensions 5.9.1: component returns with ERPNext's own method

## Component returns

Returns are made with ERPNext's **Create > Return Components**, before the Job Card is submitted (or once
the Work Order is Completed or Closed). The separate return for submitted cards of 5.9.0 is removed, with
its button and the bypass of ERPNext's check on 16.62 and later.

With **Component returns from Job Cards** switched on:

* Finished Good Quantity of a return is worked out when it is saved. ERPNext offers the card's full
  quantity, and refuses it when only surplus goes back; the right value is then 0.
* The report action that returns ticked rows builds its entries with ERPNext's return function, and
  refuses cards ERPNext would refuse.
* The three site scripts for the old return stay switched off.

## Batch numbers

The running batch number continues from the number of batches, as the site script did. 5.9.0 continued from
the highest number in use, so one import with high numbers made it jump. `bench migrate` restarts the
counter. Batches already created keep their names.
