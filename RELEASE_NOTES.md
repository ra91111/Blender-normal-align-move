# Normal Align v2.0.84

## 2.0.84 — Reset Transforms

- Add Reset Location, Reset Rotation, Reset Scale and Reset All to Object Mode Settings and the optional sidebar.
- Use Blender native Clear Transform operations on selected editable objects, respecting native channel locks and retaining delta transforms. Reset is not Apply Transform. Existing mesh-local grab anchors and modifiers are not explicitly changed.
- Group Reset All in one undoable operator. Leave the main toolbar and Edit Mode unchanged.
- Add simulated reset dispatch and UI wiring tests. Live Blender verification remains outstanding.

