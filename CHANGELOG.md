# Changelog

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
