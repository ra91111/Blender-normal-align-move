# SPDX-License-Identifier: GPL-3.0-or-later
"""Run from the extracted source tree: blender -b --factory-startup
--python-exit-code 1 --python TEST_AFFINE_RUNTIME.py
Tests the actual Geometry Nodes graph, not interactive gizmo input.
"""
import importlib.util
from pathlib import Path
import bpy
from mathutils import Matrix, Vector

spec = importlib.util.spec_from_file_location('na_affine_test', Path(__file__).with_name('affine_modifier.py'))
na = importlib.util.module_from_spec(spec)
spec.loader.exec_module(na)


def evaluated_positions(obj):
    bpy.context.view_layer.update()
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    try:
        return [v.co.copy() for v in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()


def check_positions(actual, source, affine):
    assert len(actual) == len(source), 'Unexpected topology change'
    error = max(((a - affine @ p).length for a, p in zip(actual, source)), default=0.0)
    assert error < 1e-4, f'Evaluated position error: {error}'
    return error


def run():
    bpy.ops.mesh.primitive_cube_add()
    ob = bpy.context.object
    base_mesh = ob.data
    original_coords = [v.co.copy() for v in base_mesh.vertices]
    ob.shape_key_add(name='Basis')
    key = ob.shape_key_add(name='Test Key')
    key.data[0].co.z += 0.3
    key.value = 0.6
    bevel = ob.modifiers.new('Test Bevel', 'BEVEL')
    bevel.width = 0.1
    sub = ob.modifiers.new('Test Subdivision', 'SUBSURF')
    sub.levels = 2
    array = ob.modifiers.new('Test Array', 'ARRAY')
    array.count = 2
    original_mods = [m.name for m in ob.modifiers]
    source = evaluated_positions(ob)
    A = Matrix(((1.3, .25, 0, .4), (.1, .9, .15, -.2), (0, 0, 1.1, .3), (0, 0, 0, 1)))
    B = Matrix(((1, 0, .2, 0), (0, 1.1, 0, .1), (.1, 0, .9, 0), (0, 0, 0, 1)))
    drag = na.AffineDrag(ob)
    transform = next(n for n in drag.group.nodes if n.bl_idname == 'GeometryNodeTransform')
    assert na.matrix_mode_active(transform), 'Transform Geometry did not enter Matrix mode'
    print('Matrix mode API:', 'menu socket' if transform.inputs.get('Mode') is not None else 'legacy property')
    drag.update(A)
    print('Initial post-stack error:', check_positions(evaluated_positions(ob), source, A))
    drag.finish(cancel=True)
    assert [m.name for m in ob.modifiers] == original_mods
    check_positions(evaluated_positions(ob), source, Matrix.Identity(4))
    drag = na.AffineDrag(ob)
    drag.update(A)
    drag.finish()
    saved = ob.modifiers[-1].node_group
    assert na.reusable_modifier(ob) == ob.modifiers[-1]
    drag = na.AffineDrag(ob)
    drag.update(B)
    drag.update(B)
    print('Repeated post-stack error:', check_positions(evaluated_positions(ob), source, B @ A))
    drag.finish(cancel=True)
    assert ob.modifiers[-1].node_group == saved
    check_positions(evaluated_positions(ob), source, A)
    drag = na.AffineDrag(ob)
    drag.update(B)
    drag.finish()
    check_positions(evaluated_positions(ob), source, B @ A)
    assert len(ob.modifiers) == len(original_mods) + 1
    assert [m.name for m in ob.modifiers][:-1] == original_mods
    assert ob.data == base_mesh
    assert all(v.co == p for v, p in zip(base_mesh.vertices, original_coords))
    assert abs(key.value - .6) < 1e-6 and abs(bevel.width - .1) < 1e-6 and sub.levels == 2
    print('PASS: post-stack geometry, shape keys, base mesh, existing modifiers, repeat and cancel')
    # Confirm with an upstream stack: never bake out of order.
    drag = na.AffineDrag(ob)
    drag.update(B)
    assert drag.finish(apply_on_confirm=True) is not None
    assert [m.name for m in ob.modifiers][:-1] == original_mods
    check_positions(evaluated_positions(ob), source, B @ B @ A)

    # Alt+D equivalent: two objects sharing a local mesh. Both apply modes
    # must retain the per-object stage and the exact same mesh datablock.
    bpy.ops.mesh.primitive_cube_add()
    ob = bpy.context.object
    base = ob.data
    base.normals_split_custom_set([(0, 0, 1)] * len(base.loops))
    other = ob.copy()
    bpy.context.collection.objects.link(other)
    coords = [v.co.copy() for v in base.vertices]
    uv = [item.uv.copy() for item in base.uv_layers.active.data]
    for mode, expected in [('AUTO', A), ('SAFE', B @ A), ('KEEP', A @ B @ A)]:
        drag = na.AffineDrag(ob)
        drag.update(B if mode == 'SAFE' else A)
        reason = drag.finish(commit_mode=mode)
        assert (reason is None) == (mode == 'KEEP')
        if reason is not None:
            assert 'shared mesh' in reason
        assert ob.data == base and other.data == base and base.users >= 2
        assert len(ob.modifiers) == 1 and not other.modifiers
        check_positions(evaluated_positions(ob), coords, expected)
        check_positions(evaluated_positions(other), coords, Matrix.Identity(4))
    saved = ob.modifiers[0].node_group
    drag = na.AffineDrag(ob)
    drag.update(B)
    drag.finish(cancel=True, commit_mode='AUTO')
    assert ob.modifiers[0].node_group == saved and ob.data == other.data
    # A subsequent Alt+D duplicates the modifier too; changing its matrix
    # must not mutate the existing object's node group or shared mesh.
    third = ob.copy()
    bpy.context.collection.objects.link(third)
    assert third.data == base and third.modifiers[0].node_group == saved
    drag = na.AffineDrag(third)
    drag.update(B)
    assert drag.finish(commit_mode='AUTO') is not None
    assert third.modifiers[0].node_group != saved
    check_positions(evaluated_positions(ob), coords, A @ B @ A)
    check_positions(evaluated_positions(third), coords, B @ A @ B @ A)
    # Base mesh edits remain linked across all three instances.
    base.vertices[0].co.x += .15
    base.update()
    edited = [v.co.copy() for v in base.vertices]
    check_positions(evaluated_positions(ob), edited, A @ B @ A)
    check_positions(evaluated_positions(other), edited, Matrix.Identity(4))
    check_positions(evaluated_positions(third), edited, B @ A @ B @ A)
    assert base.has_custom_normals
    assert all((u.uv - v).length < 1e-6 for u, v in zip(base.uv_layers.active.data, uv))
    print('PASS: linked duplicates, all commit modes, repeat, cancellation and shared edits')

    # Single-user mesh still auto-bakes with custom normals and UVs.
    bpy.ops.mesh.primitive_cube_add()
    ob = bpy.context.object
    base = ob.data
    base.normals_split_custom_set([(0, 0, 1)] * len(base.loops))
    original_normals = [Vector(n.vector) for n in base.corner_normals]
    coords = [v.co.copy() for v in base.vertices]
    uv = [item.uv.copy() for item in base.uv_layers.active.data]
    drag = na.AffineDrag(ob)
    drag.update(A)
    assert drag.finish(commit_mode='AUTO') is None
    assert not ob.modifiers
    check_positions(evaluated_positions(ob), coords, A)
    assert ob.data.has_custom_normals
    normal_matrix = A.to_3x3().inverted().transposed()
    expected_normals = [(normal_matrix @ n).normalized() for n in original_normals]
    assert len(ob.data.corner_normals) == len(expected_normals)
    for normal, expected in zip(ob.data.corner_normals, expected_normals):
        assert Vector(normal.vector).dot(expected) > 0.999, 'Custom normal direction changed unexpectedly'
    assert all((u.uv - v).length < 1e-6 for u, v in zip(ob.data.uv_layers.active.data, uv))
    current = ob.data
    drag = na.AffineDrag(ob)
    drag.update(B)
    drag.finish(cancel=True, commit_mode='AUTO')
    assert not ob.modifiers and ob.data == current
    check_positions(evaluated_positions(ob), coords, A)
    print('PASS: single-user mesh baking, custom normals, UVs and cancellation')

    # Auto Apply with upstream modifiers: apply only our matrix, not user modifiers.
    bpy.ops.mesh.primitive_cube_add()
    ob = bpy.context.object
    base = ob.data
    coords = [v.co.copy() for v in base.vertices]
    sub = ob.modifiers.new('Keep Subdivision', 'SUBSURF')
    sub.levels = 2
    bevel = ob.modifiers.new('Keep Bevel', 'BEVEL')
    bevel.width = .05
    drag = na.AffineDrag(ob)
    drag.update(A)
    assert drag.finish(commit_mode='AUTO') is None
    assert list(ob.modifiers) == [sub, bevel]
    assert sub.levels == 2 and abs(bevel.width - .05) < 1e-6
    check_positions([v.co for v in ob.data.vertices], coords, A)
    print('PASS: Auto Apply preserves upstream modifier objects and settings')
    drag = na.AffineDrag(ob)
    drag.update(B)
    assert drag.finish(commit_mode='SAFE') is not None
    assert len(ob.modifiers) == 3
    drag = na.AffineDrag(ob)
    drag.update(B)
    assert drag.finish(commit_mode='KEEP') is None
    assert len(ob.modifiers) == 3
    assert na.reusable_modifier(ob) == ob.modifiers[-1]
    print('PASS: Safe Apply and Keep Modifier preserve final stage')




    # Pinned tail: Blender inserts ordinary modifiers before the pinned stage.
    # Use identity Geometry Nodes groups to isolate stack ordering from geometry.
    bpy.ops.mesh.primitive_cube_add()
    ob = bpy.context.object
    base_coords = [v.co.copy() for v in ob.data.vertices]
    sub = ob.modifiers.new('Pinned test subdivision', 'SUBSURF')
    sub.levels = 1
    sub.subdivision_type = 'SIMPLE'
    pinned = []
    for name in ('Pinned shading stage A', 'Pinned shading stage B'):
        tail = ob.modifiers.new(name, 'NODES')
        group = bpy.data.node_groups.new(name, 'GeometryNodeTree')
        group.interface.new_socket(name='Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
        group.interface.new_socket(name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
        inp = group.nodes.new('NodeGroupInput')
        out = group.nodes.new('NodeGroupOutput')
        group.links.new(inp.outputs['Geometry'], out.inputs['Geometry'])
        tail.node_group = group
        tail.use_pin_to_last = True
        pinned.append(tail)
    original = list(ob.modifiers)
    pinned = [m for m in original if m.use_pin_to_last]
    source = evaluated_positions(ob)
    drag = na.AffineDrag(ob)
    assert list(ob.modifiers) == [sub, drag.mod, *pinned]
    drag.update(A)
    check_positions(evaluated_positions(ob), source, A)
    drag.finish(cancel=True)
    assert list(ob.modifiers) == original
    assert all(m.use_pin_to_last for m in pinned)
    drag = na.AffineDrag(ob)
    drag.update(A)
    generated = drag.mod
    drag.finish(commit_mode='KEEP')
    assert na.reusable_modifier(ob) == generated
    drag = na.AffineDrag(ob)
    assert drag.mod == generated
    drag.update(B)
    check_positions(evaluated_positions(ob), source, B @ A)
    assert drag.finish(commit_mode='SAFE') is not None
    assert list(ob.modifiers) == [sub, generated, *pinned]
    drag = na.AffineDrag(ob)
    drag.update(Matrix.Identity(4))
    assert drag.finish(commit_mode='AUTO') is None
    assert list(ob.modifiers) == original
    assert all(m.use_pin_to_last for m in pinned)
    check_positions([v.co for v in ob.data.vertices], base_coords, B @ A)
    print('PASS: pinned suffix insertion, reuse, cancellation, Safe Apply and Auto Apply')


if __name__ == '__main__':
    run()
