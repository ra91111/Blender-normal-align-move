# Normal Align 1.2.6
The Normal Align sidebar tab is hidden by default. Enable Show Sidebar Panel in the extension preferences to restore it. Save Blender preferences to retain the choice. Toolbar, shortcuts and alignment behavior are unchanged.

# Normal Align 1.2.5
Saved alignment mode, target normal, pivot axis, flip, twist, tilt and offset are reused on every drag. Confirmed edits are saved for both center and mesh drags. Center dragging always uses the existing origin without replacing the saved mesh grab mode. Axis handles no longer apply the global snapping preset; Native Move explicitly applies it. R still resets rotations on request. Existing saved flip values are respected; new scenes default to outward alignment.

# Normal Align 1.2.3

Select Normal Align in the Object Mode toolbar. Drag the interactive white center ring from the active object's existing origin, even inside empty geometry. The ring invokes Blender's native unconstrained Move with Face Project and Align Rotation to Target. Colored arrows invoke constrained native Move. Drag the mesh itself for advanced custom alignment. Alt+N still activates Blender's exact built-in Move tool with the same preset. The custom toolbar gizmo uses Blender gizmo primitives, not the original visual-only overlay. Settings are applied when a handle is invoked and persist in the scene.

# Normal Align 1.2.1

Default workflow: in Object Mode press Alt+N or use N-panel > Normal Align > Normal Align - Native Move. This applies the native Blender snapping preset and activates the actual Move tool. Drag the white center handle for unconstrained movement, or use the colored axes/planes for constrained movement. The transform pivot is Active Element, placing the native Move gizmo at the active object’s existing origin even with multiple objects selected. Snap Base remains Center. This changes scene snapping and orientation settings and leaves them enabled until changed manually. The advanced custom alignment toolbar tool remains available under Normal Align (Advanced); its header also has a Native Move button. No changes are made to mesh data or the object's local origin.

# Normal Align 1.1.0

Blender 4.5 LTS or newer. Install the ZIP from Preferences > Get Extensions > Install from Disk. Select a mesh in Object Mode, activate Normal Align in the toolbar or press Alt+N, then hold LMB on the source and drag. Release to confirm; Esc cancels.

## Alignment modes
- Surface + Face Edges: exact picked face normals and polygon headings.
- Local Axis to Surface: exact picked normal in Auto, or a signed local axis.
- Local Up to Surface (default): chosen local axis points outward along the target normal.
- World Axis to Surface: chosen local axis follows the normal; heading follows a projected world axis.
- Match Target XYZ: copies target rotation; does not guarantee normal alignment.

Source Grab: Object Origin (default), Surface Point or Vertex. Object Origin places the existing pivot at the target hit point, plus any selected offset. Local Up to Surface defaults to +Z. Existing saved scene settings are retained; select Object Origin and Local Up to Surface manually if needed. A live RGB local-axis indicator and pivot ring follow the object during dragging, even over opaque geometry. The indicator is a visual overlay, not an interactive transform handle. Target normals: Face, Smooth or Vertex. Free dragging works outside target geometry.

## Controls
Arrows: quarter turns; X: flip; F: oppose normals (where applicable); R: reset rotations; wheel: twist; Shift+wheel: offset; F9: adjust; Ctrl+Z: undo. Extra rotations can override exact normal alignment. Confirmed settings are remembered per scene; save the blend file to retain them.

## Origin protection
The tool writes only the source object world transform. It does not edit mesh data, redefine local axes, relocate the origin relative to geometry or apply transforms. The origin moves in world space with the object. Existing modifiers, constraints or parent transforms may affect the evaluated result; test complex rigs separately. Target mesh data is not edited.

## License and testing
Code: GPL-3.0-or-later. Toolbar icon: CC0-1.0; generator included. No external dependencies or network permissions. Python syntax and archive checks passed; interactive Blender testing and official platform validation remain outstanding.

## Version 1.1.1
The local-axis pivot overlay appears as soon as Normal Align is selected in the toolbar and a mesh is selected. It stays visible before, during and after dragging, follows selection and transforms, and disappears when another tool is selected (except during a keyboard-invoked Normal Align operation). The overlay is visual, not an interactive transform handle. No timer or file-load handler is used.

## 1.1.2
Pivot + Grabbed Face is the new default. Grab the outward-facing planar face; its exact normal aligns to the target normal while the existing object origin snaps to the target. F reverses the normal; R resets rotation offsets. Automatic mode resets tilt on each new drag. The previous explicit axis and face modes remain available. Existing scenes start with the new alignment mode; other saved settings are retained.


### 1.2.3
- Fixed oversized interactive gizmos by using Blender zoom-independent sizing.

### 1.2.4
The Normal Align toolbar center ring starts the live custom pivot drag directly, without picking source geometry. The existing origin follows the target hit and the chosen Pivot Up axis (default +Z) aligns to its normal. Axis arrows still use native constrained translation. The separate Native Move preset remains available.

### 1.2.5
Saved alignment mode, target normal, pivot axis, flip, twist, tilt and offset are reused on every drag. Confirmed edits are saved for both center and mesh drags. Center dragging always uses the existing origin without replacing the saved mesh grab mode. Axis handles no longer apply the global snapping preset; Native Move explicitly applies it. R still resets rotations on request. Existing saved flip values are respected; new scenes default to outward alignment.

### 1.2.6
The Normal Align sidebar tab is hidden by default. Enable Show Sidebar Panel in the extension preferences to restore it. Save Blender preferences to retain the choice. Toolbar, shortcuts and alignment behavior are unchanged.
