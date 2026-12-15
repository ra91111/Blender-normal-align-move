# Normal Align v2.0.87

## 2.0.87 — Opposite Contact for All Grab Modes

- Extend the 2.0.86 source-space alignment fix to Surface Point, Vertex, Object Origin and Face grabs, removing the remaining post-alignment X half-turn.
- Preserve the selected normal, heading and signed-axis alignment strategy, including exact Match Target XYZ and Position Only/full-lock behavior.
- Use Opposite Contact (X) consistently in Settings and F9. Retain the independent Bounding Box Opposite Face toggle and manual pitch/yaw and Z quarter-turn behavior.
- Preserve evaluated mesh support for Object Mode. Capture moved geometry bounds once at Edit Mode drag initialization for opposite-contact support, including Fast Transform and F9. Irregular geometry may have a gap relative to its bounds. Fast Transform axis-constraint shortcuts and explicit vertex translation-only snapping remain unchanged.
- Replace the legacy half-turn regression expectation and add 576 simulated non-box preset/lock scenarios, checking actual mesh support, Edit Mode bounds support and orientation. All 56 static tests passed; Blender runtime verification remains pending.
