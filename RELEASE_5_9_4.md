# erpnext_extensions 5.9.4: healthy return and time log in any order

After the Material Transfer, a healthy return and the time logs can be entered in either order, or in parts.

* A return before the first time log no longer reopens Move Materials. The card can be started, completed and
  submitted.
* Start, Pause, Resume and Complete Job now follow the same check as Submit, so they also show on a card whose
  material was sent as a linked substitute.
* Material counts as moved when everything required was sent at some time, some of it is still there, and what is
  left covers the completed units.

As before, Submit stays hidden when more went back than the completed units allow (plan 10, 1 returned, 10 made).
Create > Material Transfer stays available on a card with a return.
