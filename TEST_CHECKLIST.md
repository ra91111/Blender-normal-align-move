# Interactive regression checklist

Run in Blender 4.5 LTS and the installed 5.x version, on a fresh test file. Test regular and Fast Transform, Smart Element Grab and Selected Only. Repeat with Transform Only on/off.

- Vertex, edge and face selection: empty selection, drag unselected geometry with another selection present, drag a selected element in a multi-selection, click without dragging, miss, Esc/right-click cancel.
- Repeat with X-ray enabled and disabled; test two independent objects in Edit Mode and linked mesh data where supported. Verify active object, active face and selection history after cancellation.
- Confirm F9 changes affect the original moved element or selection only; undo/redo and verify geometry and selection. Repeat with soft selection in Fast Transform.
- Test all 26 cage grips with both engines: opposite face/edge/corner stays fixed, free/locked corners, Link XY, rotated orientation, precision, cancel, F9 and undo.
- Compare drag start and release on a small mesh and a dense mesh (10k, 100k, 500k vertices); measure elapsed time externally. Test sparse and Select All cases. Fast Transform preview eligibility limits still apply.
- Confirm the outer white ring is absent in both modes (including Fast Transform); verify colored rotation rings, center drag, uniform scale and cage picking.
- Check Object Mode Direct Grab, cage, Flip Pivot, normal alignment and native transforms for regressions.
- Test Object Mode Auto / Face oblique scaling with a live Subdivision Surface modifier (Catmull–Clark and Simple; levels 1–3, creases and custom normals where applicable). Compare evaluated positions against the original evaluated vertices transformed around the saved face/cage anchor. Check modifier order/settings, base topology, UVs, linked duplicates, Esc and undo/redo. Test a stack with Weighted Normal, and confirm a stack with an enabled Bevel or Boolean is rejected when a residual is necessary. Test drag responsiveness at high subdivision levels.
- Validate the ZIP with `blender --command extension validate normal_align-2.0.70.zip`; enable, disable, re-enable.

No test above has been run in Blender in this environment.

## 2.0.70 — Post-stack affine scale

- In Object Mode, grab an oblique face and use independent gizmo and cage scaling with Subdivision Surface, Bevel, Mirror, Array, Boolean, Solidify and Geometry Nodes active. Compare evaluated world vertex positions against the requested anchored matrix.
- Confirm base mesh datablock, shape keys, existing modifier parameters and order are unchanged. Test two objects sharing a mesh.
- Repeat the scale: an intact final generated modifier should be reused. Press Esc after a second scale and verify original modifier matrix and grabbed pivot. Test undo/redo and save/reload.
- Confirm ordinary axis-aligned and uniform scaling need no new modifier. Return to identity during a drag and release; no unwanted modifier should remain.
- Inspect custom normals and evaluated shading, instance outputs, render visibility and simulations. Test a pinned last modifier, child hierarchy, locked transforms and constrained objects.
- Test removal of the generated modifier and re-grabbing a face to refresh the stored contact.

Optional headless Geometry Nodes regression test (not a gizmo interaction test): run `blender --background --factory-startup --python-exit-code 1 --python TEST_AFFINE_RUNTIME.py` from the extracted source directory.
