# Normal Align v2.0.86

## 2.0.86 — Opposite Contact Alignment Fix

- Resolve X / Opposite Contact before calculating Bounding Box alignment rather than applying a target-space half turn afterward.
- Preserve the selected normal and heading strategy in Pivot + Grabbed Face, Surface + Face Edges and Auto Axis modes.
- Reverse the signed axis for explicit Local Axis, Local Up and World Axis modes while retaining their heading strategy. Preserve exact Match Target XYZ orientation and Position Only/full-lock behavior.
- Apply the same correction in Object Mode, Edit Mode, Fast Transform and F9 redo. Maintain the frozen source frame, bounds support, surface offsets, and separate manual rotation adjustments.
- Rename the Bounding Box alignment checkbox to Opposite Contact (X); retain legacy X flip for other grab modes.
- Add 3 regression tests, including 576 simulated preset/contact/lock scenarios with Object/Edit parity. All 55 static tests passed. Live Blender verification remains pending.
