# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in a disposable factory-startup session:
blender -b --factory-startup --python-exit-code 1 --python TEST_STABILITY_RUNTIME.py
Exercises real BMesh/RNA recovery and native transform reset (not GPU/modal UI).
"""
import ast
import importlib.util
from pathlib import Path
import bpy
import bmesh

root = Path(__file__).parent
spec = importlib.util.spec_from_file_location('na_preview_runtime', root / 'preview_resources.py')
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)


def test_visibility(leave_edit):
    bpy.ops.mesh.primitive_cube_add()
    ob = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='DESELECT')
    bm = bmesh.from_edit_mesh(ob.data)
    bm.verts.ensure_lookup_table()
    # Use isolated test vertices so no edge/face visibility flush is ambiguous.
    a = bm.verts.new((20, 0, 0))
    b = bm.verts.new((21, 0, 0))
    a.select = True
    b.hide = True
    bm.select_history.add(a)
    bmesh.update_edit_mesh(ob.data)
    snapshot = preview.VisibilitySnapshot(ob, bm, [(a, True)], list(bm.select_history), bm.faces.active)
    a.select = False
    a.hide = True
    bm.select_history.validate()
    bmesh.update_edit_mesh(ob.data, loop_triangles=False, destructive=False)
    if leave_edit:
        bpy.ops.object.mode_set(mode='OBJECT')
    snapshot.restore()
    if not ob.data.is_editmode:
        bpy.ops.object.mode_set(mode='EDIT')
    fresh = bmesh.from_edit_mesh(ob.data)
    v = next(v for v in fresh.verts if v.co.x == 20)
    already_hidden = next(v for v in fresh.verts if v.co.x == 21)
    assert not v.hide and v.select, 'Preview vertex not restored'
    assert already_hidden.hide, 'Previously hidden vertex was changed'
    bpy.ops.object.mode_set(mode='OBJECT')
    print('PASS: visibility recovery', 'after exiting Edit Mode' if leave_edit else 'in Edit Mode')


def test_reset():
    tree = ast.parse((root / '__init__.py').read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'OBJECT_OT_normal_align_reset_all')
    env = {'bpy': bpy, '__name__': __name__, 'redraw_gizmo_viewports': lambda *args: None}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), '__init__.py', 'exec'), env)
    operator = env[cls.name]
    bpy.utils.register_class(operator)
    try:
        bpy.ops.object.select_all(action='DESELECT')
        bpy.ops.mesh.primitive_cube_add()
        ob = bpy.context.object
        ob.location = (1, 2, 3)
        ob.rotation_euler = (0.1, 0.2, 0.3)
        ob.scale = (2, 3, 4)
        ob.delta_location = (0.2, 0.3, 0.4)
        ob.lock_location[0] = True
        delta = tuple(ob.delta_location)
        assert 'FINISHED' in bpy.ops.object.normal_align_reset_all()
        assert tuple(ob.location) == (1, 0, 0)
        assert all(abs(x) < 1e-6 for x in ob.rotation_euler)
        assert tuple(ob.scale) == (1, 1, 1)
        assert tuple(ob.delta_location) == delta
        print('PASS: native Reset All with locked location and preserved delta')
    finally:
        bpy.utils.unregister_class(operator)


if __name__ == '__main__':
    test_visibility(False)
    test_visibility(True)
    test_reset()
