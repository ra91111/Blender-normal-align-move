# Interactive regression checklist

Run in Blender 4.5 LTS and the installed 5.x version, on a fresh test file. Test regular and Fast Transform, Smart Element Grab and Selected Only. Repeat with Transform Only on/off.

- Vertex, edge and face selection: empty selection, drag unselected geometry with another selection present, drag a selected element in a multi-selection, click without dragging, miss, Esc/right-click cancel.
- Repeat with X-ray enabled and disabled; test two independent objects in Edit Mode and linked mesh data where supported. Verify active object, active face and selection history after cancellation.
- Confirm F9 changes affect the original moved element or selection only; undo/redo and verify geometry and selection. Repeat with soft selection in Fast Transform.
- Test all 26 cage grips with both engines: opposite face/edge/corner stays fixed, free/locked corners, Link XY, rotated orientation, precision, cancel, F9 and undo.
- Compare drag start and release on a small mesh and a dense mesh (10k, 100k, 500k vertices); use the add-on profiling options. Test sparse and Select All cases. Fast Transform preview eligibility limits still apply.
- Confirm the outer white ring is absent in both modes (including Fast Transform); verify colored rotation rings, center drag, uniform scale and cage picking.
- Check Object Mode Direct Grab, cage, Flip Pivot, normal alignment and native transforms for regressions.
- Validate the ZIP with `blender --command extension validate normal_align-2.0.64.zip`; enable, disable, re-enable.

No test above has been run in Blender in this environment.
