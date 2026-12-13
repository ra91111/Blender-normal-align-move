# Normal Align 2.0.32

**Move, snap and align geometry with a combined transform gizmo.**

Normal Align combines surface placement in Object Mode with connected-island and component editing in Mesh Edit Mode. The Fast Transform engine provides a deferred GPU preview for supported operations on dense meshes.

- Minimum Blender version: 4.5.0. Intended for Blender 4.5–5.3.
- License: GPL-3.0-or-later; bundled toolbar icon and generator: CC0-1.0.
- [Blender Extensions listing](https://extensions.blender.org/add-ons/normal-align/)

## Installation

In Blender, open **Edit → Preferences → Get Extensions**, choose **Install from Disk** in the top-right menu, and select `normal_align-2.0.32.zip`. Enable the extension if necessary. Disable the separate Fast Component Transform add-on if installed, since its functionality is integrated here. Restart Blender if an earlier installation failed partway through registration.

Open the 3D Viewport toolbar (`T`) and activate **Normal Align**, located near the Transform tool.

## Object Mode

Drag the white center ring to place the active object by its existing origin, or drag the mesh using the chosen source grab mode. Hover over the target surface, release to confirm, or press Esc to cancel. The colored arrows and plane squares use constrained native Move operations. The tool does not rewrite the object's origin or mesh geometry. The separate Native Move preset sets Blender's snapping and orientation options; requires confirmation when invoked from the UI; these settings remain changed until adjusted again. Custom handles are exclusive to the active Normal Align toolbar tool. Invoking the operator from search while another tool is active does not add a second transform overlay.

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
| Outer white ring | View-axis rotation |
| Axis cubes | Single-axis scale |
| Outer scale icon | Uniform scale |
| White center ring | Free move or surface alignment |
| Scale Cage | One-axis face, two-axis edge and uniform corner scaling |

### Topology slides

Select vertices or an eligible edge loop, then click **Vertex Slide** or **Edge Slide** in the tool header. The active button stays highlighted; click again to return to regular Move. Drag the Move arrows, plane grips or white center grip. Rotation and scale handles are temporarily hidden while slide mode is active; existing Move scope and gizmo settings are preserved. Slides act on selected elements only.

With Fast Transform and GPU Preview enabled, vertex slides follow stationary connected edges, and supported edge paths slide coherently along adjacent quad strips. The GPU preview builds local deformation rails once, draws a shaded or wire patch and commits once on release. No surface-snapping BVH is needed. The axis arrow chooses a screen-projected direction; plane and center grips choose direction from the initial mouse motion. Shift enables fine movement, Ctrl toggles 0.1 (Shift+Ctrl 0.01) slide-factor increments, and Esc cancels. Slide factors are clamped to existing edge endpoints. The selected topology and UV coordinates are retained; the fast geometry-only slide does not interpolate UVs or other face attributes.

When Fast Transform is off, or for irregular topology, Auto Merge, edit symmetry, shape keys, deformation cages, very large selections or requested face attribute/UV correction, Blender's native slide is used. **Native Slide UV Correction** in Settings opts into native sliding. Native slide direction follows Blender's mouse-driven behavior, rather than a strict gizmo axis. Normal native undo is retained in both modes. Large mesh visibility refresh and undo can still introduce delays. The GPU slide shaders and interactive behavior require live Blender testing.

### Dense-mesh latency

For the lowest drag-start synchronization overhead, use **Shaded Overlay (Fast)** in Edit Mode Settings. The original geometry remains visible until release. **Shaded + Hide Original** remains the default and requires native mesh visibility synchronization. The experimental stationary BVH cache is still opt-in; profiling reports cache misses and the interval from preview preparation completion to the first draw. Undo remains native and retains separate undo steps.
