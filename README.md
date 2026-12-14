# Normal Align 2.0.79

**Move, snap and align geometry with a combined transform gizmo.**

Normal Align combines surface placement in Object Mode with connected-island and component editing in Mesh Edit Mode. The Fast Transform engine provides a deferred GPU preview for supported operations on dense meshes.

- Minimum Blender version: 4.5.0. Intended for Blender 4.5–5.3.
- License: GPL-3.0-or-later; bundled toolbar icon and generator: CC0-1.0.

## Position-only surface snapping

Choose **Alignment → Position Only** or enable **Lock Rotation** next to Alignment to move the grabbed point along the target surface without rotating the object or selected geometry. Surface Offset is still applied along the target normal. The lock only affects surface alignment, not manual rotation rings. Object and Edit Mode have independent lock settings, off by default. Unlock to resume the chosen alignment preset. Fast Transform uses the same translation path.

## Installation

In Blender, open **Edit → Preferences → Get Extensions**, choose **Install from Disk** in the top-right menu, and select `normal_align-2.0.79.zip`. Enable the extension if necessary. Disable the separate Fast Component Transform add-on if installed, since its functionality is integrated here. Restart Blender if an earlier installation failed partway through registration.

Open the 3D Viewport toolbar (`T`) and activate **Normal Align**, located near the Transform tool.

## Gizmo appearance

Object Mode and Edit Mode have independent **Gizmo Size** and **Gizmo Thickness** sliders in the Normal Align Settings popover and add-on preferences. Thickness ranges from 1 to 6 (default 1.0 in both modes); it adjusts the rotation rings, center ring, cage outline and move arrow shafts without changing the gizmo size, handle positions or transform pivot. Filled scale and plane handles retain their existing sizes. Preferences are saved independently of the scene.

The large white view-axis rotation ring is omitted in both modes. The three colored axis rings, small white center drag ring and uniform scale icon remain available.

## Shared alignment settings

Both Object and Edit Mode expose **Alignment** and **Settings** in the Normal Align tool header. Settings and F9 after a successful custom surface alignment use the same order: alignment preset, relevant axes, Align Surface Heading, Oppose Normals, Twist, Surface Offset, Up / Down, Left / Right, and Flip Axis 180°. Fast Component Transform also supports these F9 controls. Free movement and vertex-only snapping retain their own relevant controls. Native Move remains Blender’s own operator.

## Object Mode

The Grab and Target tool-header dropdowns use compact widths; the Settings popover retains the full-width controls and all choices. The Object Mode header uses the short label **Transform** for Transform Only. The separate Native preset is available in Settings and the Normal Align sidebar, not in the tool header.

**X — Flip Axis 180°:** during surface placement, flip the object and move its actual opposite mesh support onto the target plane. The correction follows the target normal and respects Surface Offset. Press X again to return to the original grab contact. The grabbed-face frame remains stored, the object origin is not edited, and F9 Flip Axis uses the same correction. The evaluated mesh vertices determine the contact plane, avoiding the extra gap from a projected bounding box. Invalid or empty evaluated geometry falls back to the bounding box. Edit Mode flip behavior is unchanged.

New scenes default to Gizmo and Combined enabled, Grab: Face, Target: Face, Auto / Face orientation, Surface + Face Edges alignment, Align Surface Heading and Oppose Normals enabled, zero offsets and rotations, and Cage and Transform Only disabled. Gizmo size defaults to 100% and thickness to 1.0 in both modes, with independent preferences. Surface + Face Edges, Align Surface Heading and Oppose Normals are also the defaults for Edit Mode and general Object Mode alignment. Existing explicitly saved preferences remain unchanged. The Pivot Up header control is hidden in Face grab mode; relevant axis options remain in Settings. The Snap button reflects Blender’s own scene magnet setting, which is not overwritten. Existing saved scene settings are preserved.

Drag the white center ring to place the active object by its existing origin, or drag the mesh using the chosen source grab mode. Hover over the target surface, release to confirm, or press Esc to cancel. The colored arrows and plane squares use constrained movement along the displayed axes in Combined mode; the Move-only layout uses Blender’s native Move. The tool does not rewrite the object's origin or mesh geometry. The separate Native Move preset sets Blender's snapping and orientation options; requires confirmation when invoked from the UI; these settings remain changed until adjusted again. Custom handles are exclusive to the active Normal Align toolbar tool. Invoking the operator from search while another tool is active does not add a second transform overlay.

The Object Mode **Gizmo** toggle hides the Normal Align arrows, plane handles and white center ring. Drag directly on the mesh to align while the gizmo is hidden. The setting is saved in the scene and is independent of Edit Mode and Blender’s global gizmo visibility.

**Grab → Face**: drag the mounting face of the selected object to a target surface. The source face center is the contact anchor and its geometric normal is opposed to the target normal by default. The face anchor remains independent of the origin in every alignment preset; the white center ring uses the remembered face in Combined mode (otherwise the origin). Face-specific alignment and offset settings are remembered separately and start with flush-contact defaults. Target Face gives geometric face-to-face contact on planar surfaces. The object origin stays fixed relative to the mesh. The remembered face frame is stored per object in local coordinates; grab the face again after mesh topology or geometry edits.

**Direct Grab** (enabled by default in Object Mode Settings): start a left-mouse drag on a visible selectable mesh without selecting it first. Normal Align uses the original press to select the source, then applies the existing Grab mode (Face and Auto Vertex Grab work together). A normal click still selects or updates the active face pivot. Escape restores the original selection and transform. Disable Direct Grab to require a selected active source. Gizmo drags are unchanged. Edit Mode has its own Direct Grab setting.

**Auto Vertex Grab** (enabled by default in Object Mode Settings): with Grab: Face, a vertex within 14 UI-scaled pixels of the original mouse press takes priority over face-center contact. The geometric normal and heading of the supporting hit face are retained, and the vertex becomes the remembered contact pivot. Away from vertices, face-center grabbing is unchanged. Disable the option for face-center-only placement. This does not enable target vertex snapping or alter Edit Mode.

### Combined Object Mode gizmo

**Flip Pivot:** in Combined mode with Grab: Face, click the toolbar or Settings button to relocate the gizmo to the center of the opposite evaluated bounding-box face along the grabbed normal. Auto / Face reverses its Z direction and preserves its X heading. Local and Global retain their chosen axes. Click again to restore the original contact (including automatic vertex grabs). The object and its actual origin do not move. The opposite pivot is stored as a mesh-local point, follows transforms and is per object and undoable; a new direct grab resets it. Center-ring placement and combined move, rotate and scale use the effective pivot. On irregular geometry the opposite bounding face is a virtual envelope, not necessarily a real mesh face.

**Combined** is enabled by default in the Object Mode tool header for the Edit Mode-style move arrows, plane handles, rotation rings, scale cubes and uniform scale icon. Use **Grab: Face** and **Auto / Face** to follow the last grabbed face center and normal. Click a face on the active selected object to set the face pivot without moving the object, or drag a face to align it. Cancelled drags restore the previous face pivot. Local and Global retain explicit axis choices; the face center remains the pivot. Combined scale cubes, uniform scale and cage grips use one explicit object scale operator, independent of Blender’s native pivot setting. All cage grips anchor the opposite bounding feature (plane, edge or corner); regular gizmo scale handles use the grabbed-face pivot. In Auto / Face with a grabbed face, scaling acts on the active grabbed object only and uses exact object scaling when representable. In Auto / Face, when ordinary object TRS cannot represent the requested face-axis deformation, Normal Align automatically adds a **Normal Align Transform** Geometry Nodes modifier at the end of the unpinned stack, before any Pin to Last modifiers. Its full affine matrix transforms the geometry at that point in the stack around the requested anchor without changing the base mesh, existing object transform, shape keys or upstream modifier settings. Subsequent oblique drags reuse an intact, enabled Normal Align modifier immediately before the pinned tail; otherwise a new stage is inserted there. Cancel restores the prior modifier state and face anchor. Child hierarchies remain protected because a geometry-only transform would leave children behind. Local and Global retain the previous explicitly labelled shear-free approximation. Locked location/scale channels and active constraints are rejected rather than overwritten. Combined Move arrows and plane grips use a dedicated modal translation operator, freezing the displayed axes and moving the grabbed object without changing rotation, scale or mesh data. Shift enables precision; Ctrl toggles snapping. Native Move-only handles remain native. Rotation rings use a dedicated face-pivot operator with the exact displayed world axis; Ctrl snaps in 5° increments, Shift enables precision, and Ctrl+Shift uses 1° increments. Parented rotations requiring shear are refused rather than approximated. Before a face is grabbed, or when using other grab modes, the gizmo uses the object origin. Disable Combined to return to the original Move-only layout. **Gizmo** hides both layouts, including the cage.

Enable **Cage** for tight evaluated geometry bounds in the current gizmo frame and one-axis face, independent two-axis edge and free corner grips (optional uniform lock). In Auto / Face the cage fits only the active grabbed object. Each of the six face-center handles scales only its own side: the opposite bounding plane stays fixed, in the displayed cage orientation. This temporary scaling anchor does not replace the remembered gizmo pivot. Edge grips scale along two axes while the opposite edge stays fixed; corner grips scale freely along the three cage axes from a view-plane drag while the opposite corner stays fixed. Enable **Lock Corners** to restore uniform corner scaling. Grips solve the 3D ray constraint when possible, with a projected fallback for shallow views. **Link XY** scales X and Y together while keeping the Z factor at 1, around the opposite cage edge. Cage scaling uses whole-object transforms when representable; exact oblique Auto / Face scales use the final Normal Align Transform modifier when necessary. Shift gives precision; Ctrl gives incremental scaling. Geometry snapping for cage scaling supports a single selected mesh with the magnet and scale snapping enabled; multiple selected meshes support incremental cage scaling. Native object transformations are subject to Blender's object transform representation, including nonuniform parent scales and constraints.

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

Enable **Lock Rotation**, then toggle X, Y and Z individually. A selected axis is locked. All three are selected by default, preserving the original translation-only behavior. Partial locks zero the corresponding relative XYZ Euler rotation components in the gizmo coordinate frame captured at the start of the drag; they are not absolute object rotation-channel locks. The grabbed contact point still snaps to the target, but partial locks can prevent full normal alignment. The Position Only preset always preserves the complete rotation. Manual rotation handles are unaffected. Object and Edit Mode settings are independent, including Fast Transform and F9.
