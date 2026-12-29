# erpnext_extensions 5.9.3: no factor to enter on normal Job Cards

On every Job Card except a disassembly card, the unit conversion of the Item sets the cost share of a co- or
by-product.

* Output Equivalent Factor is hidden on these cards, unless a row already has one.
* A factor entered beside a conversion is dropped when the card is saved or submitted. The factor multiplies the
  conversion, so the same number was counted twice. The Manufacture of a card already submitted with a factor
  uses the conversion alone. A factor set on the BOM row still counts.
* A missing conversion no longer stops the Job Card (5.9.2 did). A message names the items to complete. The
  Manufacture entry is still refused until the Item has the conversion: 1:1 is never assumed.

Disassembly cards calculate and use their factors as before. Submitted entries are not changed.
