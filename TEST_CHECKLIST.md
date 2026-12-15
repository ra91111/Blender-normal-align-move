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
- Validate the ZIP with `blender --command extension validate normal_align-2.0.85.zip`; enable, disable, re-enable.

No test above has been run in Blender in this environment.

## Post-stack affine scale

- In Object Mode, grab an oblique face and use independent gizmo and cage scaling with Subdivision Surface, Bevel, Mirror, Array, Boolean, Solidify and Geometry Nodes active. Compare evaluated world vertex positions against the requested anchored matrix.
- With Keep Modifier, confirm base mesh datablock, shape keys, existing modifier parameters and order are unchanged. With Auto Apply, check that only the generated affine stage is baked and upstream settings and order remain intact. Test two objects sharing a mesh.
- Repeat the scale: an intact final generated modifier should be reused. Press Esc after a second scale and verify original modifier matrix and grabbed pivot. Test undo/redo and save/reload.
- Confirm ordinary axis-aligned and uniform scaling need no new modifier. Return to identity during a drag and release; no unwanted modifier should remain.
- Inspect custom normals and evaluated shading, instance outputs, render visibility and simulations. Test a pinned last modifier, child hierarchy, locked transforms and constrained objects.
- Test removal of the generated modifier and re-grabbing a face to refresh the stored contact.

Optional headless Geometry Nodes regression test (not a gizmo interaction test): run `blender --background --factory-startup --python-exit-code 1 --python TEST_AFFINE_RUNTIME.py` from the extracted source directory.

## Registration and release checks (2.0.84)

- In a fresh Blender session, enable Normal Align, disable it, enable again, reinstall from disk and restart. Verify exactly one toolbar entry per mode and no stale keymaps or handlers. Test with any separately installed Fast Component Transform disabled first, then test conflict handling.
- With Auto Apply, compare preview and confirmed geometry for Bevel, Boolean, Array, Mirror, Solidify and Subdivision. Differences from reevaluation are expected for some stacks; choose Keep Modifier or Safe Apply when exact preview preservation is required.
- Test all three commit modes with shared mesh duplicates, custom normals, UVs and pinned Smooth by Angle. Test shape keys, child objects and Always Add Modifier (including expected blocking for child hierarchies).
- Verify undo/redo after an affine bake, and Direct Grab selection/redo across multiple edit objects.
- Run the source-only Python registration simulation: `python TEST_REGISTRATION_STATIC.py`. This does not substitute for Blender runtime testing.

- Create Alt+D duplicates; verify Auto Apply and Safe Apply retain the same mesh datablock when oblique scale or Always Add Modifier is used. Scale one duplicate independently, edit the shared base geometry, and verify all duplicates update. Repeat with undo/redo, a duplicate of an already modified object, and pinned modifiers.

## Position-only surface placement (2.0.84)

- In Object Mode and Edit Mode, select Position Only, then drag onto several differently oriented faces; verify rotation and dimensions stay unchanged.
- Repeat with Lock Rotation on and Surface + Face Edges selected, including nonzero remembered twist/flip settings. Unlock and verify normal alignment returns.
- Test origin, face and vertex grabs, nonzero Surface Offset, Esc, undo and F9. Repeat in regular and Fast Transform Edit Mode; verify manual rotation rings still rotate.
- Test linked duplicates and objects with existing modifiers; surface translation must not change mesh ownership or modifier state.

## Per-axis rotation locks

- In Object and Edit Mode (regular and Fast Transform), enable Lock Rotation and check each of the eight X/Y/Z combinations. Try Auto/Face or Selection Normal, Local and Global orientations on angled targets. Verify a single unlocked axis rotates only about that drag-start gizmo axis, all locked axes preserve complete orientation, and Z alone permits normal alignment without inheriting target heading.
- Verify target contact and Surface Offset, cancellation, F9 axis changes, and manual XYZ ring rotation. Position Only must preserve orientation regardless of mask. With Lock Rotation disabled, verify the original alignment behavior.

## Bounding Box and Z placement (2.0.84)

- Grab Bounding Box on each visible side of a rotated object with off-center origin and evaluated modifiers. Check support on horizontal, vertical and oblique planes, offsets, Flip Pivot, Direct Grab and Esc. Verify Position Only and all/partial rotation locks.
- While snapped, press Z four times and Shift+Z once; check contact and rotation about the target normal. Repeat with Lock Rotation, face and vertex grabs, then F9 and undo/redo. Test free drag and confirm that Z without a target has no effect.

## Compact Object Mode toolbar

- In Object Mode, toggle Combined and Cage, and test every Grab and Alignment mode. Verify Lock Corners and Pivot Up are absent from the tool header, accessible when relevant in Settings, and preserve their saved values. Confirm Link XY and rotation locks remain accessible. Edit Mode controls should remain unchanged.

## Bounding-box hover and heading lock (2.0.84)

- In Object Mode select Grab → Bounding Box; hover each visible side, including unselected objects with Direct Grab. Verify the blue face is the one used on drag. Switch tools, orbit, undo, redo and reload: previews must not remain stale.
- In Edit Mode select Grab Point → Bounding Box, test Smart/Selected scope and regular/Fast Transform, F9 and cancellation. Hover preview is restricted to Face Select, X-ray off, at most 20,000 edited vertices. Test a larger mesh to verify there is no hover processing beyond the cap.
- Enable Lock Rotation with only Z checked. Drag a rotated prop across coplanar faces with different edge headings and then onto tilted faces. Verify the normal aligns, original in-plane heading is retained, and the contact/offset is preserved. Repeat with opposite normals, signed source-axis presets, Edit Mode and Fast Transform. Check deliberate Z turns in Object Mode and manual rotation rings.

## Opposite Bounding Box Face (2.0.84)

- In Object Mode select Bounding Box, confirm Opposite defaults off, hover each side and enable Opposite. Blue marks the hovered face; orange marks the actual opposite contact. Check direct grab, center ring reuse and normal alignment on a rotated nonuniformly scaled box.
- Repeat in Edit Mode for regular and Fast Transform, Smart Element Grab and Selected Only. Check that the independent setting persists and the existing preview limits still apply.
- Check Surface Offset, Position Only, Z-only and full rotation locks, F9, cancel, undo/redo, and Object Mode X and Z shortcuts. Confirm the original object origin is unchanged.

## Reset Transforms (2.0.84)

- In Object Mode Settings and optional sidebar, exercise each button on one and multiple selected objects; check unselected objects and delta transforms remain unchanged. Test Euler, quaternion and axis-angle rotation, locked channels, parenting, linked meshes and modifiers. Compare with native Alt+G/R/S. Verify Reset All undoes in one step and the grabbed-face gizmo updates. Confirm no reset controls in Edit Mode and disabled controls with no editable selection.

## Stability & resource management (2.0.85)

- Run `blender -b --factory-startup --python-exit-code 1 --python TEST_STABILITY_RUNTIME.py` in 4.5 and 5.3. Run the existing affine runtime test separately.
- With Shaded + Hide Original, test regular and Fast Transform drags, Esc, Tab (cancel without switching mode), window deactivation, undo/redo, and extension disable/re-enable. Test original hidden elements and selection history, multi-object editing, soft radius changes, and forced mode switch in a disposable scene. Verify no unintended hidden elements.
- Test MatCap repeated drags and MatCap switching; check image datablock counts and cleanup on file changes/deactivation. Test studio light, wire and overlay modes.
- Test preflight with the standalone Fast Component Transform enabled, then disable it and enable Normal Align. Confirm the conflicting extension is not modified.
- Repeat Reset All with selected objects in Euler, quaternion and axis-angle modes, locks, delta transforms and undo.
- Repeat the prior Bounding Box, Opposite Face, Z quarter-turn and rotation lock checks. Record actual Blender version and outcome; do not mark simulated checks as runtime passes.


## 2.0.86 Opposite Contact

- In Object and Edit Mode, grab an asymmetric box on each side. Toggle Opposite Face before dragging, then toggle X during the drag and F9 afterward. Cycle all seven alignment presets.
- Verify exact target XYZ remains exact; explicit signed axis modes reverse the signed axis while preserving heading. Position Only and full lock preserve orientation.
- Check offset/contact, Z quarter-turn (Object Mode), partial locks, Fast Transform, repeated X, cancel and undo. Compare with non-box legacy flip.

## 2.0.87 Opposite Contact — all grab modes

- In Object Mode repeat the asymmetric prop placement with Surface Point, Vertex, Object Origin and Face; toggle X and cycle all seven presets in F9. Check each contact, heading, signed local axis, exact Match Target XYZ, Position Only and full locks.
- Check normal placement after toggling X off, manual pitch/yaw, Z quarter-turn and Surface Offset. Verify Bounding Box and its independent Opposite Face toggle still work.
- Repeat in Edit Mode and Fast Transform via Settings and F9. Check edge and vertex alignment, vertex translation-only behavior, and original Fast Transform axis constraints. The frozen selection bounds may leave a gap on irregular geometry; measure drag startup on dense selections.

## 2.0.88 Flip Pivot and persistent grab modes

- In Object Mode with Combined enabled, click a Surface Point, Vertex, Face and Bounding Box contact on an asymmetric mesh; toggle Flip Pivot on/off in each mode. Verify the object's transform and actual origin do not change on toggle. Switch modes and back; each pivot and flip state should be independent.
- In Object Origin mode, test each signed Pivot Up axis with an off-center object origin. Flip, then center-ring drag using Position Only; the displayed pivot should reach the target. Change Pivot Up and confirm the old flip is inactive.
- With a new object and no saved geometry pivot, drag the center ring in each geometry grab mode: expect a message, not an origin-placement override. Click the mesh and retry. With Combined disabled, choose Object Origin for center-ring placement or use direct mesh grab.
- Cycle all seven alignment presets, enable native vertex snapping and Ctrl, and check that the source grab mode remains selected. Toggle X and Bounding Box Opposite Face independently. Verify offsets, Z quarter-turn, rotation locks and F9.
- Test local/global/Auto Face orientation, multi-selection, mirrored and nonuniform scales, cages, affine modifier Keep/Auto Apply and linked duplicates. Confirm all remembered pivots follow scaling and Esc/Ctrl+Z restores them. Test existing scenes saved in each of the two prior settings banks and with legacy face/box pivot data.

## 2.0.89 registration and update release gate

- [ ] Run `TEST_ENABLE_RUNTIME.py` with Blender 4.5 and 5.3 in disposable factory-startup sessions.
- [ ] Validate the install ZIP using `blender --command extension validate`.
- [ ] Install the ZIP from Preferences on a clean profile; disable and re-enable.
- [ ] Reinstall over 2.0.87/2.0.88 in a test profile; restart Blender; verify no registration errors or duplicate toolbar entries.
- [ ] Open a copy of an older blend file with non-default Surface Point/Vertex alignment settings; verify migration, then change settings and reopen to confirm they are preserved.
- [ ] Test all five Object Mode grab types, Flip Pivot, X opposite contact, center-ring dragging, cage scaling and undo.
- [ ] Run the existing stability and affine runtime tests, then the interactive checklist.

Static tests are required but insufficient; do not mark a version release-ready until the relevant Blender runtime and interactive checks pass.
