# Normal Align v2.0.89 — Installation and Registration Fix

- Fixed `_RestrictData` missing `scenes` on install, reinstall and add-on enable.
- Deferred shared Object Mode settings migration until registration completes.
- Added one-shot callback cleanup on disable or rollback, without continuous polling.
- Preserved all five Flip Pivot modes and the existing alignment workflow.
- Added six restricted-registration and lifecycle regression tests (71 static tests total).
- Added a Blender enable/disable smoke test; full runtime verification is pending.

Minimum Blender version: 4.5.0. Target compatibility: 4.5–5.3. GPL-3.0-or-later.
