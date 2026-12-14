## Normal Align v2.0.73 — Pinned Modifier Compatibility

- Fix scaling with pinned final modifiers, including Smooth by Angle.
- Insert/reuse Normal Align Transform immediately before the pinned tail.
- Preserve existing modifiers, their order and pin states.
- Support Auto Apply, Safe Apply and Keep Modifier on pinned stacks.
- Preserve Always Add Modifier and cancellation.

Pinned modifiers evaluate after scaling; geometry-changing modifiers may reevaluate. Live Blender testing remains outstanding.
