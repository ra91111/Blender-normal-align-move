# Normal Align v2.0.32 — Persistent GPU Slide Modes

## What's new

- Vertex Slide and Edge Slide are now persistent, mutually exclusive Edit Mode toolbar modes. Click a mode to activate it, then drag the Move gizmo; click the active mode again to return to regular Move.
- Added Fast Transform GPU previews for supported vertex slides and regular quad edge strips, using local topology rails and a single mesh commit on release.
- Slide selected components along existing topology without constructing a surface-snapping BVH.
- Added clamping, Shift precision, Ctrl step increments (0.1; Shift+Ctrl: 0.01), and Esc cancellation.
- Temporarily hide rotation, scale and cage handles during slides while preserving saved gizmo and Move scope settings.
- Use Blender's native slide for unsupported topology or settings, and when Native Slide UV Correction is requested. Native undo is retained.

## Notes

The fast GPU slide preserves existing UV coordinates; use Native Slide UV Correction for attribute interpolation. Large-mesh synchronization and native undo can still introduce delays. GPU preview and interactive slide behavior require live Blender testing.

Minimum Blender version: 4.5.0. Intended compatibility: Blender 4.5–5.3 (not runtime-verified for this release).

## Installation

Download `normal_align-2.0.32.zip` and install it using Blender's Preferences > Get Extensions > Install from Disk. If you have the separate Fast Component Transform add-on, disable it because its functionality is integrated into Normal Align.
