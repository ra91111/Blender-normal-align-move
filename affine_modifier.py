# SPDX-License-Identifier: GPL-3.0-or-later
"""Affine geometry transform before the pinned tail, with a reversible drag transaction."""
import math
import bpy
from mathutils import Matrix, Vector

NAME = 'Normal Align Transform'
MARKER = '_normal_align_affine_v1'
MATRIX_NODE = 'Normal Align Matrix'


def matrix_socket(node, row, col):
    return node.inputs[f'Column {col + 1} Row {row + 1}']


def read_matrix(group):
    node = group.nodes[MATRIX_NODE]
    return Matrix(tuple(tuple(matrix_socket(node, r, c).default_value
                              for c in range(4)) for r in range(4)))


def write_matrix(group, matrix):
    if not all(math.isfinite(matrix[r][c]) for r in range(4) for c in range(4)):
        raise ValueError("Non-finite Normal Align matrix")
    node = group.nodes[MATRIX_NODE]
    for r in range(4):
        for c in range(4):
            matrix_socket(node, r, c).default_value = matrix[r][c]
    group.update_tag()


def matrix_mode_active(node):
    """Handle both the legacy RNA enum and the newer built-in menu socket."""
    menu = node.inputs.get('Mode')
    if menu is not None:
        return not menu.is_linked and str(menu.default_value).upper() == 'MATRIX'
    return getattr(node, 'mode', None) == 'MATRIX'


def set_matrix_mode(node):
    """Blender moved Transform Geometry mode to a menu input in newer releases."""
    menu = node.inputs.get('Mode')
    if menu is not None:
        # Built-in menu sockets can expose the display name rather than the
        # legacy RNA identifier. Check the actual selected value after setting.
        for value in ('Matrix', 'MATRIX'):
            try:
                menu.default_value = value
                if matrix_mode_active(node):
                    return
            except (TypeError, ValueError, AttributeError, RuntimeError):
                continue
    elif hasattr(node, 'mode'):
        node.mode = 'MATRIX'
        if matrix_mode_active(node):
            return
    raise RuntimeError('Transform Geometry Matrix mode is unavailable in this Blender build')


def new_group():
    group = bpy.data.node_groups.new(NAME, 'GeometryNodeTree')
    try:
        group.interface.new_socket(name='Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
        group.interface.new_socket(name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
        source = group.nodes.new('NodeGroupInput')
        matrix = group.nodes.new('FunctionNodeCombineMatrix')
        matrix.name = MATRIX_NODE
        transform = group.nodes.new('GeometryNodeTransform')
        set_matrix_mode(transform)
        output = group.nodes.new('NodeGroupOutput')
        source.location = (-400, 180)
        matrix.location = (-400, -20)
        transform.location = (0, 180)
        output.location = (220, 180)
        group.links.new(source.outputs['Geometry'], transform.inputs['Geometry'])
        group.links.new(matrix.outputs['Matrix'], transform.inputs['Transform'])
        group.links.new(transform.outputs['Geometry'], output.inputs['Geometry'])
        group[MARKER] = True
        write_matrix(group, Matrix.Identity(4))
        return group
    except Exception:
        bpy.data.node_groups.remove(group)
        raise


def last_unpinned_modifier(obj):
    """Return the final ordinary stack stage, ahead of the pinned suffix.

    Blender inserts new modifiers before the contiguous Pin to Last tail.
    Never unpin, move or remove user modifiers to claim the last slot.
    """
    for mod in reversed(list(obj.modifiers)):
        if not getattr(mod, 'use_pin_to_last', False):
            return mod
    return None


def reusable_modifier(obj):
    """Only merge with an enabled, unedited generated graph at our stack slot."""
    mod = last_unpinned_modifier(obj)
    if mod is None:
        return None
    if mod.type != 'NODES' or not mod.show_viewport or not mod.show_render:
        return None
    group = mod.node_group
    if group is None or not group.get(MARKER) or group.animation_data is not None:
        return None
    if len(group.nodes) != 4 or len(group.links) != 3:
        return None
    try:
        node = group.nodes[MATRIX_NODE]
        if node.bl_idname != 'FunctionNodeCombineMatrix' or any(s.is_linked for s in node.inputs):
            return None
        expected = {('NodeGroupInput', 'Geometry', 'GeometryNodeTransform', 'Geometry'),
                    ('FunctionNodeCombineMatrix', 'Matrix', 'GeometryNodeTransform', 'Transform'),
                    ('GeometryNodeTransform', 'Geometry', 'NodeGroupOutput', 'Geometry')}
        actual = {(l.from_node.bl_idname, l.from_socket.name, l.to_node.bl_idname, l.to_socket.name)
                  for l in group.links if l.is_valid and not l.is_muted}
        if actual != expected or any(n.mute for n in group.nodes):
            return None
        if not matrix_mode_active(next(n for n in group.nodes if n.bl_idname == 'GeometryNodeTransform')):
            return None
        read_matrix(group)
    except (KeyError, AttributeError, ValueError, StopIteration):
        return None
    return mod


def bake_block_reason(obj, mod, allow_upstream=False):
    """Auto Apply allows upstream reevaluation; Safe Apply does not."""
    if obj.type != 'MESH' or not getattr(obj, 'is_editable', True):
        return 'mesh is not editable'
    if last_unpinned_modifier(obj) != mod:
        return 'Normal Align Transform is no longer immediately before the pinned modifier tail'
    if not allow_upstream and len(obj.modifiers) != 1:
        return 'existing modifiers need the final transform'
    if obj.data.shape_keys is not None:
        return 'shape keys need the final transform'
    if obj.data.library is not None or not getattr(obj.data, 'is_editable', True):
        return 'linked mesh data'
    # Alt+D duplicates share a local Mesh datablock (library can be None).
    # Baking to a private copy would silently break that link. Retain the
    # per-object affine modifier instead. Ignore a fake user, which is not
    # another actual mesh consumer; otherwise be conservative.
    if obj.data.users - int(bool(obj.data.use_fake_user)) > 1:
        return 'shared mesh data (linked duplicates preserved)'
    if obj.data.is_editmode:
        return 'mesh is in Edit Mode'
    return None


def bake_mesh_affine(obj, mod, matrix, allow_upstream=False):
    """Apply only our affine stage, with a transactional private mesh copy.

    This bakes only our matrix into the base mesh. Upstream modifiers may
    reevaluate differently when allow_upstream is enabled. It
    keeps UVs, topology and custom split normals on the original mesh layout.
    No nested bpy.ops undo step or mutation of shared mesh users.
    Shared mesh data is never replaced; the modifier remains per object.
    Return a reason on failure, leaving the live modifier in place.
    """
    reason = bake_block_reason(obj, mod, allow_upstream=allow_upstream)
    if reason:
        return reason
    source = obj.data
    copy = None
    try:
        linear = matrix.to_3x3()
        if linear.determinant() <= 0.0:
            return 'non-positive affine determinant'
        normals = None
        if source.has_custom_normals:
            nm = linear.inverted().transposed()
            normals = [(nm @ Vector(n.vector)).normalized() for n in source.corner_normals]
            if len(normals) != len(source.loops):
                return 'custom corner normals are unavailable'
        copy = source.copy()
        copy.transform(matrix, shape_keys=False)
        copy.update()
        if normals is not None:
            copy.normals_split_custom_set(normals)
            copy.update()
        # Only commit after all deformation and normal work succeeds.
        obj.data = copy
        try:
            obj.modifiers.remove(mod)
        except Exception:
            obj.data = source
            raise
    except Exception as exc:
        if copy is not None and copy.users == 0:
            bpy.data.meshes.remove(copy)
        return 'mesh bake failed: ' + str(exc)
    # The old mesh may belong to other objects or be intentionally kept.
    # Cleanup is best effort, and must never invalidate a successful commit.
    if source.users == 0 and not source.use_fake_user and source.asset_data is None:
        try:
            name = source.name
            bpy.data.meshes.remove(source)
            copy.name = name
        except (RuntimeError, ReferenceError):
            pass
    return None


class AffineDrag:
    def __init__(self, obj):
        self.obj = obj
        self.closed = False
        self.mod = reusable_modifier(obj)
        self.old_group = self.mod.node_group if self.mod is not None else None
        self.base = read_matrix(self.old_group) if self.old_group is not None else Matrix.Identity(4)
        self.group = new_group()
        try:
            if self.mod is None:
                self.mod = obj.modifiers.new(NAME, 'NODES')
            if last_unpinned_modifier(obj) != self.mod:
                raise RuntimeError('Cannot place Normal Align before the pinned modifier tail')
            self.mod.node_group = self.group
        except Exception:
            self.finish(cancel=True)
            raise

    def update(self, local_affine):
        write_matrix(self.group, local_affine @ self.base)
        self.obj.update_tag(refresh={'DATA'})

    def finish(self, cancel=False, apply_on_confirm=False, commit_mode=None):
        # Keep the older test/helper API compatible. Explicit mode wins.
        if commit_mode is None:
            commit_mode = 'SAFE' if apply_on_confirm else 'KEEP'
        if commit_mode not in {'AUTO', 'SAFE', 'KEEP'}:
            raise ValueError('Unknown Normal Align scale commit mode')
        if self.closed:
            return None
        retained_reason = None
        if cancel:
            if self.mod is not None:
                if self.old_group is None:
                    self.obj.modifiers.remove(self.mod)
                else:
                    self.mod.node_group = self.old_group
        elif commit_mode != 'KEEP':
            retained_reason = bake_mesh_affine(
                self.obj, self.mod, read_matrix(self.group),
                allow_upstream=commit_mode == 'AUTO')
        # Remove generated node groups only when no object uses them.
        if self.group.users == 0 and not self.group.use_fake_user:
            bpy.data.node_groups.remove(self.group)
        if not cancel and self.old_group is not None and self.old_group.users == 0 and not self.old_group.use_fake_user:
            bpy.data.node_groups.remove(self.old_group)
        self.obj.update_tag(refresh={'DATA'})
        self.closed = True
        return retained_reason
