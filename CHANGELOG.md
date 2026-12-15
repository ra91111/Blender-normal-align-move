# Changelog

## 2.0.90 — Oppose Normals Shortcut

- Added Alt+X to toggle Oppose Normals during Object Mode, regular Edit Mode and Fast Transform surface placement.
- Updated shared alignment settings and F9 labels to show Alt+X.
- Preserved plain X for Opposite Contact in regular placement and axis constraints in Fast Transform.
- Preserved Position Only and full rotation locks.
- Updated CI actions to Node.js 24 and added Blender download retries, archive integrity checks and version-specific caching.
- Previous feature build passed automated verification on Blender 4.5.0 and 5.3.0; this version requires its own release-gate run.


## 2.0.89 — Installation and Registration Fix

- Fix `_RestrictData` missing `scenes` on installation, reinstall and add-on enable: do not migrate scene settings inside registration.
- Defer shared Object Mode settings migration to a nonpersistent one-shot main-thread callback; retain the guarded file-load migration.
- Cancel pending migration on disable or registration rollback. Preserve all five Flip Pivot modes and existing alignment settings.
- Add six static registration lifecycle tests covering restricted data, re-enable, deferred migration, callback cleanup, partial registration failure and isolated scene errors. Add a real Blender enable/disable smoke test for local execution.
- All 71 static tests passed; Blender runtime verification remains pending.

## 2.0.88 — Flip Pivot for All Grab Modes

- Extend Flip Pivot to Surface Point, Vertex and Object Origin, retaining Face and Bounding Box support.
- Store independent per-object, per-grab local pivot and flip state. Click geometry to initialize the selected mode; Object Origin uses the configured signed Pivot Up axis.
- Remove silent Object Origin and native source-vertex overrides. Native vertex snapping still controls target snapping. Uninitialized geometry modes show an informational message on center-ring placement instead of changing the selected grab mode.
- Share Object Mode alignment, offset, twist and opposite-contact settings across all grab modes. Migrate the previously active settings bank in older scenes, leaving legacy Edit Mode properties intact.
- Keep Flip Pivot separate from Opposite Contact (X) and Bounding Box Opposite Face. A new direct grab resets only that mode's flip; cancel restores prior pivot metadata. Center-ring placement uses the displayed effective pivot, including flipped Object Origin.
- Update all remembered contacts and flipped points when exact affine scaling deforms evaluated geometry. Auto / Face uses the active grabbed object with a geometry pivot or flipped origin; explicit Local and Global keep their existing multi-selection behavior.
- Add 9 simulated regression tests for pivot storage, toggling all five modes, legacy data, rollback, affine transformations, origin center-ring placement and settings migration. All 65 static tests passed. Blender runtime and interactive testing remain pending.

## 2.0.87 — Opposite Contact for All Grab Modes

- Extend the 2.0.86 source-space alignment fix to Surface Point, Vertex, Object Origin and Face grabs, removing the remaining post-alignment X half-turn.
- Preserve the selected normal, heading and signed-axis alignment strategy, including exact Match Target XYZ and Position Only/full-lock behavior.
- Use Opposite Contact (X) consistently in Settings and F9. Retain the independent Bounding Box Opposite Face toggle and manual pitch/yaw and Z quarter-turn behavior.
- Preserve evaluated mesh support for Object Mode. Capture moved geometry bounds once at Edit Mode drag initialization for opposite-contact support, including Fast Transform and F9. Irregular geometry may have a gap relative to its bounds. Fast Transform axis-constraint shortcuts and explicit vertex translation-only snapping remain unchanged.
- Replace the legacy half-turn regression expectation and add 576 simulated non-box preset/lock scenarios, checking actual mesh support, Edit Mode bounds support and orientation. All 56 static tests passed; Blender runtime verification remains pending.

## 2.0.86 — Opposite Contact Alignment Fix

- Resolve X / Opposite Contact before calculating Bounding Box alignment rather than applying a target-space half turn afterward.
- Preserve the selected normal and heading strategy in Pivot + Grabbed Face, Surface + Face Edges and Auto Axis modes.
- Reverse the signed axis for explicit Local Axis, Local Up and World Axis modes while retaining their heading strategy. Preserve exact Match Target XYZ orientation and Position Only/full-lock behavior.
- Apply the same correction in Object Mode, Edit Mode, Fast Transform and F9 redo. Maintain the frozen source frame, bounds support, surface offsets, and separate manual rotation adjustments.
- Rename the Bounding Box alignment checkbox to Opposite Contact (X); retain legacy X flip for other grab modes.
- Add 3 regression tests, including 576 simulated preset/contact/lock scenarios with Object/Edit parity. All 55 static tests passed. Live Blender verification remains pending.

## 2.0.85 — Stability & Resource Management

- Share source visibility recovery between regular Edit Mode and Fast Transform previews. Preserve original hidden/selected state and selection history on the live BMesh; use guarded index-based recovery after a mode switch without rebuilding mesh geometry. Recovery refuses mismatched element identities or topology, reports failures, and does not continue a failed preview commit.
- Cancel Edit Mode drags on Tab and invalidate active previews before undo/redo, file loading and extension deactivation using existing lifecycle callbacks.
- Make Reset All transactional across selected editable objects: retain native clear operators, channel locks and delta transforms; restore original values after a failed clear. If RNA rollback itself fails, report the error and retain an undoable result.
- Detect known standalone Fast Component Transform registrations before registering Normal Align, without modifying or disabling the other add-on.
- Reuse MatCap images and GPU textures in a shared lease-counted cache; retain at most one idle image, evict on change, clear on file/history changes or deactivation, and do not remove user-adopted images.
- Add static tests for preview visibility recovery, MatCap ownership/lifecycle, conflict detection and reset rollback. All 52 static tests passed. Include a separate Blender runtime smoke test for actual BMesh recovery and native Reset All. Runtime and interactive testing on Blender 4.5 and 5.3 remain outstanding.

## 2.0.84 — Reset Transforms

- Add Reset Location, Reset Rotation, Reset Scale and Reset All to Object Mode Settings and the optional sidebar.
- Use Blender native Clear Transform operations on selected editable objects, respecting native channel locks and retaining delta transforms. Reset is not Apply Transform. Existing mesh-local grab anchors and modifiers are not explicitly changed.
- Group Reset All in one undoable operator. Leave the main toolbar and Edit Mode unchanged.
- Add simulated reset dispatch and UI wiring tests. Live Blender verification remains outstanding.

## 2.0.83 — Opposite Bounding Box Face

- Add an independent Opposite Face toggle for Object and Edit Mode, off by default. Available in Settings and as a compact Opposite toolbar button when Bounding Box grab is active.
- Hovered box side stays blue; the opposite contact face is highlighted orange with a line connecting the face centers. Use the same axis/sign inversion for source picking in regular and Fast Transform paths.
- Pick the opposite face center and outward normal before dragging. Preserve existing support-plane contact, Surface Offset, rotation locks, Z quarter-turns, Flip Pivot and X flip behavior. With rotation locked, placement still uses the supporting bounds to avoid penetrating the surface.
- Keep existing Edit Mode preview limitations (Face Select, X-ray off, at most 20,000 edited vertices). Actual bounding-box picking is not capped by this preview limit.
- Extend simulated face picking tests; live Blender verification remains outstanding.

## 2.0.82 — Bounding Box previews and heading-preserving alignment

- Highlight the hovered Bounding Box side in blue and show the box outline before dragging in Object Mode, including Direct Grab.
- Add Bounding Box to Edit Mode Grab Point, using the geometry affected by the current scope. Share box support placement between regular and Fast Transform alignment and F9 redo.
- Add a read-only Edit Mode face-select hover preview for meshes up to 20,000 total edited vertices, with X-ray off; the grab itself is not limited by this preview cap.
- Improve rotation locks: Z alone uses the shortest normal-alignment rotation instead of filtering Euler angles, preserving heading while conforming to the target normal. Full XYZ lock remains position-only. Other partial locks retain their previous behavior.
- Keep manual rotation controls, Object Mode Z quarter-turns, offsets, existing modifier handling and linked duplicates. Explicit pitch/yaw and flip adjustments remain available.
- Extend simulated regression coverage. Live Blender mouse, GPU and undo/redo testing remains outstanding.

## 2.0.81 — Compact Object Mode toolbar

- Move Lock Corners and Pivot Up out of the Object Mode tool header into Settings. Keep the existing values and behavior unchanged.
- Keep Lock Corners available when Combined and Cage are enabled, and Pivot Up (or Up Axis) available for non-face/non-box grab modes.
- Preserve Link XY, Bounding Box grab, Z/Shift+Z placement rotation and Edit Mode controls.
- Live Blender visual verification remains outstanding.

## 2.0.80 — Bounding-box snapping and quarter-turn placement

- Add Bounding Box to the Object Mode Grab menu. Drag the mesh to choose the evaluated local bounding-box face facing the mouse ray; its face center is the source anchor. Project all eight transformed corners onto the target normal so the box touches the target plane at the requested Surface Offset, including Position Only and rotation locks.
- Reuse the bounding-box frame for the combined gizmo, center-ring drag and Flip Pivot after a box has been grabbed. Preserve the actual origin and original mesh data.
- Press Z during snapped Object Mode placement to rotate 90 degrees about the current target normal; Shift+Z reverses the turn. Deliberate Z turns bypass automatic rotation locks and retain contact. R clears the manual turn; F9 exposes Snap Axis Rotation. The quarter-turn value resets for each new drag.
- Preserve the existing Face default and Edit Mode behavior. Add simulated bounding-box and quarter-turn regression tests; live Blender verification remains outstanding.

## 2.0.79 — Compact Object Mode toolbar

- Move the Native preset from the Object Mode tool header into Settings; keep its existing confirmation and sidebar access.
- Shorten the Object Mode header label Transform Only to Transform without changing its behavior.
- Keep Edit Mode and all transformation functionality unchanged.
- Live Blender visual verification remains outstanding.

## 2.0.78 — Per-axis rotation locks

- Add independent X, Y and Z rotation lock buttons in Object and Edit Mode, Settings and F9.
- Filter automatic surface alignment in the frozen drag-start gizmo frame, including Fast Transform.
- Keep all three axes locked by default when Lock Rotation is enabled. Position Only and manual XYZ rotation remain unchanged.
- Add static regression tests; interactive Blender testing remains outstanding.

## 2.0.77 — Position-only surface snapping

- Add Position Only to the alignment presets in Object and Edit Mode.
- Add independent Lock Rotation toggles to both tool headers, Settings and F9.
- Preserve the original orientation and scale during surface snapping, including Fast Transform. Surface Offset remains available.
- Leave deliberate gizmo rotation and the Surface + Face Edges default unchanged.
- Add standalone translation regression tests; interactive Blender testing remains outstanding.

## 2.0.76 — Preserve linked duplicates

- Retain the per-object affine modifier in Auto Apply and Safe Apply when mesh data has multiple real users (Alt+D duplicates).
- Keep shared mesh data intact, without affecting other objects or automatically making data single-user.
- Preserve single-user baking, ordinary object transforms and existing modifier order.
- Add shared-mesh runtime and static regression tests; live Blender verification remains outstanding.

## 2.0.75 — Toolbar registration rollback

- Accept copied toolbar definitions when the tool ID and exact draw callback establish ownership.
- Roll back partially inserted owned tools if registration fails before cleanup is registered.
- Preserve foreign-tool and replacement protection and public API fallback.
- Extend standalone regression simulations. Blender runtime verification remains outstanding.

## 2.0.74 — Registration compatibility and audit cleanup

- Guard private toolbar lookup against Blender API changes and fall back to public tool registration and cleanup.
- Preserve duplicate-install ownership checks when the private lookup is available.
- Update regression checklist and add standalone registration simulations.
- Extend runtime checks for transformed custom corner normals.
- Preserve Auto Apply as the default; modifier reevaluation on commit remains documented.
- Blender runtime verification remains outstanding.

## 2.0.73 — Pinned modifier compatibility

- Insert and reuse Normal Align Transform immediately before the Pin to Last modifier tail, including Smooth by Angle.
- Preserve user modifier order and pin states during scaling, cancellation and Auto Apply.
- Safe Apply and Keep Modifier retain their existing behavior.
- Pinned modifiers evaluate after the affine stage; geometry-changing pinned modifiers may change the result.
- Add pinned-stack regression tests; Blender runtime verification remains outstanding.

## 2.0.72 — Object scale commit controls

- Add Auto Apply (default), Safe Apply and Keep Modifier commit modes.
- Add Always Add Modifier for all Combined gizmo and cage scale operations, off by default.
- Auto Apply bakes only the generated affine into the base mesh even with upstream modifiers, which remain live and may reevaluate differently.
- Keep safeguards for shape keys, linked meshes, children, constraints and unsuccessful bakes.
- Preserve cancellation, shared mesh isolation and custom normals.
- Blender runtime verification remains outstanding.

## 2.0.71 — Seamless scale confirmation

- Automatically bake the generated affine stage on confirmation for editable plain meshes without shape keys or other modifiers.
- Remove the temporary Normal Align Transform modifier and unused generated node groups after successful baking.
- Preserve mesh topology, UVs and custom corner normals; isolate shared data through a private copy.
- Retain the live final modifier when baking would change modifier order, affect shape keys, or fails. Never apply user modifiers.
- Preserve existing cancellation and face/cage anchoring.
- Simulated transaction tests passed; Blender runtime and undo verification remain outstanding.

## 2.0.70 — Transform Geometry API compatibility

- Fix Object Mode oblique scaling on Blender builds that expose Transform Geometry mode as an input socket rather than an RNA property.
- Support legacy Matrix mode and newer Mode menu sockets when creating and reusing generated modifiers.
- Retain non-destructive post-stack scaling, existing modifiers, mesh data and cancellation behavior.
- Static and simulated API tests passed; Blender runtime verification remains outstanding.

## 2.0.69 — Non-destructive modifier-compatible scaling

- Replace the private-mesh shear fallback with an automatic final Normal Align Transform Geometry Nodes modifier in Object Mode Auto / Face scaling.
- Use a full anchored affine matrix on evaluated geometry; keep the original object transform and base mesh unchanged in the fallback.
- Remove the upstream modifier-type whitelist and shape-key restriction. Existing modifiers remain live and in order.
- Reuse an intact final generated modifier for subsequent oblique scaling; compose matrices from the drag-start state, not the previous mouse event.
- Restore the previous modifier state and remembered contact when cancelling; leave native representable scaling and Edit Mode unchanged.
- Retain safeguards for child hierarchies, locked transforms, constraints and stacks where a final modifier cannot be appended.
- Blender runtime, evaluated shading and complex modifier-stack testing remain outstanding.

## 2.0.68 — Live Subdivision Surface scaling

- Permit Subdivision Surface modifiers in the exact Auto / Face Object Mode scaling fallback, including Catmull–Clark and Simple.
- Apply the affine residual to the private base mesh; keep modifiers live and preserve their settings and order.
- Retain custom-normal handling, grabbed-face and cage anchors, and cancellation behavior.
- Keep restrictions on other active geometry modifiers, shape keys and child objects.
- Static syntax, modifier-policy and subdivision-stencil mathematical tests passed; Blender runtime testing outstanding.

## 2.0.67 — Custom normal scaling support

- Allow exact face-oriented Object Mode scaling on meshes with custom normals.
- Transform saved corner normals by the inverse transpose of the mesh residual, without accumulating normal drift during dragging.
- Permit Weighted Normal and Normal Edit modifiers; retain safeguards for other enabled modifiers, shape keys and children.
- Identify the specific blocker in scale warnings.
- Keep existing face orientation, cage anchors and cancellation behavior.
- Static syntax and mathematical checks only; live Blender testing outstanding.

## 2.0.66 — Toolbar registration recovery

- Recover stale Normal Align toolbar entries from the same module before registration in Object and Edit Mode.
- Capture actual registered tool classes and draw-handler tokens for cleanup.
- Reject conflicting toolbar registrations from other modules; disable duplicate installations and restart Blender.
- No transform or default setting changes. Static and simulated lifecycle tests only.

## 2.0.65 — Preferences cleanup

- Remove Profile Edit Mode Navigation from add-on preferences and disable its diagnostic output in public builds.
- Preserve cache invalidation, undo/redo handling and existing transform behavior.

## 2.0.64 — Simplified combined gizmo

- Remove the outer white view-axis rotation handle in Object and Edit Mode, including Fast Transform.
- Retain the small white center drag ring, colored XYZ rotation rings, uniform scale icon and all cage handles.
- Preserve existing alignment, transform behavior and appearance defaults.

Static syntax, gizmo setup and archive checks only. Live Blender testing remains outstanding.

## 2.0.63 — Consistent installation defaults

- Default to Surface + Face Edges alignment in Object and Edit Mode, including general Object Mode placement and Fast Transform.
- Enable Align Surface Heading and Oppose Normals by default in both modes.
- Set independent Object and Edit Mode gizmo size defaults to 100% and thickness to 1.0, including fallback values.
- Keep all other transformation behavior and explicitly saved settings unchanged.

Static default-value, syntax and archive checks only. Live Blender testing remains outstanding.

## 2.0.62 — Direct Grab cleanup

- Avoid an unnecessary initial selection scan on Fast Transform Direct Grab startup.
- Remove the obsolete Fast Component Direct Drag scene property; the shared Edit Mode Direct Grab setting remains authoritative.
- Add explicit build exclusions for development metadata, generated archives and Python caches.
- Omit the unverified optional website URL until a confirmed project link is available.
- Preserve native selection picking, restoration, F9 redo, cage scaling and Object Mode behavior.

Static checks only. Interactive Blender testing and official extension validation remain outstanding.


## 2.0.61 — Edit Mode Direct Grab

- Pick a vertex, edge or face at the original drag press, even if other geometry is selected.
- Share Direct Grab across regular and Fast Transform paths, including Smart Element Grab and Selected Only.
- Preserve multi-selection when dragging an already-selected element; select a new source when dragging unselected geometry.
- Restore selection and selection history on cancellation or a missed pick; reconstruct the correct direct source for F9 redo.
- Keep normal selection clicks, gizmo controls, cage scaling and Object Mode unchanged. Fast Component preview restrictions remain.

## 2.0.60 — Unified Edit Mode Cage Scaling

- Match Object Mode cage behavior in Edit Mode: face grips scale one axis, edge grips two axes, and corners free-scale by default.
- Anchor the opposite cage plane, edge or corner throughout each drag. Link XY now anchors the opposite edge and keeps Z unchanged.
- Add independent Edit Mode Lock Corners (off by default) to restore proportional XYZ scaling.
- Use the existing Object Mode 3D ray constraint math, including a projected fallback, in both regular and Fast Component cage transforms.
- Carry the third scale factor through preview, commit, cancellation checks, and F9 redo. Regular gizmo scaling retains the selection pivot.
- Unsupported Fast Cage operations report a warning instead of silently resizing around the native pivot; switch off Fast Transform for the regular cage where appropriate.

## 2.0.59 — Object Mode Direct Grab

- Add Direct Grab in Object Mode Settings, enabled by default.
- Pick unselected visible meshes from the original mouse press, using native selection rules and the existing face/vertex picker.
- Restore prior selection on cancellation or failed source picking; retain the picked source for F9 redo.
- Preserve ordinary clicks, gizmo behavior, compact toolbar and Edit Mode.

## 2.0.58 — Compact Native button

- Rename the Object Mode toolbar button to Native.
- Retain the compact Grab and Target fields introduced in 2.0.57. No transform changes.

## 2.0.57 — Compact Object Mode toolbar

- Narrow the Grab and Target dropdowns in the tool header to 3.5 UI units each.
- Keep full-size Settings controls and all enum choices; no transformation behavior changes.

## 2.0.56 — Free Object Mode cage corners

- Corner grips default to independent XYZ scaling with a view-plane drag, anchored at the opposite corner.
- Add Lock Corners to the toolbar and Settings to restore uniform XYZ corner scaling.
- Keep face, edge, Link XY, normal gizmo and Edit Mode behavior unchanged.

## 2.0.55 — One-sided scaling for all Object Mode cage grips

- Anchor the 12 edge grips to their opposite edges for two-axis scaling, including Link XY.
- Anchor the eight corner grips to their opposite corners for uniform scaling.
- Retain the six one-sided face-center grips and use the same anchor for visibility, drag, snapping and transformation.
- Leave the regular gizmo scale handles, remembered contact, Flip Pivot and Edit Mode behavior unchanged.

## 2.0.54 — One-sided Object Mode cage scaling

- Anchor each face-center cage grip to the opposite bounding plane, preserving the displayed orientation.
- Use the same anchor for handle visibility, drag constraints, geometry snapping and the scale transform.
- Preserve the remembered face/vertex and Flip Pivot anchors; leave edge, corner, normal gizmo scales and Edit Mode unchanged.

## 2.0.53 — Exact flipped surface contact

- Calculate opposite-side X flip contact from evaluated mesh vertices rather than conservative local bounding-box corners.
- Preserve the requested Surface Offset and original grab point; apply the correction during drag and F9 redo.
- Cache support projections within the placement; retain conservative bounds fallback for invalid geometry.
- Leave scale operators and Edit Mode unchanged.

## 2.0.52 — Stabilize Object Mode scale after Flip Pivot

- Store the opposite pivot as a mesh-local point instead of recalculating it on every redraw; migrate legacy boolean states on scale.
- Use one coherent frame for scale and display, preserve the flipped contact during exact mesh residual scaling and restore it on cancellation.
- Improve scale picking, depth-aligned single-axis grip fallback and small-object transform validation.
- Report unsupported exact oblique scales instead of silently cancelling. Edit Mode unchanged.

## 2.0.51 — Opposite bounding-face gizmo pivot

- Add reversible per-object Flip Pivot in the Combined Object Mode toolbar and Settings.
- Move the virtual pivot to the opposite evaluated bounding-box face; Auto / Face reverses the normal.
- Use the effective frame for display, center-ring placement, translation, rotation and scaling. Restore the original grab on toggle; a new grab resets the flip.
- No object transform or mesh change on toggle; Edit Mode unchanged.

## 2.0.50 — Combined Object Mode Move repair

- Replace unsupported Translate center override with explicit world-space axis and plane movement in Combined mode.
- Freeze the displayed face frame at drag start; preserve object rotation, scale and mesh geometry.
- Support precision, constrained contact snapping, cancellation and undo; leave native Move-only mode and Edit Mode intact.

## 2.0.49 — Opposite-side Object Mode flip

- X / Flip Axis 180° now aligns the flipped source bounding-box support side to the target plane instead of embedding the object.
- Keep tangential grab position, surface offset, original mesh and origin; use captured bounds for F9 and reversible flip.
- Edit Mode unchanged.

## 2.0.48 — Automatic Object Mode vertex grabbing

- Auto Vertex Grab enabled by default in Face mode.
- Nearby source vertices take priority over face centers using a bounded screen-space search at the original press.
- Preserve the supporting face normal and heading; use the vertex as the origin-independent contact pivot.
- Independent of target snapping; disable in Object Mode Settings for face-center-only grabbing. Edit Mode unchanged.

## 2.0.47 — Object Mode rotation axis correction

- Bind the X, Y, Z and view rings directly to a dedicated modal rotation operator.
- Freeze the displayed face-frame axis and pivot at drag start; use rigid world rotation rather than native Local orientation overrides.
- Preserve the face center and mesh data, support precision, angular snapping, cancellation and undo.
- Reject locked or constrained objects and rotations that require parent-space shear. Edit Mode and scaling unchanged.

## 2.0.46 — Exact grabbed-face cage scaling

- Auto / Face axis and cage scaling now retain the requested face-frame affine transform even when it requires shear.
- Use ordinary object TRS for representable transforms; use a private mesh copy with a mesh-local residual for genuinely oblique transforms, preserving the world-space face center.
- Update the stored face normal, heading and anchor together with mesh deformation; restore the original mesh and anchor on cancellation.
- Oblique mesh fallback is limited to meshes without active modifiers, shape keys, custom normals or children. Local/Global and Edit Mode behavior is unchanged.

## 2.0.45 — Object Mode cage midpoint scaling

- Restore cage face-center and axis scale handles in Auto / Face mode when a requested nonuniform transform would require shear.
- Keep exact scaling on compatible axes; stabilize nearly axial face directions and preserve existing local rotation for collinear scales.
- For genuinely oblique axes, use an explicitly indicated shear-free scale approximation instead of refusing the drag. The grabbed-face center stays fixed; mesh data is not changed.
- Retain Link XY, uniform scaling, snap controls, undo and Edit Mode behavior. Exact arbitrary-axis deformation still requires Edit Mode.

## 2.0.44 — Adjustable gizmo thickness

- Add independent Object and Edit Mode Gizmo Thickness preferences (1–6, default 2), next to Gizmo Size in both Settings menus.
- Use screen-space polyline rendering for custom rings and cage outlines; adjust solid move shafts when thickness changes.
- Preserve handle positions, transforms, native Object Mode center ring, and existing size settings. No alignment or scaling logic changes.

## 2.0.43 — Face-oriented Object Mode cage

- Fit the cage to actual evaluated mesh extents in the grabbed-face frame; cache oblique projection intervals and retain the fast bounding-box path for aligned axes.
- In Auto / Face, cage and scale handles act on the active grabbed object only. Local and Global keep selection-wide scaling.
- Solve cage drag constraints in 3D, with a continuous screen-space fallback near parallel rays.
- Refuse face-frame transforms requiring unsupported shear rather than silently distorting the requested scale; retain mesh data and origin.
- Edit Mode unchanged. Live Blender testing remains required.

## 2.0.42 — Object Mode anchored scaling

- Route axis scale, uniform scale and cage grips through one grabbed-face-anchored scale operator.
- Calculate scale in parent space and compensate translation so the grabbed face center remains fixed, independent of Blender’s native pivot mode.
- Avoid introducing unsupported shear: use exact scale when representable and a shear-free local-scale approximation otherwise.
- Preserve mesh data, origins relative to the mesh, precision movement, incremental snapping and cage snapping. Reject active constraints, locked location/scale and singular transforms.
- Edit Mode unchanged; live interactive validation still required.

## 2.0.41 — Object Mode defaults

- Default to Combined gizmo and Face grab, with Auto / Face orientation and face-to-face alignment.
- Default Object Mode gizmo size to 65%, independently of the existing Edit Mode size preference.
- Hide Pivot Up from the Object Mode toolbar in Face grab mode; retain axis options for relevant presets.
- Preserve saved scene settings and Blender’s native snap settings. No alignment math or Edit Mode behavior changes.

## 2.0.40 — Object Mode grabbed-face gizmo fix

- Decouple gizmo drawing from native transform operator properties; resolve face pivot and orientation when a handle is invoked.
- Set the face anchor on source pickup, including a face click without moving the active object. Restore the previous anchor on cancellation.
- Derive the gizmo position and orientation from the same world-space face frame; hide uninitialized handles until positioned.
- Reject source face-center picks without a valid polygon. Preserve actual object origins and Edit Mode behavior.

## 2.0.39 — Grabbed-face Object Mode pivot

- Combined gizmo follows the last successfully grabbed face center and normal in Face grab mode.
- Store the anchor and frame in object-local coordinates; reuse for subsequent transforms and redo without changing the object origin.
- Native move, rotation, scaling and cage grips use the face pivot; center-ring dragging reuses the face anchor.
- Auto / Face orientation follows the face; explicit Local and Global axes remain available.
- Synchronize component version metadata.

## 2.0.38 — Consistent alignment menus

- Share alignment control order and labels across Object and Edit Mode settings and custom alignment redo panels.
- Add Object Mode Settings popover and expose Alignment in the Edit Mode header.
- Add independent persistent face-grab alignment and adjustment settings; keep face-center contact independent of object origin.
- Add editable alignment options to Fast Component Transform F9 redo after successful surface alignment, using stored source and target frames.
- Retain free-move and vertex-only redo controls, native transforms, and existing gizmo settings.

## 2.0.37 — Combined Object Mode gizmo

- Add optional Edit Mode-style combined Move, Rotate, Scale, view rotation and uniform scale handles in Object Mode.
- Add independent Local/Global orientation, Transform Only, Cage and Link XY settings.
- Scale selected mesh objects from the active origin using face, edge and corner cage grips; support precision, incremental and single-object geometry snapping.
- Retain the original Move layout, gizmo visibility, face-grab alignment and Edit Mode functionality.
- Native object handles do not need Edit Mode GPU mesh deformation. Live Blender testing remains pending.

## 2.0.36 — Origin-independent face placement

- Add Object Mode Grab → Face: direct face-center contact with opposing normals by default, independent of the origin and axis presets.
- Preserve the existing origin-grab and center-ring behavior; start face drags with zero offset and rotation adjustments without overwriting origin-mode settings.
- Support surface heading, drag adjustments, F9 redo and the existing gizmo visibility option.

## 2.0.35 — Object Mode gizmo visibility

- Add an independent, scene-saved Gizmo toggle in the Object Mode tool header and optional sidebar. Hide arrows, planes and center ring without disabling direct mesh alignment or changing global gizmo settings.
- Correct the Fast Transform linked XY face-pivot helper import and synchronize displayed version labels.
- Exclude compiled Python caches from distribution archives.

## 2.0.34 — Selected face pivot

- Use the active selected face center for proportional XY cage scaling when available, retaining the previous pivot as a fallback.

## 2.0.33 — Proportional XY cage and surface contact

- Add optional Link XY cage scaling to regular and Fast Component Transform paths: one scale factor for X and Y, Z unchanged.
- Prefer supporting face normals over averaged vertex/edge normals when Target is Face; retain explicit smooth and vertex normal modes.
- Retry evaluated Object Mode targets after a scene-ray miss and handle short drags ending on release.
- Fall back to surface alignment when discrete edit-mode snapping misses, and preserve the last valid contact on small release-only misses in regular and Fast Transform modes.
- Preserve independent cage scaling, origins, undo and slide modes. Runtime Blender testing is still required.

## 2.0.32 — Persistent GPU slide modes

- Vertex Slide and Edge Slide are mutually exclusive persistent toolbar modes; drag the Move gizmo to slide and click the active button to exit.
- Add local topology rail construction and a GPU deformation preview with one slide factor, selected-only commits, clamp, step, precision and cancel. No snapping BVH.
- Use native slide for unsupported topology/settings or native UV correction; temporarily hide rotate/scale/cage handles without changing saved settings.
- Retain native undo; live Blender GPU and modal testing is required.

## 2.0.31 — Topology slide tools

- Add full-text Vertex Slide and Edge Slide buttons to the Edit Mode tool header, Settings and optional sidebar. Use native modal operators with the viewport invocation context; preserve topology-aware sliding, native UV correction and undo without changing existing keymaps.
- Slides act on the native selection regardless of connected-island scope or Fast Transform. Native slide performance is unchanged.

## 2.0.30 — Preview preparation and latency diagnostics

- Reuse transformed corner normals within a preview and avoid repeated flat-face corner normalization.
- Skip irrelevant dependency-graph update types.
- Report BVH cache misses and separate preview preparation from first-draw latency.
- Confirm the persistent Native Move preset when invoked from the UI and guard optional snapping API properties.
- Preserve source hiding by default, opt-in repeat caching, tool-exclusive gizmos and native undo.

## 2.0.29 — Tool-exclusive gizmos

- Require the matching active Normal Align workspace tool in gizmo group polling, redraw and custom picking.
- Remove the separate Object Mode drag gizmo overlay outside the tool; search-invoked alignment still works. Leave native Move and global gizmo settings unchanged.

## 2.0.28 — Experimental repeat snapping

- Add an opt-in, single-entry stationary target BVH cache for repeated linked GPU surface drags. Require matching live BMesh, topology and moving vertices, observed commit update and a subsequent draw. Invalidate on unexpected edits, history, file load and disable. Rebuild if a ray hits a stale source face.
- Preserve source hiding, native undo and default per-operation BVH construction. Experimental cache requires live testing; Blender cannot identify external edits coalesced with the preview update.

## 2.0.27 — Transform boundary and history profiling

- Avoid the redundant full-face indexing pass before native BVH construction and defer face lookup-table initialization until the first hit.
- Avoid redundant live translation mesh updates on confirmation; retessellate live shape transforms only when the last drag update has not already done the necessary work.
- Reuse expanded geometry for cage bounds and affected-region data for component commits.
- Profile source hiding, first preview draw, undo/redo callback intervals and the first subsequent gizmo draw. Preserve native undo and redo.
- Same-mesh BVH rebuild and native mesh synchronization remain potential bottlenecks.

## 2.0.26 — Dense-selection display cache and audit cleanup

- Cache calculated gizmo pivot, orientation and scale-cage bounds for large selections (4,096 vertices and above) or when the cage is enabled. Keep fresh geometry collection for real transforms.
- Invalidate display values on edit-mesh depsgraph updates, undo/redo, object/settings/selection changes and confirmed add-on transforms. Use a bounded probe rather than an exhaustive selection walk on a cache hit.
- Reject external rays that miss evaluated object bounds. Share candidate transforms and bounds across the probes of a single cursor query; do not cache across events.
- Batch the Object Mode overlay's pivot ring into two GPU batches rather than one pair per segment.
- Remove an unreachable overlay branch, unused face-heading variable and empty keymap cleanup list.
- Move reusable performance helpers into `performance.py`; update the website, Mesh/Object tags, version and documentation.

## 2.0.25 — Transform latency audit

- Lazy per-object native BVH construction, shared within each operation.
- Skip redundant source queries for supported multi-element free/step grabs.
- Reduce repeated geometry, material and corner-normal calculations.
- Skip unnecessary normal/tessellation updates when the transform preserves them.
- Release transient resources and add confirmation-to-next-gizmo-draw profiling.

## 2.0.24 — Consecutive transforms

Reuse selection snapshots within constrained transforms; defer snapping BVH until queried and preserve valid tessellation for appropriate complete-face transforms. Add startup and redo-signature profiling.

## 2.0.23 — Quick Move scope

Extended Move handles; expose Smart Element Grab / Selected Only in the header for both engines.

## 2.0.22 — Uniform scale icon

Larger scale symbol outside rotation rings with a matching pick area.

## 2.0.20–2.0.21 — Header and snapping

Compact header with readable Fast Transform and Transform Only labels. Edge midpoint and face center targets. Initial preview and commit timings.

## 2.0.17–2.0.19 — Edit mesh access and loop orientation

Retain current Blender-owned edit-mesh wrappers during redraw. Align selection orientation to closed-loop planes. Extend Move arrows.

## 2.0.12–2.0.16 — Navigation and registration

Optimize gizmo redraw and handle picking, add optional timing diagnostics and transactional registration cleanup. Improve selection caching.

## 2.0.8–2.0.11 — Preview policy

Separate Fast Transform and Normal mode preview settings. Add shaded overlay and adaptive preview, preserve explicit source hiding, support approximate Material Preview/Rendered shading.

## 2.0.0–2.0.7 — Unified extension

Integrate Fast Component Transform into Normal Align, including combined gizmo, cage, selected component and connected-island scopes, soft selection, step increments and snapping. Preserve original Object Mode alignment behavior and saved enum identifiers.
