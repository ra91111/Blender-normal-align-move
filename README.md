# Normal Align 2.0.90

![Normal Align — Move, Snap, Align to Surface](docs/assets/featured-image.png)

**Move, snap and align geometry with a combined transform gizmo.**

Normal Align combines surface placement in Object Mode with connected-island and component editing in Mesh Edit Mode. The Fast Transform engine provides a deferred GPU preview for supported operations on dense meshes.

- Minimum Blender version: 4.5.0. Intended for Blender 4.5–5.3.
- License: GPL-3.0-or-later; bundled toolbar icon and generator: CC0-1.0.

## Oppose Normals shortcut

Press **Alt+X** during surface placement to toggle Oppose Normals in Object Mode, Edit Mode and Fast Transform. Plain X retains its existing behavior. Position Only and full rotation locks preserve orientation.

## Position-only surface snapping

Choose **Alignment → Position Only** or enable **Lock Rotation** with all three axes selected next to Alignment to move the grabbed point along the target surface without rotating the object or selected geometry. Surface Offset is still applied along the target normal. The lock only affects surface alignment, not manual rotation rings. Object and Edit Mode have independent lock settings, off by default. Unlock to resume the chosen alignment preset. Fast Transform uses the same translation path.

## Installation

Version 2.0.89 fixes the `_RestrictData` installation error introduced in 2.0.88. Saved Object Mode settings are migrated only after Blender enables the add-on; all five Flip Pivot modes and the shared settings remain available. The migration runs once and does not leave a polling timer behind.

In Blender, open **Edit → Preferences → Get Extensions**, choose **Install from Disk** in the top-right menu, and select `normal_align-2.0.90.zip`. Enable the extension if necessary. Disable the separate Fast Component Transform add-on if installed, since its functionality is integrated here. Normal Align now checks for known conflicting registrations before enabling. Restart Blender if an earlier installation failed partway through registration.

Open the 3D Viewport toolbar (`T`) and activate **Normal Align**, located near the Transform tool.

## Gizmo appearance

Object Mode and Edit Mode have independent **Gizmo Size** and **Gizmo Thickness** sliders in the Normal Align Settings popover and add-on preferences. Thickness ranges from 1 to 6 (default 1.0 in both modes); it adjusts the rotation rings, center ring, cage outline and move arrow shafts without changing the gizmo size, handle positions or transform pivot. Filled scale and plane handles retain their existing sizes. Preferences are saved independently of the scene.

The large white view-axis rotation ring is omitted in both modes. The three colored axis rings, small white center drag ring and uniform scale icon remain available.

## Shared alignment settings

Both Object and Edit Mode expose **Alignment** and **Settings** in the Normal Align tool header. Settings and F9 after a successful custom surface alignment use the same order: alignment preset, relevant axes, Align Surface Heading, Oppose Normals, Twist, Surface Offset, Up / Down, Left / Right, and Opposite Contact (X) for every grab mode. Fast Component Transform also supports these F9 controls. Free movement and vertex-only snapping retain their own relevant controls. Native Move remains Blender’s own operator.

## Object Mode

**Reset Transforms:** open Settings (or the optional Normal Align sidebar) and choose Reset Location, Reset Rotation, Reset Scale or Reset All. These clear the primary transform channels of selected editable objects using Blender’s native clear operations, respecting channel locks and preserving delta transforms. This changes placement/orientation/size rather than baking transforms into the mesh. Parent transforms, constraints and existing modifiers can still affect the evaluated result.

**Grab → Bounding Box:** drag on the object mesh to select the evaluated bounding-box face facing the mouse ray. The box touches the target surface at its supporting side, respecting Surface Offset, Position Only and Lock Rotation. Irregular objects may have a gap between the actual geometry and the bounding envelope. The combined gizmo uses the remembered box face; Flip Pivot selects the opposite side. Grab a box face before using the center ring. Face remains the default grab mode. Hover the object mesh before dragging to see the box outline and blue source face.

**Opposite Face:** with Bounding Box grab active, enable **Opposite** in the toolbar or **Opposite Face** in Settings. Hover the visible side (blue) to grab its opposite side (orange). The new contact uses the opposite face center and outward normal; a connecting line shows the relationship. Object and Edit Mode save independent toggles, both off by default. This is separate from Flip Pivot and the X placement shortcut. With Position Only or rotation locked, the box still snaps at its supporting side along the target normal.

**Edit Mode → Settings → Grab Point → Bounding Box:** use the box of the selected components or touched connected islands, according to the active grab scope. Regular and Fast Transform share the support-plane calculation. Face-select hover preview is available with X-ray off and up to 20,000 edited vertices; the actual grab is available without this preview limit.

**Z — quarter-turn:** while snapped to a surface, press Z to rotate 90° around the target normal, or Shift+Z for the reverse direction. Repeat for 180° and 270°. This is a deliberate rotation and works even with Lock Rotation; automatic alignment remains locked. R resets the turn. F9 offers Snap Axis Rotation. Each new drag starts with zero additional rotation.

The Grab and Target tool-header dropdowns use compact widths; the Settings popover retains the full-width controls and all choices. The Object Mode header uses the short label **Transform** for Transform Only. The separate Native preset is available in Settings and the Normal Align sidebar, not in the tool header.

**X — Opposite Contact (Bounding Box):** while placing a bounding box, X (or the F9 Opposite Contact checkbox) switches the frozen source face before solving alignment. Face-based and Auto Axis modes align the opposite outward normal, preserving the selected heading strategy. Explicit Local Axis, Local Up and World Axis modes reverse the selected signed axis while retaining their heading strategy. Match Target XYZ retains its exact target orientation; it cannot simultaneously perform an additional 180° rotation. Position Only and full rotation locks retain orientation. The support plane and Surface Offset remain valid, and manual pitch/yaw and Z rotation are separate adjustments. The initial Opposite Face grab toggle remains independent; X switches from whichever face was grabbed.

**X — Opposite Contact (other grabs):** Surface Point, Vertex, Object Origin and Face now reverse the source normal or signed alignment axis before solving, just like Bounding Box. No extra target-space half turn is applied. Match Target XYZ retains its exact target orientation; Position Only and full rotation locks retain the original grab and rotation. For an active opposite contact, Object Mode uses evaluated mesh support along the target normal, with bounds as a fallback; Edit Mode uses frozen bounds of the moved geometry and may leave a gap on irregular shapes. The original tangential anchor and Surface Offset are retained. The initial Bounding Box Opposite Face toggle is unchanged. F9 and Fast Transform share the same alignment calculation; Fast Transform keeps its existing X/Y/Z axis-constraint shortcuts. Explicit vertex-translation-only snapping remains unchanged.

New scenes default to Gizmo and Combined enabled, Grab: Face, Target: Face, Auto / Face orientation, Surface + Face Edges alignment, Align Surface Heading and Oppose Normals enabled, zero offsets and rotations, and Cage and Transform Only disabled. Gizmo size defaults to 100% and thickness to 1.0 in both modes, with independent preferences. Surface + Face Edges, Align Surface Heading and Oppose Normals are also the defaults for Edit Mode and general Object Mode alignment. Existing explicitly saved preferences remain unchanged. Pivot Up and Lock Corners are available in Object Mode Settings rather than the tool header. Pivot Up is relevant to Object Origin flipping and axis-based alignment; Lock Corners is shown when Combined and Cage are enabled. The Snap button reflects Blender’s own scene magnet setting, which is not overwritten. Existing saved scene settings are preserved.

Drag the white center ring to place the active object using the remembered pivot for the selected Grab mode, or drag the mesh using that mode. With no remembered geometry pivot, first click or drag the mesh in Combined mode; center-ring placement will report a message instead of switching to Object Origin. With Combined disabled, choose Object Origin for center-ring placement; direct mesh dragging still supports all modes. Hover over the target surface, release to confirm, or press Esc to cancel. The colored arrows and plane squares use constrained movement along the displayed axes in Combined mode; the Move-only layout uses Blender’s native Move. The tool does not rewrite the object's origin or mesh geometry. The separate Native Move preset sets Blender's snapping and orientation options; requires confirmation when invoked from the UI; these settings remain changed until adjusted again. Custom handles are exclusive to the active Normal Align toolbar tool. Invoking the operator from search while another tool is active does not add a second transform overlay.

The Object Mode **Gizmo** toggle hides the Normal Align arrows, plane handles and white center ring. Drag directly on the mesh to align while the gizmo is hidden. The setting is saved in the scene and is independent of Edit Mode and Blender’s global gizmo visibility.

**Grab → Face**: drag the mounting face of the selected object to a target surface. The source face center is the contact anchor and its geometric normal is opposed to the target normal by default. The face anchor remains independent of the origin in every alignment preset; the white center ring uses the remembered face in Combined mode. Alignment and offset settings are shared across all five Object Mode grab modes and no longer switch when changing the Grab dropdown. On upgrading an existing scene, the previously active settings bank is retained. Target Face gives geometric face-to-face contact on planar surfaces. The object origin stays fixed relative to the mesh. The remembered face frame is stored per object in local coordinates; grab the face again after mesh topology or geometry edits.

**Direct Grab** (enabled by default in Object Mode Settings): start a left-mouse drag on a visible selectable mesh without selecting it first. Normal Align uses the original press to select the source, then applies the existing Grab mode (Face and Auto Vertex Grab work together). A normal click still selects or updates the active face pivot. Escape restores the original selection and transform. Disable Direct Grab to require a selected active source. Gizmo drags are unchanged. Edit Mode has its own Direct Grab setting.

**Auto Vertex Grab** (enabled by default in Object Mode Settings): with Grab: Face, a vertex within 14 UI-scaled pixels of the original mouse press takes priority over face-center contact. The geometric normal and heading of the supporting hit face are retained, and the vertex becomes the remembered contact pivot. Away from vertices, face-center grabbing is unchanged. Disable the option for face-center-only placement. This does not enable target vertex snapping or alter Edit Mode.

### Combined Object Mode gizmo

**Flip Pivot:** available in all five Object Mode Grab modes with Combined enabled. Click or drag geometry in Surface Point, Vertex, Face or Bounding Box mode to set that mode’s pivot; Object Origin requires no geometry pick and uses the signed Pivot Up axis. Click Flip Pivot to relocate the gizmo to the center of the opposite evaluated bounding face. Auto / Face reverses the normal and preserves the tangent heading; Local and Global retain their chosen axes. Click again to restore the original contact. Each grab mode has its own remembered local pivot and flip state, and a new direct grab resets only that mode's flip. Changing Pivot Up disables an origin flip made for a different axis. The object and its actual origin do not move when toggling Flip Pivot. The combined move, rotate, regular scale handles and center-ring placement use the displayed effective pivot; cage grips keep their opposite-feature anchor. The X Opposite Contact shortcut and Bounding Box Opposite Face remain separate. On irregular geometry the opposite bounding face is a virtual envelope, not necessarily a real mesh face. Re-pick after unrelated geometry edits.

**Combined** is enabled by default in the Object Mode tool header for the Edit Mode-style move arrows, plane handles, rotation rings, scale cubes and uniform scale icon. Use a geometry Grab mode and **Auto / Face** to follow the remembered contact and normal. Click geometry on the active selected object to set its pivot without moving it, or drag to align it. Cancelled drags restore the previous pivot metadata. Local and Global retain explicit axis choices; the face center remains the pivot. Combined scale cubes, uniform scale and cage grips use one explicit object scale operator, independent of Blender’s native pivot setting. All cage grips anchor the opposite bounding feature (plane, edge or corner); regular gizmo scale handles use the grabbed-face pivot. In Auto / Face with a remembered geometry pivot or a flipped origin pivot, scaling acts on the active grabbed object only and uses exact object scaling when representable. In Auto / Face, when ordinary object TRS cannot represent the requested face-axis deformation, Normal Align automatically adds a **Normal Align Transform** Geometry Nodes modifier at the end of the unpinned stack, before any Pin to Last modifiers. Its full affine matrix transforms the geometry at that point in the stack around the requested anchor without changing the base mesh, existing object transform, shape keys or upstream modifier settings. Subsequent oblique drags reuse an intact, enabled Normal Align modifier immediately before the pinned tail; otherwise a new stage is inserted there. Cancel restores the prior modifier state and face anchor. Child hierarchies remain protected because a geometry-only transform would leave children behind. Local and Global retain the previous explicitly labelled shear-free approximation. Locked location/scale channels and active constraints are rejected rather than overwritten. Combined Move arrows and plane grips use a dedicated modal translation operator, freezing the displayed axes and moving the grabbed object without changing rotation, scale or mesh data. Shift enables precision; Ctrl toggles snapping. Native Move-only handles remain native. Rotation rings use a dedicated face-pivot operator with the exact displayed world axis; Ctrl snaps in 5° increments, Shift enables precision, and Ctrl+Shift uses 1° increments. Parented rotations requiring shear are refused rather than approximated. Before a geometry pivot is grabbed, the gizmo is displayed at the object origin for manual transforms; center-ring surface placement requires an explicit pick. Unflipped Object Origin keeps the original object-axis and multi-selection behavior. Disable Combined to return to the original Move-only layout. **Gizmo** hides both layouts, including the cage.

Enable **Cage** for tight evaluated geometry bounds in the current gizmo frame and one-axis face, independent two-axis edge and free corner grips (optional uniform lock). In Auto / Face the cage fits only the active grabbed object. Each of the six face-center handles scales only its own side: the opposite bounding plane stays fixed, in the displayed cage orientation. This temporary scaling anchor does not replace the remembered gizmo pivot. Edge grips scale along two axes while the opposite edge stays fixed; corner grips scale freely along the three cage axes from a view-plane drag while the opposite corner stays fixed. Enable **Settings → Lock Corners** to restore uniform corner scaling. Grips solve the 3D ray constraint when possible, with a projected fallback for shallow views. **Link XY** scales X and Y together while keeping the Z factor at 1, around the opposite cage edge. Cage scaling uses whole-object transforms when representable; exact oblique Auto / Face scales use the final Normal Align Transform modifier when necessary. Shift gives precision; Ctrl gives incremental scaling. Geometry snapping for cage scaling supports a single selected mesh with the magnet and scale snapping enabled; multiple selected meshes support incremental cage scaling. Native object transformations are subject to Blender's object transform representation, including nonuniform parent scales and constraints.

**Transform** (Transform Only) disables surface alignment for direct mesh and center-ring drags; those drags still move the active object. Native handles operate on the selected objects. Combined Auto / Face handles operate on the active grabbed object; Local and Global handles move selected editable objects. The Edit Mode GPU component preview, selected-component pivots, soft component selection and topology slides remain Edit Mode functionality. Object Mode settings are saved separately in the scene.

## Edit Mode

Select vertices, edges or faces and activate Normal Align. Use the Move dropdown in the tool header:

| Move scope | Behavior |
| --- | --- |
| Smart Element Grab | Transform all visible connected islands touched by the selection. |
| Selected Only | Transform only selected components; neighboring geometry may deform. |

**Fast Transform** enables the deferred GPU engine. **Transform Only** disables surface alignment and target snapping while retaining increment controls. The compact header exposes Move scope, magnet, Step, Soft, Gizmo, Cage and duplication controls; additional options are in Settings. The extended tool header also provides Vertex Slide and Edge Slide.

| Gizmo handle | Operation |
| --- | --- |
| X/Y/Z arrows | Constrained translation |
| Plane squares | Two-axis translation |
| Colored rings | Rotation around gizmo axes |
| Axis cubes | Single-axis scale |
| Outer scale icon | Uniform scale |
| White center ring | Free move or surface alignment |
| Scale Cage | One-axis face, two-axis edge and free corner scaling; optional uniform corner lock and linked XY |

### Edit Mode Direct Grab

Enabled by default in Settings for both regular and Fast Transform. Drag a visible vertex, edge or face using the active Blender mesh selection mode, without preselecting it. Picking uses the original mouse press. Dragging already-selected geometry retains the selection; dragging unselected geometry replaces it. Smart Element Grab moves the touched connected island; Selected Only moves selected components. Escape restores the previous selection and transform. Ordinary click selection and gizmo drags are unchanged. Turn off Vertex/Edge Slide before direct placement. Fast Component preview safety restrictions still apply.

### Edit Mode cage scaling

Enable **Cage** in the Edit Mode header. Face-center handles scale only the dragged side along one cage axis; edge handles scale along two axes; corners drag freely in the view plane with independent XYZ factors. Each grip anchors its opposite bounding feature. Enable **Lock Corners** to restore uniform corner scaling. **Link XY** applies the same factor to X and Y on XY edge grips, with Z unchanged and the opposite edge fixed. Both toggles are off by default and independent from Object Mode. Regular gizmo scale controls retain the selection pivot.

The cage uses the displayed orientation and the current Move scope, with the same 3D constraint solver for regular and Fast Component transforms. Geometry snapping, precision and supported increment controls remain available. Linked geometry snapping projects the target onto the allowed proportional scale path. F9 exposes the independent axis factors after scaling. Unsupported Fast Cage operations report a warning rather than falling back to native resize with a different pivot; disable Fast Transform to use the regular cage where appropriate. Free corner dragging uses two screen coordinates resolved into three cage-axis factors, not three independently controllable mouse dimensions.

### Surface contact

When Target is Face, discrete vertex/edge snapping uses a face normal rather than an averaged vertex/edge normal where a supporting face is available. If no discrete edit-mode snap is in range, the normal alignment tool can still align to the surface. Object Mode retries evaluated target meshes when the main scene ray misses. A small release-only ray miss retains the last valid contact; moving away during the drag still permits free movement. These changes apply to the custom alignment tool, not Blender's separate Native Move preset.

### Topology slides

Select vertices or an eligible edge loop, then click **Vertex Slide** or **Edge Slide** in the tool header. The active button stays highlighted; click again to return to regular Move. Drag the Move arrows, plane grips or white center grip. Rotation and scale handles are temporarily hidden while slide mode is active; existing Move scope and gizmo settings are preserved. Slides act on selected elements only.

With Fast Transform and GPU Preview enabled, vertex slides follow stationary connected edges, and supported edge paths slide coherently along adjacent quad strips. The GPU preview builds local deformation rails once, draws a shaded or wire patch and commits once on release. No surface-snapping BVH is needed. The axis arrow chooses a screen-projected direction; plane and center grips choose direction from the initial mouse motion. Shift enables fine movement, Ctrl toggles 0.1 (Shift+Ctrl 0.01) slide-factor increments, and Esc cancels. Slide factors are clamped to existing edge endpoints. The selected topology and UV coordinates are retained; the fast geometry-only slide does not interpolate UVs or other face attributes.

When Fast Transform is off, or for irregular topology, Auto Merge, edit symmetry, shape keys, deformation cages, very large selections or requested face attribute/UV correction, Blender's native slide is used. **Native Slide UV Correction** in Settings opts into native sliding. Native slide direction follows Blender's mouse-driven behavior, rather than a strict gizmo axis. Normal native undo is retained in both modes. Large mesh visibility refresh and undo can still introduce delays. The GPU slide shaders and interactive behavior require live Blender testing.

### Dense-mesh latency

For the lowest drag-start synchronization overhead, use **Shaded Overlay (Fast)** in Edit Mode Settings. The original geometry remains visible until release. **Shaded + Hide Original** remains the default and requires native mesh visibility synchronization. The experimental stationary BVH cache is still opt-in; navigation profiling is disabled in public builds. Undo remains native and retains separate undo steps.

### Custom normals and exact face scaling

Object Mode Settings → **Scale Commit** controls what happens to the generated Normal Align Transform when scaling is confirmed:

- **Auto Apply (default):** bake only the Normal Align matrix into a single-user base mesh and remove the generated modifier, even with other modifiers present. Existing modifiers remain live and in order, but their evaluated results may change (for example Bevel, Mirror or Boolean).
- **Safe Apply:** bake only editable plain meshes without other modifiers or shape keys; otherwise retain the final stage to preserve the preview.
- **Keep Modifier:** retain the final Normal Align Transform and reuse it when possible.
- **Always Add Modifier (off by default):** route every Combined gizmo or cage scale through the final modifier, including uniform and local-axis scaling. Combine with Keep Modifier for fully non-destructive scaling. This setting does not affect Edit Mode or Blender native tools.

Shape keys, shared mesh data (Alt+D linked duplicates), library-linked or uneditable mesh data, and unsuccessful bakes retain the final modifier in both apply modes. Existing user modifiers are never applied or removed. Baking preserves UVs, topology and custom corner normals without changing other mesh users. Shared meshes remain linked: the affine modifier is retained on the scaled object only, so subsequent base mesh edits propagate to every duplicate. Ordinary representable object scaling still needs no modifier unless Always Add Modifier is enabled. Previously broken links are not automatically repaired. Cancel restores the prior state. Child hierarchies, locked channels and active constraints still have safeguards. Pinned final modifiers (including Smooth by Angle) remain pinned and evaluate after Normal Align. Auto Apply removes only Normal Align; Safe Apply retains it if other modifiers exist. Geometry-changing pinned modifiers may reevaluate after scaling. The post-stack preview scales evaluated geometry, not upstream modifier parameters or external cutter/rig objects. Expensive stacks may increase drag evaluation cost. Use Undo to discard baked deformation; remove a retained generated modifier and re-grab a face to refresh the pivot if needed. Edit Mode operates on base geometry. Runtime evaluation and undo still need Blender testing.

### Per-axis rotation locks

Enable **Lock Rotation**, then toggle X, Y and Z individually. A selected axis is locked. All three are selected by default, preserving the original translation-only behavior. With **Z alone locked**, Normal Align aligns the grabbed normal (or configured source axis) to the target using the shortest rotation and preserves the original surface heading. Target edge heading and remembered Twist are ignored in this mode; explicit pitch/yaw and flip adjustments still apply. Other partial locks zero the selected relative XYZ Euler components in the drag-start gizmo frame and can prevent full normal alignment. They are not absolute object rotation-channel locks. The Position Only preset always preserves the complete rotation. Manual rotation handles are unaffected. Object and Edit Mode settings are independent, including Fast Transform and F9.


## Development and testing

The repository includes six standalone regression suites (`TEST_*_STATIC.py`), a Blender-specific runtime test (`TEST_AFFINE_RUNTIME.py`), and the [interactive regression checklist](TEST_CHECKLIST.md). NumPy and SciPy are test-only dependencies, not extension requirements.

From the repository root, using Python 3.13:

```sh
python -m pip install -r requirements-test.txt
python -m unittest discover -p "TEST_*_STATIC.py" -v
```

### Registration and upgrade smoke test (2.0.89)

Run in an isolated factory-startup Blender session, once for each supported Blender release:

```sh
blender -b --factory-startup --python-exit-code 1 --python TEST_ENABLE_RUNTIME.py
```

This test enables and disables a temporary local copy using Blender's actual add-on registration API three times. It checks the restricted-data registration path, settings migration, removal of scene properties, handlers and the pending one-shot timer. It is not a test of the Extensions UI or interactive viewport behavior. Also reinstall the built ZIP from Preferences and test the saved grab settings on a copy of an existing blend file. Do not treat static checks alone as proof that an update works in Blender.

The GitHub Actions workflow runs Python syntax checks and the static tests on pushes and pull requests. Static tests exercise extracted source functions with simulated Blender APIs and math; they do not prove interactive viewport behavior. For actual Geometry Nodes evaluation, run with Blender installed:

```sh
blender --background --factory-startup --python-exit-code 1 --python TEST_AFFINE_RUNTIME.py
```

Run the interactive checklist in Blender before publishing. To build and validate the extension from the repository root:

```sh
blender --command extension build
blender --command extension validate normal_align-2.0.90.zip
```

Repository-only artwork, CI configuration and test files are excluded from the extension build.

## Media

- [Featured image](docs/assets/featured-image.png)
- [Surface placement illustration](docs/assets/surface-snap-demo.png)
- [Current toolbar icon (256 × 256 PNG)](docs/assets/icon.png)

The promotional images are illustrations from earlier versions, not screenshots of every current control.

## Stability smoke tests (2.0.85)

Run in a disposable factory-startup Blender session, not a production scene:

```sh
blender -b --factory-startup --python-exit-code 1 --python TEST_STABILITY_RUNTIME.py
```

The smoke test checks live BMesh and Object Mode recovery of preview flags, preservation of previously hidden vertices, and native Reset All with locks and deltas. It does not exercise actual mouse events or GPU drawing. See TEST_CHECKLIST.md for interactive testing. The static suite passed 52 tests; Blender runtime testing remains pending. If source recovery refuses a changed topology, inspect the system console and review visibility before continuing.

## Real Blender release gate

The GitHub Actions workflow runs static tests and the official extension installer, upgrade/reinstall, real operator and mesh tests, GPU previews and a directly invoked modal smoke test against Blender 4.5.0 and 5.3.0. Both matrix jobs must pass before the workflow produces `verified-extension`; a version tag then creates a draft release using that artifact. The workflow does not itself prevent a maintainer from manually uploading an unverified ZIP. Configure required checks in the GitHub repository settings and use the verified artifact for publication.

Linux local reproduction (requires Python test dependencies, Xvfb, xauth, X11 utilities, libXtst and Mesa/OpenGL):

```bash
python -m unittest discover -p 'TEST_*_STATIC.py' -v
bash ci/test-installed.sh /path/to/blender /path/to/normal_align-2.0.90.zip
for test in TEST_*_RUNTIME.py; do
  /path/to/blender -b --factory-startup --python-exit-code 1 --python "$test"
done
```

See [the 2.0.89 runtime audit](docs/audit/2.0.89/README.md) for measured results and remaining interactive coverage. Blender 4.5 is a required test target, not a locally verified result yet.
