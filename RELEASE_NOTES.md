# Normal Align 2.0.62 — Direct Grab cleanup

- Avoid an unnecessary initial selection scan on Fast Transform Direct Grab startup.
- Remove the obsolete Fast Component Direct Drag scene property; the shared Edit Mode Direct Grab setting remains authoritative.
- Add explicit build exclusions for development metadata, generated archives and Python caches.
- Omit the unverified optional website URL until a confirmed project link is available.
- Preserve native selection picking, restoration, F9 redo, cage scaling and Object Mode behavior.

Static checks only. Interactive Blender testing and official extension validation remain outstanding.
