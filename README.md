# Normal Align 1.0.0

Blender 4.5 LTS or newer. Install the ZIP from Preferences > Get Extensions > Install from Disk. Select a mesh in Object Mode, activate Normal Align in the toolbar or press Alt+N, then hold LMB on the source and drag. Release to confirm; Esc cancels.

## Alignment modes
- Surface + Face Edges (default): exact picked face normals and polygon headings.
- Local Axis to Surface: exact picked normal in Auto, or a signed local axis.
- Local Up to Surface: chosen local axis points outward along the target normal.
- World Axis to Surface: chosen local axis follows the normal; heading follows a projected world axis.
- Match Target XYZ: copies target rotation; does not guarantee normal alignment.

Source Grab: Surface Point, Vertex or Object Origin. Target normals: Face, Smooth or Vertex. Free dragging works outside target geometry.

## Controls
Arrows: quarter turns; X: flip; F: oppose normals (where applicable); R: reset rotations; wheel: twist; Shift+wheel: offset; F9: adjust; Ctrl+Z: undo. Extra rotations can override exact normal alignment. Confirmed settings are remembered per scene; save the blend file to retain them.

## Origin protection
The tool writes only the source object world transform. It does not edit mesh data, redefine local axes, relocate the origin relative to geometry or apply transforms. The origin moves in world space with the object. Existing modifiers, constraints or parent transforms may affect the evaluated result; test complex rigs separately. Target mesh data is not edited.

## License and testing
Code: GPL-3.0-or-later. Toolbar icon: CC0-1.0; generator included. No external dependencies or network permissions. Python syntax and archive checks passed; interactive Blender testing and official platform validation remain outstanding.
