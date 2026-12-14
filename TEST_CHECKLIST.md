# Interactive regression checklist

Run in Blender 4.5 LTS and the installed 5.x version, on a fresh test file. Test regular and Fast Transform, Smart Element Grab and Selected Only. Repeat with Transform Only on/off.

- Vertex, edge and face selection: empty selection, drag unselected geometry with another selection present, drag a selected element in a multi-selection, click without dragging, miss, Esc/right-click cancel.
- Repeat with X-ray enabled and disabled; test two independent objects in Edit Mode and linked mesh data where supported. Verify active object, active face and selection history after cancellation.
- Confirm F9 changes affect the original moved element or selection only; undo/redo and verify geometry and selection. Repeat with soft selection in Fast Transform.
- Test all 26 cage grips with both engines: opposite face/edge/corner stays fixed, free/locked corners, Link XY, rotated orientation, precision, cancel, F9 and undo.
- Compare drag start and release on a small mesh and a dense mesh (10k, 100k, 500k vertices); measure elapsed time externally. Test sparse and Select All cases. Fast Transform preview eligibility limits still apply.
- Confirm the outer white ring is absent in both modes (including Fast Transform); verify colored rotation rings, center drag, uniform scale and cage picking.
- Check Object Mode Direct Grab, cage, Flip Pivot, normal alignment and native transforms for regressions.
- Test Object Mode Auto / Face oblique scaling with a live Subdivision Surface modifier (Catmull–Clark and Simple; levels 1–3, creases and custom normals where applicable). Compare evaluated positions against the original evaluated vertices transformed around the saved face/cage anchor. Check modifier order/settings, base topology, UVs, linked duplicates, Esc and undo/redo. Test Weighted Normal, Bevel and Boolean with Keep Modifier; compare the exact evaluated preview. Repeat with Auto Apply and record any reevaluation changes on release. Test drag responsiveness at high subdivision levels.
- Validate the ZIP with `blender --command extension validate normal_align-2.0.79.zip`; enable, disable, re-enable.

No test above has been run in Blender in this environment.

## Post-stack affine scale

- In Object Mode, grab an oblique face and use independent gizmo and cage scaling with Subdivision Surface, Bevel, Mirror, Array, Boolean, Solidify and Geometry Nodes active. Compare evaluated world vertex positions against the requested anchored matrix.
- With Keep Modifier, confirm base mesh datablock, shape keys, existing modifier parameters and order are unchanged. With Auto Apply, check that only the generated affine stage is baked and upstream settings and order remain intact. Test two objects sharing a mesh.
- Repeat the scale: an intact final generated modifier should be reused. Press Esc after a second scale and verify original modifier matrix and grabbed pivot. Test undo/redo and save/reload.
- Confirm ordinary axis-aligned and uniform scaling need no new modifier. Return to identity during a drag and release; no unwanted modifier should remain.
- Inspect custom normals and evaluated shading, instance outputs, render visibility and simulations. Test a pinned last modifier, child hierarchy, locked transforms and constrained objects.
- Test removal of the generated modifier and re-grabbing a face to refresh the stored contact.

Optional headless Geometry Nodes regression test (not a gizmo interaction test): run `blender --background --factory-startup --python-exit-code 1 --python TEST_AFFINE_RUNTIME.py` from the extracted source directory.

## Registration and release checks (2.0.79)

- In a fresh Blender session, enable Normal Align, disable it, enable again, reinstall from disk and restart. Verify exactly one toolbar entry per mode and no stale keymaps or handlers. Test with any separately installed Fast Component Transform disabled first, then test conflict handling.
- With Auto Apply, compare preview and confirmed geometry for Bevel, Boolean, Array, Mirror, Solidify and Subdivision. Differences from reevaluation are expected for some stacks; choose Keep Modifier or Safe Apply when exact preview preservation is required.
- Test all three commit modes with shared mesh duplicates, custom normals, UVs and pinned Smooth by Angle. Test shape keys, child objects and Always Add Modifier (including expected blocking for child hierarchies).
- Verify undo/redo after an affine bake, and Direct Grab selection/redo across multiple edit objects.
- Run the source-only Python registration simulation: `python TEST_REGISTRATION_STATIC.py`. This does not substitute for Blender runtime testing.

- Create Alt+D duplicates; verify Auto Apply and Safe Apply retain the same mesh datablock when oblique scale or Always Add Modifier is used. Scale one duplicate independently, edit the shared base geometry, and verify all duplicates update. Repeat with undo/redo, a duplicate of an already modified object, and pinned modifiers.

## Position-only surface placement (2.0.79)

- In Object Mode and Edit Mode, select Position Only, then drag onto several differently oriented faces; verify rotation and dimensions stay unchanged.
- Repeat with Lock Rotation on and Surface + Face Edges selected, including nonzero remembered twist/flip settings. Unlock and verify normal alignment returns.
- Test origin, face and vertex grabs, nonzero Surface Offset, Esc, undo and F9. Repeat in regular and Fast Transform Edit Mode; verify manual rotation rings still rotate.
- Test linked duplicates and objects with existing modifiers; surface translation must not change mesh ownership or modifier state.

## Per-axis rotation locks

- In Object and Edit Mode (regular and Fast Transform), enable Lock Rotation and check each of the eight X/Y/Z combinations. Try Auto/Face or Selection Normal, Local and Global orientations on angled targets. Verify a single unlocked axis rotates only about that drag-start gizmo axis, and all locked axes preserve complete orientation.
- Verify target contact and Surface Offset, cancellation, F9 axis changes, and manual XYZ ring rotation. Position Only must preserve orientation regardless of mask. With Lock Rotation disabled, verify the original alignment behavior.
