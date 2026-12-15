# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
import bmesh
from mathutils.bvhtree import BVHTree
from mathutils.geometry import tessellate_polygon
import math
try:
    import numpy as np
except ImportError:
    np = None
from time import perf_counter
import gpu
from gpu_extras.batch import batch_for_shader
from pathlib import Path
from mathutils import Vector, Quaternion, Matrix
from bpy_extras import view3d_utils
from bpy.props import EnumProperty, FloatProperty, BoolProperty, BoolVectorProperty, FloatVectorProperty, StringProperty, IntProperty

from .affine_modifier import AffineDrag
from .preview_resources import VisibilitySnapshot, restore_visibility, acquire_matcap, release_matcap, clear_matcaps
from .performance import DisplayCache, RepeatSnapCache, evaluated_ray_candidate, ray_intersects_bounds

ADDON_VERSION = "2.0.90"
# Developer-only navigation diagnostics, disabled in public builds.
_PROFILE_IDLE = False


def hide_source_for_preview(context):
    """Explicit hide wins; only Adaptive style may switch to overlay."""
    scene = context.scene
    style = scene.normal_align_edit_preview_style
    if style == 'SHADED':
        return True
    if style != 'ADAPTIVE':
        return False
    total = sum(len(bmesh.from_edit_mesh(ob.data).verts)
                for ob in context.objects_in_mode_unique_data if ob.type == 'MESH')
    return total < scene.normal_align_hide_limit


def linked_grab_scope(scene):
    """Fast Transform defaults to Connected; Components remains available.

    AUTO is retained as a legacy saved-scene enum value and resolves to
    Components, independently of Transform Only.
    """
    if not scene.normal_align_component_mode:
        return scene.normal_align_edit_scope == 'SMART'
    scope = scene.normal_align_fast_scope
    return scope == 'LINKED'


def use_fast_components(scene):
    return scene.normal_align_component_mode and not linked_grab_scope(scene)


def linked_step_mode(scene):
    return scene.normal_align_component_mode and scene.normal_align_component_step


def linked_increment(scene, ctrl):
    return not ctrl if linked_step_mode(scene) else bool(ctrl)



def surface_frame(normal, rotation):
    z = Vector(normal).normalized()
    basis = rotation.to_matrix()
    # Prefer the object's X direction, unless the face is nearly X-facing.
    x = basis.col[0] - z * basis.col[0].dot(z)
    if x.length < 0.1:
        x = basis.col[1] - z * basis.col[1].dot(z)
    x.normalize()
    return Matrix((x, z.cross(x).normalized(), z)).transposed()


def axis_surface_rotation(original, target_rotation, normal, axis, source_normal, oppose):
    # Align an existing signed local axis, never rewrite the mesh or origin.
    source_basis = original.to_quaternion().normalized().to_matrix()
    target_basis = Quaternion(target_rotation).normalized().to_matrix()
    if axis == 'AUTO':
        dots = [source_basis.col[i].dot(source_normal) for i in range(3)]
        index = max(range(3), key=lambda i: abs(dots[i]))
        sign = 1 if dots[index] >= 0 else -1
    else:
        index = 'XYZ'.index(axis[-1])
        sign = -1 if axis[0] == '-' else 1
    desired = Vector(normal).normalized() * sign * (-1 if oppose else 1)
    # Choose the target tangent most parallel to the corresponding target axis.
    # Project onto the tangent plane, preserving the target's heading.
    j = (index + 1) % 3
    k = (index + 2) % 3
    tangent = target_basis.col[j] - desired * target_basis.col[j].dot(desired)
    if tangent.length < 1e-6:
        tangent = target_basis.col[k].cross(desired)
    tangent.normalize()
    cols = [None, None, None]
    cols[index] = desired
    cols[j] = tangent
    cols[k] = desired.cross(tangent).normalized()
    desired_basis = Matrix(cols).transposed()
    return (desired_basis @ source_basis.transposed()).to_quaternion().normalized()


def projected_world_axis(normal, axis):
    normal = Vector(normal).normalized()
    index = 'XYZ'.index(axis[-1])
    sign = -1 if axis[0] == '-' else 1
    ref = Vector((0.0, 0.0, 0.0))
    ref[index] = sign
    tangent = ref - normal * ref.dot(normal)
    if tangent.length < 1e-6:
        for fallback in (Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))):
            tangent = fallback - normal * fallback.dot(normal)
            if tangent.length >= 1e-6:
                break
    if tangent.length < 1e-6:
        tangent = normal.orthogonal()
    return tangent.normalized()


def world_surface_rotation(original, normal, local_axis, world_axis):
    source_basis = original.to_quaternion().normalized().to_matrix()
    index = 'XYZ'.index(local_axis[-1])
    sign = -1 if local_axis[0] == '-' else 1
    desired = Vector(normal).normalized() * sign
    tangent = projected_world_axis(desired, world_axis)
    j = (index + 1) % 3
    k = (index + 2) % 3
    cols = [None, None, None]
    cols[index] = desired
    cols[j] = tangent
    cols[k] = desired.cross(tangent).normalized()
    desired_basis = Matrix(cols).transposed()
    return (desired_basis @ source_basis.transposed()).to_quaternion().normalized()


def stable_axis_matrix(axis):
    z = Vector(axis).normalized()
    helper = Vector((0.0, 1.0, 0.0)) if abs(z.y) < 0.95 else Vector((1.0, 0.0, 0.0))
    x = helper.cross(z)
    if x.length < 1e-8:
        helper = Vector((0.0, 0.0, 1.0))
        x = helper.cross(z)
    x.normalize()
    y = z.cross(x).normalized()
    return Matrix((x, y, z)).transposed()


def ray_plane_hit(point, normal, origin, direction):
    normal = Vector(normal).normalized()
    denom = normal.dot(direction)
    if abs(denom) < 0.035:
        return None
    distance = normal.dot(Vector(point) - origin) / denom
    return origin + direction * distance


UP_AXIS_ITEMS = [(sign + axis, sign + axis, 'Existing signed local axis pointing away from the target surface') for axis in 'XYZ' for sign in ('+', '-')]
WORLD_AXIS_ITEMS = [(sign + axis, sign + axis, 'Preferred signed world axis projected onto the target surface') for axis in 'XYZ' for sign in ('+', '-')]

GRAB_ITEMS = [('SURFACE', 'Surface Point', 'Grab the exact clicked point using the selected normal mode'), ('VERTEX', 'Vertex', 'Grab the nearest vertex of the clicked face and use its averaged normal'), ('ORIGIN', 'Object Origin', 'Use the existing object origin as the contact point without changing it'), ('FACE', 'Face', 'Place the grabbed face center on the target with opposing geometric normals, independent of the object origin'), ('BOUNDS', 'Bounding Box', 'Grab an evaluated bounding-box face and snap its support to the target plane')]

TARGET_ITEMS = [
    ('FACE', 'Face', 'Snap to the surface using its geometric normal'),
    ('SMOOTH', 'Smooth', 'Snap to the surface using an interpolated normal'),
    ('VERTEX', 'Vertex', 'Snap to the nearest vertex of the hit face'),
    ('EDGE', 'Edge', 'Snap to the nearest point on a boundary edge of the hit face'),
    ('EDGE_MIDPOINT', 'Edge Midpoint', 'Snap to the midpoint of the nearest boundary edge'),
    ('FACE_CENTER', 'Face Center', 'Snap to the median center of the hit face'),
]


def segment_point(point, a, b):
    delta = b-a
    t = max(0.0, min(1.0, (point-a).dot(delta)/delta.length_squared)) if delta.length_squared > 1e-20 else 0.0
    return a + delta*t


def screen_edge_point(region, rv, xy, a, b, sa, sb, midpoint=False):
    if midpoint:
        world = (a+b)*.5
        return world, view3d_utils.location_3d_to_region_2d(region,rv,world)
    if sa is None or sb is None:
        return None, None
    sp = segment_point(xy,sa,sb)
    o = view3d_utils.region_2d_to_origin_3d(region,rv,sp)
    direction = view3d_utils.region_2d_to_vector_3d(region,rv,sp)
    delta = b-a
    perp = delta-direction*delta.dot(direction)
    t = max(0.0,min(1.0,(o-a).dot(perp)/perp.length_squared)) if perp.length_squared > 1e-20 else .5
    world = a+delta*t
    return world, view3d_utils.location_3d_to_region_2d(region,rv,world)


def screen_boundary(region, rv, xy, coords, midpoint=False):
    projections = [view3d_utils.location_3d_to_region_2d(region,rv,v) for v in coords]
    best = None
    for i,a in enumerate(coords):
        j = (i+1)%len(coords); b = coords[j]
        if (b-a).length_squared < 1e-20: continue
        point, sp = screen_edge_point(region,rv,xy,a,b,projections[i],projections[j],midpoint)
        if sp is None: continue
        d = (sp-xy).length_squared
        if best is None or d < best[0]: best = (d,point,b-a)
    return None if best is None else best[1:]


def nearest_boundary(point, coords, midpoint=False):
    edges = [(a,b) for a,b in zip(coords, coords[1:]+coords[:1]) if (b-a).length_squared > 1e-20]
    if not edges:
        return point.copy(), None
    a,b = min(edges, key=lambda ab: (segment_point(point,*ab)-point).length_squared)
    return ((a+b)*.5 if midpoint else segment_point(point,a,b)), b-a


AXIS_ITEMS = [('AUTO', 'Auto (Exact Picked Normal)', 'Align the exact picked normal and face heading; no axis approximation')] + [(sign + axis, sign + axis, 'Align this signed original local axis') for axis in 'XYZ' for sign in ('+', '-')]


EDIT_ALIGNMENT_ITEMS = [
    ('PIVOT', 'Pivot + Grabbed Element', 'Snap the grabbed element or selection pivot and align its normal with the shortest rotation'),
    ('SURFACE', 'Surface + Face Edges', 'Align the selection normal and surface heading'),
    ('AXIS', 'Local Axis to Surface', 'Align a chosen object-local axis by rotating selected geometry only'),
    ('UPRIGHT', 'Local Up to Surface', 'Align the chosen local up axis outward to the surface'),
    ('WORLD', 'World Axis to Surface', 'Align the chosen local up axis and projected world heading'),
    ('LOCAL', 'Match Target XYZ', 'Rotate selected geometry to match the target object axes'),
    ('POSITION', 'Position Only', 'Snap to the target without changing rotation'),
]


from . import component, slide

def edge_frame(normal, tangent):
    z = Vector(normal).normalized()
    x = Vector(tangent) - z * Vector(tangent).dot(z)
    if x.length < 1e-8:
        x = z.orthogonal()
    x.normalize()
    return Matrix((x, z.cross(x).normalized(), z)).transposed()


def face_heading(obj, deps, mat, index, normal):
    # Use evaluated polygon boundary edges, not triangulation diagonals.
    ev = obj.evaluated_get(deps)
    mesh = ev.data
    try:
        fallback = surface_frame(normal, mat.to_quaternion()).col[0].copy()
        if not 0 <= index < len(mesh.polygons):
            return fallback
        ids = list(mesh.polygons[index].vertices)
        candidates = []
        for a, b in zip(ids, ids[1:] + ids[:1]):
            edge = mat.to_3x3() @ (mesh.vertices[b].co - mesh.vertices[a].co)
            edge -= normal * edge.dot(normal)
            if edge.length > 1e-8:
                candidates.append((edge.length, edge.normalized()))
        if not candidates:
            return fallback
        longest = max(length for length, _ in candidates)
        # Prefer the principal boundary direction; local axes resolve square ties.
        edge = max((v for length, v in candidates if length >= longest * 0.999),
                   key=lambda v: abs(v.dot(fallback)))
        if edge.dot(fallback) < 0:
            edge.negate()
        return edge
    finally:
        pass


def drag_press(event):
    # CLICK_DRAG is dispatched after the cursor has crossed the drag threshold.
    if event.type == 'LEFTMOUSE' and event.value == 'CLICK_DRAG':
        return (event.mouse_prev_press_x, event.mouse_prev_press_y)
    return (event.mouse_x, event.mouse_y)


def pick(context, event, mode, exclude=None, source=None, region=None, rv=None, window_xy=None, fallback_on_miss=False, with_depth=False, edge_screen=False, edge_query_xy=None, vertex_query_xy=None, external_only=False, candidate_cache=None, normal_mode=None):
    region = region or context.region
    rv = rv or context.region_data
    wx, wy = window_xy if window_xy is not None else (event.mouse_x, event.mouse_y)
    xy = (wx-region.x, wy-region.y)
    origin = view3d_utils.region_2d_to_origin_3d(region,rv,xy)
    direction = view3d_utils.region_2d_to_vector_3d(region,rv,xy)
    deps = context.evaluated_depsgraph_get()
    hit, p, normal, index, obj, mat = False, None, None, -1, None, None
    if source is None and not external_only:
        hit, p, normal, index, obj, mat = context.scene.ray_cast(deps,origin,direction)
    excluded = exclude if isinstance(exclude, set) else ({exclude} if exclude is not None else set())
    if external_only or source is not None or (excluded and ((not hit and fallback_on_miss) or (hit and (obj in excluded or obj.original in excluded or obj.type != 'MESH' or not obj.visible_get())))):
        # Cast against other evaluated meshes directly, so the moving source
        # cannot occlude the target during the drag.
        nearest = float('inf')
        hit = False
        candidate_cache = {} if candidate_cache is None else candidate_cache
        for candidate in ([source] if source is not None else context.visible_objects):
            if candidate in excluded or candidate.type != 'MESH' or not candidate.visible_get(): continue
            ev, cm, inv, bounds = evaluated_ray_candidate(candidate, deps, candidate_cache)
            local_origin = inv @ origin
            local_direction = (inv.to_3x3() @ direction).normalized()
            if not ray_intersects_bounds(local_origin, local_direction, bounds):
                continue
            ok, lp, ln, idx = ev.ray_cast(local_origin, local_direction)
            if not ok: continue
            wp = cm @ lp
            dist = (wp-origin).dot(direction)
            if 0 <= dist < nearest:
                nearest = dist
                hit, p, normal, index, obj, mat = True, wp, (inv.to_3x3().transposed() @ ln).normalized(), idx, candidate, cm
    if not hit or obj.type != 'MESH': return None
    hit_depth = (p-origin).dot(direction)
    tangent = None
    if mode != 'FACE':
        evaluated = obj.evaluated_get(deps)
        mesh = evaluated.data
        try:
            if 0 <= index < len(mesh.polygons):
                poly = mesh.polygons[index]
                local = mat.inverted_safe() @ p
                if mode in {'EDGE', 'EDGE_MIDPOINT'}:
                    coords = [mat @ mesh.vertices[i].co for i in poly.vertices]
                    projected = screen_boundary(region,rv,Vector(xy) if edge_query_xy is None else edge_query_xy,coords,mode == 'EDGE_MIDPOINT') if edge_screen else None
                    p, tangent = projected if projected is not None else nearest_boundary(p, coords, mode == 'EDGE_MIDPOINT')
                    n = poly.normal.copy()
                elif mode == 'FACE_CENTER':
                    p = mat @ poly.center
                    n = poly.normal.copy()
                elif mode == 'VERTEX':
                    def screen_distance(v):
                        projected = view3d_utils.location_3d_to_region_2d(region, rv, mat @ v.co)
                        return (projected - (Vector(xy) if vertex_query_xy is None else Vector(vertex_query_xy))).length_squared if projected is not None else float('inf')
                    v = min((mesh.vertices[i] for i in poly.vertices), key=screen_distance)
                    p = mat @ v.co
                    n = poly.normal.copy() if normal_mode == 'FACE' else v.normal.copy()
                else:
                    mesh.calc_loop_triangles()
                    n = poly.normal.copy()
                    best = -float('inf')
                    for tri in mesh.loop_triangles:
                        if tri.polygon_index != index: continue
                        a,b,c = [mesh.vertices[i].co for i in tri.vertices]
                        e0,e1,d = b-a,c-a,local-a
                        aa,ab,bb = e0.dot(e0),e0.dot(e1),e1.dot(e1)
                        den = aa*bb-ab*ab
                        if abs(den)<1e-20: continue
                        v=(bb*d.dot(e0)-ab*d.dot(e1))/den
                        w=(aa*d.dot(e1)-ab*d.dot(e0))/den
                        u=1-v-w
                        if min(u,v,w)>best:
                            best=min(u,v,w)
                            ns=[mesh.corner_normals[i].vector for i in tri.loops]
                            n=ns[0]*u+ns[1]*v+ns[2]*w
                transformed = mat.to_3x3().inverted_safe().transposed() @ n
                if transformed.length>1e-8: normal=transformed.normalized()
            elif mode == 'FACE_CENTER' and source is not None:
                return None
        finally: pass
    normal = normal.normalized()
    result = (obj, p.copy(), normal, tangent if tangent is not None else face_heading(obj, deps, mat, index, normal))
    return result + (hit_depth,) if with_depth else result


def object_vertex_snap_active(ts, ctrl=False):
    """Use native magnet/invert modifier without changing saved snap settings."""
    return 'VERTEX' in active_geometry_snap_modes(ts, ctrl)


def pick_object_vertex(context, event, exclude, region, rv, normal_mode=None, *, source=None, window_xy=None):
    """Bounded screen-space search around the cursor, using evaluated mesh rays.

    Search only hit polygon vertices. Never scan all vertices in a dense object.
    A vertex just outside the silhouette can be found with the neighboring rays.
    """
    wx, wy = window_xy if window_xy is not None else (event.mouse_x, event.mouse_y)
    xy = Vector((wx-region.x, wy-region.y))
    radius = 14.0 * max(1.0, context.preferences.system.ui_scale)
    best = None
    candidate_cache = {}
    # Center ray first: typical interior hits avoid extra probes entirely.
    for dx,dy in ((0,0),(-1,0),(1,0),(0,-1),(0,1),(-.7,-.7),(-.7,.7),(.7,-.7),(.7,.7)):
        px,py = wx+dx*radius*.75, wy+dy*radius*.75
        if not (region.x <= px < region.x+region.width and region.y <= py < region.y+region.height):
            continue
        hit = pick(context,event,'VERTEX',exclude=exclude,source=source,region=region,rv=rv,
                   window_xy=(px,py),with_depth=True,vertex_query_xy=xy,candidate_cache=candidate_cache,
                   fallback_on_miss=True,normal_mode=normal_mode)
        if hit is None: continue
        screen = view3d_utils.location_3d_to_region_2d(region,rv,hit[1])
        if screen is None: continue
        dist = (screen-xy).length_squared
        if dist > radius*radius: continue
        score = (dist,hit[4])
        if best is None or score < best[0]: best = (score,hit[:4])
        # An almost exact center hit is already good enough.
        if dist <= 4.0: break
    return None if best is None else best[1]


def pick_object_grab(context, event, obj, grab, mode, region, rv, window_xy=None):
    """Resolve a source contact once at the original press, not during the drag.

    Automatic vertex contact retains the supporting geometric face frame and
    all face-placement settings. Source picking is independent of target snap.
    """
    if grab == 'FACE' and context.scene.normal_align_object_auto_vertex_grab:
        hit = pick_object_vertex(context, event, None, region, rv, 'FACE',
                                 source=obj, window_xy=window_xy)
        if hit is not None:
            return hit, True
    hit = pick(context, event,
               'FACE_CENTER' if grab == 'FACE' else 'VERTEX' if grab == 'VERTEX' else 'FACE',
               source=obj, region=region, rv=rv, window_xy=window_xy, normal_mode=mode)
    if grab == 'BOUNDS' and hit is not None:
        hit = bounding_box_grab(context, event, obj, hit, region, rv, window_xy)
    return hit, False


_preview_overlay = None
_edit_previews = {}
_preview_surface_shaders = {}


def normal_align_preferences(context):
    addon = context.preferences.addons.get(__package__ or __name__)
    return addon.preferences if addon is not None else None


def gizmo_size_factor(context):
    prefs = normal_align_preferences(context)
    if context.mode == 'OBJECT':
        return getattr(prefs, 'object_gizmo_size', 100) / 100.0
    return getattr(prefs, 'gizmo_size', 100) / 100.0


def gizmo_thickness(context):
    prefs = normal_align_preferences(context)
    prop = 'object_gizmo_thickness' if context.mode == 'OBJECT' else 'gizmo_thickness'
    return float(getattr(prefs, prop, 1.0))


def draw_gizmo_size(layout, context):
    prefs = normal_align_preferences(context)
    if prefs is not None:
        prop = 'object_gizmo_size' if context.mode == 'OBJECT' else 'gizmo_size'
        layout.prop(prefs, prop, text='Gizmo Size', slider=True)
        prop = 'object_gizmo_thickness' if context.mode == 'OBJECT' else 'gizmo_thickness'
        layout.prop(prefs, prop, text='Gizmo Thickness', slider=True)


def normal_align_tool_active(context, mode):
    """Only the Normal Align workspace tool owns its custom handles."""
    area = getattr(context, 'area', None)
    workspace = getattr(context, 'workspace', None)
    if area is None or area.type != 'VIEW_3D' or workspace is None:
        return False
    if context.mode != mode:
        return False
    tool = workspace.tools.from_space_view3d_mode(mode, create=False)
    expected = 'normal_align.drag_tool' if mode == 'OBJECT' else 'normal_align.edit_tool'
    return tool is not None and tool.idname == expected


def position_only_alignment(data):
    """Lock applies only to surface placement, not deliberate gizmo rotation."""
    return data.alignment == 'POSITION' or (bool(getattr(data, 'lock_rotation', False))
        and all(getattr(data, 'lock_rotation_axes', (True, True, True))))


def surface_twist_locked(data):
    """Z alone locks twist about the contact normal, not a fixed Euler angle."""
    return (bool(getattr(data, 'lock_rotation', False)) and
            tuple(getattr(data, 'lock_rotation_axes', (True, True, True))) == (False, False, True))


def normal_only_alignment_rotation(data, original, source_normal, source_tangent, target_normal, source_axis=None):
    """Shortest swing to the surface, preserving the original in-plane heading.

    Source axis presets keep their chosen signed local axis. Match Target XYZ
    deliberately reduces to normal alignment while surface twist is locked.
    No target tangent, edge heading, or Euler angle is used for this swing.
    """
    source = Vector(source_normal).normalized()
    target = Vector(target_normal).normalized()
    mode = data.alignment
    if mode in {'UPRIGHT', 'WORLD'} or (mode == 'AXIS' and data.normal_axis != 'AUTO'):
        axis = source_axis or (data.up_axis if mode in {'UPRIGHT', 'WORLD'} else data.normal_axis)
        unit = Vector(tuple((-1.0 if axis[0] == '-' else 1.0) if a == axis[-1] else 0.0 for a in 'XYZ'))
        source = original.to_quaternion().normalized() @ unit
    if mode not in {'UPRIGHT', 'WORLD'} and data.flip:
        target = -target
    # At exactly 180 degrees there is no unique shortest rotation. Keep the
    # original source tangent fixed rather than arbitrarily spinning the prop.
    if source.dot(target) < 0 and source.cross(target).length_squared <= 1e-20:
        axis = Vector(source_tangent) - source * Vector(source_tangent).dot(source)
        if axis.length_squared <= 1e-20:
            axis = source.orthogonal()
        return Quaternion(axis.normalized(), math.pi)
    return source.rotation_difference(target)


def constrain_alignment_rotation(data, rotation):
    """Filter the relative XYZ Euler rotation in the frozen drag-start gizmo frame.

    This is not a lock on the object's absolute Euler channels. Preserve the
    exact original quaternion when no axes are locked.
    """
    axes = getattr(data, 'lock_rotation_axes', (True, True, True))
    if not getattr(data, 'lock_rotation', False) or not any(axes):
        return rotation
    if all(axes):
        return Quaternion()
    basis = Quaternion(data.rotation_lock_basis).normalized()
    local = basis.inverted() @ rotation @ basis
    angles = local.to_euler('XYZ')
    for i, locked in enumerate(axes):
        if locked:
            angles[i] = 0.0
    return (basis @ angles.to_quaternion() @ basis.inverted()).normalized()


def draw_rotation_lock(layout, data, lock_name='lock_rotation', axes_name='lock_rotation_axes'):
    row = layout.row(align=True)
    enabled = getattr(data, lock_name)
    row.prop(data, lock_name, text='Lock Rotation', icon='LOCKED' if enabled else 'UNLOCKED', toggle=True)
    if enabled:
        for i, axis in enumerate('XYZ'):
            row.prop(data, axes_name, index=i, text=axis, toggle=True)


def position_only_delta(anchor, point, normal, offset):
    n = Vector(normal)
    if n.length_squared > 1e-20:
        n.normalize()
    return Vector(point) + n * offset - Vector(anchor)


def draw_alignment_controls(layout, data, names=None, pivot_flip=None, box_grab=False):
    """One order and naming for toolbar popovers, sidebar and F9 redo."""
    names = names or {}
    def prop(name, label):
        layout.prop(data, names.get(name, name), text=label)
    mode = getattr(data, names.get('alignment', 'alignment'))
    prop('alignment', 'Alignment')
    lock_name = names.get('lock_rotation', 'lock_rotation')
    axes_name = names.get('lock_rotation_axes', 'lock_rotation_axes')
    draw_rotation_lock(layout, data, lock_name, axes_name)
    if mode == 'POSITION' or (getattr(data, lock_name) and all(getattr(data, axes_name))):
        prop('offset', 'Surface Offset')
        layout.label(text='Snap position; preserve rotation.')
        return
    twist_locked = (getattr(data, lock_name) and tuple(getattr(data, axes_name)) == (False, False, True))
    if twist_locked:
        layout.label(text='Z only: align normal, keep heading.')
    if mode == 'AXIS': prop('normal_axis', 'Source Normal Axis')
    if mode in {'UPRIGHT', 'WORLD'}: prop('up_axis', 'Up Axis')
    if mode == 'WORLD' and not twist_locked: prop('world_axis', 'World Heading Axis')
    if mode == 'SURFACE' and not twist_locked: prop('align_heading', 'Align Surface Heading')
    if mode not in {'UPRIGHT', 'WORLD'}:
        prop('flip', 'Oppose Normals (Alt+X)')
        if pivot_flip: layout.prop(data, pivot_flip, text='Oppose Pivot Normals')
    for name, label in (('twist','Twist'), ('offset','Surface Offset'),
                        ('pitch','Up / Down'), ('yaw','Left / Right'), ('axis_flip','Opposite Contact (X)')):
        if name != 'twist' or not twist_locked:
            prop(name, label)


def draw_alignment_redo(layout, op, source_label):
    layout.label(text='Source grab: ' + source_label)
    draw_alignment_controls(layout, op, box_grab=(getattr(op,'grab',None) == 'BOUNDS' or getattr(op,'redo_source_kind',None) == 'BOUNDS'))


_OBJECT_SETTINGS_MIGRATED = '_normal_align_shared_object_settings_v1'


def migrate_object_settings(scene):
    if not scene.is_editable or scene.get(_OBJECT_SETTINGS_MIGRATED, False):
        return
    # Preserve the settings from whichever bank was active in an older file.
    if scene.normal_align_v178_grab not in {'FACE', 'BOUNDS'}:
        for name in ('alignment','flip','pitch','yaw','twist','offset','axis_flip'):
            old = 'normal_align_v112_alignment' if name == 'alignment' else 'normal_align_v178_' + name
            if scene.is_property_set(old) and not scene.is_property_set('normal_align_object_face_' + name):
                setattr(scene, 'normal_align_object_face_' + name, getattr(scene, old))
    scene[_OBJECT_SETTINGS_MIGRATED] = True


@bpy.app.handlers.persistent
def migrate_object_settings_on_load(*_args):
    # Blender exposes _RestrictData during add-on enable/reload. Never assume
    # the scene collection exists, even if a callback is invoked unexpectedly.
    scenes = getattr(bpy.data, 'scenes', None)
    if scenes is None:
        return
    for scene in scenes:
        try:
            migrate_object_settings(scene)
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
            # Keep the migration marker unset on failure and let other scenes
            # migrate. A subsequent file load or enable can retry this scene.
            print('Normal Align: object settings migration failed:', exc)


def migrate_object_settings_after_enable():
    # One-shot main-thread callback, after Blender exits RestrictBlend.
    # Returning None removes the timer; no persistent polling or redraw loop.
    migrate_object_settings_on_load()
    return None


def cancel_object_settings_migration():
    timers = bpy.app.timers
    if timers.is_registered(migrate_object_settings_after_enable):
        timers.unregister(migrate_object_settings_after_enable)


def schedule_object_settings_migration():
    # Install cleanup first so even a partial registration can roll back.
    _registration_cleanup.append(cancel_object_settings_migration)
    timers = bpy.app.timers
    if not timers.is_registered(migrate_object_settings_after_enable):
        timers.register(migrate_object_settings_after_enable, first_interval=0.0, persistent=False)


def draw_scene_alignment(layout, scene, edit=False):
    prefix = 'normal_align_edit_' if edit else 'normal_align_object_face_'
    names = {name: prefix+name for name in ('flip','twist','offset','pitch','yaw','axis_flip')}
    names.update(alignment='normal_align_edit_alignment' if edit else 'normal_align_object_face_alignment',
                 normal_axis='normal_align_v178_axis', up_axis='normal_align_v180_up_axis',
                 world_axis='normal_align_v181_world_axis', align_heading='normal_align_v178_heading',
                 lock_rotation='normal_align_edit_lock_rotation' if edit else 'normal_align_object_lock_rotation',
                 lock_rotation_axes='normal_align_edit_lock_rotation_axes' if edit else 'normal_align_object_lock_rotation_axes')
    draw_alignment_controls(layout, scene, names, 'normal_align_v178_flip' if edit else None,
                            box_grab=(scene.normal_align_edit_grab if edit else scene.normal_align_v178_grab) == 'BOUNDS')


def box_contact_face(face, opposite=False):
    """Resolve the actual contact side from the hovered box side."""
    axis, sign = face
    return axis, -sign if opposite else sign


def box_face_frame(lo, hi, mat, region, rv, window_xy, fallback_normal=None, *, opposite=False):
    """Face center, normal, tangent and face ID for the exact box pick."""
    if not invertible_object_matrix(mat):
        return None
    inv = mat.inverted()
    xy = (window_xy[0]-region.x, window_xy[1]-region.y)
    origin = inv @ view3d_utils.region_2d_to_origin_3d(region, rv, xy)
    direction = inv.to_3x3() @ view3d_utils.region_2d_to_vector_3d(region, rv, xy)
    face = box_ray_face(lo, hi, origin, direction)
    if face is None:
        if fallback_normal is None: return None
        local_normal = mat.to_3x3().transposed() @ fallback_normal
        axis = max(range(3), key=lambda i: abs(local_normal[i]))
        sign = 1 if local_normal[axis] >= 0 else -1
    else:
        axis, sign = face
    axis, sign = box_contact_face((axis, sign), opposite)
    center = (lo+hi)*0.5
    center[axis] = hi[axis] if sign > 0 else lo[axis]
    normal = Vector((0,0,0)); normal[axis] = sign
    tangent = Vector((0,0,0)); tangent[(axis+1)%3] = 1
    return (mat @ center, (inv.to_3x3().transposed() @ normal).normalized(),
            (mat.to_3x3() @ tangent).normalized(), (axis, sign))


def opposite_box_frame(center, normal, corners):
    """Reflect the frozen source face through the box center, before alignment.

    This works in world space even for non-uniform or mirrored transforms.
    Keep the original in-plane tangent: the alignment solver builds the
    right-handed frame from the new outward normal.
    """
    middle = sum((Vector(v) for v in corners), Vector((0, 0, 0))) * 0.125
    return middle * 2.0 - Vector(center), -Vector(normal)


def opposite_signed_axis(axis, enabled):
    if enabled and axis != 'AUTO':
        return ('+' if axis[0] == '-' else '-') + axis[-1]
    return axis


def box_corners(lo, hi, mat):
    return [mat @ Vector(tuple(hi[i] if index & (1<<i) else lo[i] for i in range(3)))
            for index in range(8)]


def object_grab_box(context, obj):
    ev = obj.evaluated_get(context.evaluated_depsgraph_get())
    corners = [Vector(v) for v in ev.bound_box]
    if len(corners) != 8 or not all(math.isfinite(v) for p in corners for v in p):
        return None
    lo = Vector(tuple(min(p[i] for p in corners) for i in range(3)))
    hi = Vector(tuple(max(p[i] for p in corners) for i in range(3)))
    if (hi-lo).length_squared <= 1e-24: return None
    return lo, hi, ev.matrix_world.copy()


def bounding_box_grab(context, event, obj, hit, region, rv, window_xy):
    box = object_grab_box(context, obj)
    if box is None: return None
    xy = window_xy if window_xy is not None else (event.mouse_x,event.mouse_y)
    frame = box_face_frame(*box, region, rv, xy, hit[2],
                           opposite=context.scene.normal_align_object_box_opposite)
    return (obj, *frame[:3]) if frame is not None else None


def edit_grab_box(meshes, mat):
    """Bounds of the geometry actually moved (including connected islands)."""
    inv = mat.inverted_safe()
    lo = [math.inf]*3; hi = [-math.inf]*3
    for ob,bm,world,_,items in meshes:
        local = inv @ world
        for v,co in items:
            pt = local @ co
            for i in range(3):
                lo[i] = min(lo[i],pt[i]); hi[i] = max(hi[i],pt[i])
    if not all(math.isfinite(v) for v in lo+hi): return None
    if max(hi[i]-lo[i] for i in range(3)) <= 1e-12: return None
    return Vector(lo),Vector(hi),mat


def edit_bounds_contact(meshes, mat, region, rv, xy, normal, *, opposite=False):
    box = edit_grab_box(meshes, mat)
    if box is None: return None
    frame = box_face_frame(*box, region, rv, xy, normal, opposite=opposite)
    if frame is None: return None
    return frame[:3], tuple(v for pt in box_corners(*box) for v in pt)


def edit_bounds_support(data, center, rotation, normal):
    corners = data.redo_bounds
    if not any(tuple(corners[i:i+3]) != tuple(corners[:3]) for i in range(3,24,3)):
        return 0.0
    return -min(normal.dot(rotation @ (Vector(corners[i:i+3])-center)) for i in range(0,24,3))


# Tool-local passive mouse tracking: no timer, modal handler or selection edits.
_box_hover = {}
_edit_box_hover_cache = {}


def box_hover_enabled(context):
    scene = context.scene
    if context.mode == 'OBJECT':
        return (normal_align_tool_active(context,'OBJECT') and scene.normal_align_v178_grab == 'BOUNDS'
                and not (scene.normal_align_object_combined and scene.normal_align_object_transform_only))
    if context.mode == 'EDIT_MESH':
        return (normal_align_tool_active(context,'EDIT_MESH') and scene.normal_align_edit_grab == 'BOUNDS'
                and not scene.normal_align_transform_only and not linked_step_mode(scene)
                and scene.normal_align_slide_mode == 'OFF')
    return False


def edit_hover_box(context, event):
    """Read-only face-mode hover, bounded to small meshes to avoid idle lag.

    Vertex/edge and X-ray source selection requires Blender's native picker;
    skip the preview rather than guessing which element would be grabbed.
    """
    ts = context.scene.tool_settings
    shading = context.space_data.shading
    if tuple(ts.mesh_select_mode) != (False,False,True) or shading.show_xray or shading.type == 'WIREFRAME':
        return None
    edited = tuple(o for o in context.objects_in_mode_unique_data if o.type == 'MESH')
    if not edited or sum(len(bmesh.from_edit_mesh(o.data).verts) for o in edited) > 20000:
        return None
    live = {o.data.as_pointer():bmesh.from_edit_mesh(o.data) for o in edited}
    key = (display_cache_key(context,live), bool(context.scene.normal_align_edit_direct_grab))
    if _edit_box_hover_cache.get('key') != key:
        _edit_box_hover_cache.clear()
        _edit_box_hover_cache.update(key=key, surface=LocalEditSurface(context,(),respect_snap=False))
    xy = (event.mouse_x-context.region.x,event.mouse_y-context.region.y)
    origin = view3d_utils.region_2d_to_origin_3d(context.region,context.region_data,xy)
    direction = view3d_utils.region_2d_to_vector_3d(context.region,context.region_data,xy)
    hit = _edit_box_hover_cache['surface'].ray(origin,direction)
    if hit is None: return None
    obj,face,point,depth,entry = hit
    if not face.select and not context.scene.normal_align_edit_direct_grab:
        return None
    # Do not highlight geometry behind another visible object.
    scene_hit, location, _, _, scene_obj, _ = context.scene.ray_cast(context.evaluated_depsgraph_get(),origin,direction)
    if scene_hit and getattr(scene_obj,'original',scene_obj) not in edited and (location-origin).dot(direction) < depth-1e-6:
        return None
    mat = obj.matrix_world.copy()
    if not invertible_object_matrix(mat): return None
    bm = live[obj.data.as_pointer()]
    box_key = (obj.as_pointer(), 'selected' if face.select else face.index)
    if _edit_box_hover_cache.get('box_key') != box_key:
        if face.select:
            meshes = axis_move_meshes(context, linked=linked_grab_scope(context.scene))
        else:
            meshes = [(obj,bm,mat,mat.inverted(),[(v,v.co.copy()) for v in face.verts])]
            if linked_grab_scope(context.scene): meshes = expand_linked_snapshots(meshes)
        box = edit_grab_box(meshes,mat)
        _edit_box_hover_cache.update(box_key=box_key,box=box)
    box = _edit_box_hover_cache.get('box')
    if box is None: return None
    normal = (mat.to_3x3().inverted().transposed() @ face.normal).normalized()
    return obj,box,normal


def clear_box_hover(context=None):
    if context is None:
        _box_hover.clear()
        _edit_box_hover_cache.clear()
    elif context.area and context.region:
        if _box_hover.pop(preview_key(context.area,context.region),None) is not None:
            context.area.tag_redraw()


def box_hover_view_key(context):
    return (context.scene.as_pointer(), context.mode,
            tuple(v for row in context.region_data.view_matrix for v in row),
            tuple(v for row in context.region_data.perspective_matrix for v in row))


class VIEW3D_OT_normal_align_box_hover(bpy.types.Operator):
    bl_idname = 'view3d.normal_align_box_hover'
    bl_label = 'Normal Align Bounding Box Preview'
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls,c):
        return (c.region is not None and c.region.type == 'WINDOW' and c.region_data is not None
                and box_hover_enabled(c))

    def invoke(self,c,e):
        key = preview_key(c.area,c.region)
        try:
            xy = (e.mouse_x,e.mouse_y)
            # Do not consume navigation, selection, or transform events.
            if c.mode == 'EDIT_MESH':
                result = edit_hover_box(c,e)
                if result is None:
                    clear_box_hover(c)
                    return {'CANCELLED','PASS_THROUGH'}
                obj,box,normal = result
            else:
                _edit_box_hover_cache.clear()
                if c.scene.normal_align_object_direct_grab:
                    hit = pick(c,e,'FACE',region=c.region,rv=c.region_data)
                else:
                    active = c.active_object
                    hit = pick(c,e,'FACE',source=active,region=c.region,rv=c.region_data) if OBJECT_OT_normal_align.source_editable(active) and active.select_get() else None
                obj = getattr(hit[0],'original',hit[0]) if hit else None
                if not OBJECT_OT_normal_align.source_editable(obj):
                    clear_box_hover(c)
                    return {'CANCELLED','PASS_THROUGH'}
                box = object_grab_box(c,obj)
                normal = hit[2]
            frame = box_face_frame(*box,c.region,c.region_data,xy,normal) if box else None
            if frame is None:
                clear_box_hover(c)
                return {'CANCELLED','PASS_THROUGH'}
            points = tuple(tuple(p) for p in box_corners(*box))
            state = (box_hover_view_key(c), obj.as_pointer(), points, frame[3])
            if _box_hover.get(key) != state:
                # Only one viewport can own the cursor at a time.
                _box_hover.clear()
                _box_hover[key] = state
                c.area.tag_redraw()
        except (RuntimeError,ReferenceError,ValueError,AttributeError,TypeError,KeyError,IndexError):
            clear_box_hover(c)
        return {'CANCELLED','PASS_THROUGH'}


def draw_box_hover():
    c = bpy.context
    if (not _box_hover or c.area is None or c.region is None or c.region_data is None or
            not box_hover_enabled(c) or not c.space_data.overlay.show_overlays):
        return
    state = _box_hover.get(preview_key(c.area,c.region))
    if state is None or state[0] != box_hover_view_key(c): return
    _, _, pts, hovered = state
    opposite = (c.scene.normal_align_edit_box_opposite if c.mode == 'EDIT_MESH'
                else c.scene.normal_align_object_box_opposite)
    actual = box_contact_face(hovered, opposite)
    def face_points(side):
        axis, sign = side
        base = (1<<axis) if sign > 0 else 0
        a,b = (1<<i for i in range(3) if i != axis)
        return [pts[i] for i in (base,base|a,base|a|b,base|b)]
    def border(face):
        return [face[j] for i in range(4) for j in (i,(i+1)%4)]
    face = face_points(hovered)
    edges = [pts[j] for i in range(8) for k in range(3) if not i & (1<<k) for j in (i,i|(1<<k))]
    fills = [(face,(0.20,0.55,1.0,0.10 if opposite else 0.18))]
    lines = [(edges,(0.85,0.9,1,0.6),1.0),(border(face),(0.25,0.65,1,1),2.5)]
    if opposite:
        contact = face_points(actual)
        fills.append((contact,(1.0,0.48,0.12,0.28)))
        lines.append((border(contact),(1.0,0.58,0.17,1.0),2.5))
        centers = [tuple(sum(p[i] for p in side)/4 for i in range(3)) for side in (face,contact)]
        lines.append((centers,(1.0,0.58,0.17,0.8),1.5))
    old_depth,old_mask,old_blend = gpu.state.depth_test_get(),gpu.state.depth_mask_get(),gpu.state.blend_get()
    try:
        gpu.state.depth_test_set('NONE'); gpu.state.depth_mask_set(False); gpu.state.blend_set('ALPHA')
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        shader.bind()
        for polygon,color in fills:
            shader.uniform_float('color',color)
            batch_for_shader(shader,'TRIS',{'pos':[polygon[i] for i in (0,1,2,0,2,3)]}).draw(shader)
        shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        shader.bind(); shader.uniform_float('viewportSize',gpu.state.viewport_get()[2:])
        for positions,color,width in lines:
            shader.uniform_float('color',color); shader.uniform_float('lineWidth',width)
            batch_for_shader(shader,'LINES',{'pos':positions}).draw(shader)
    finally:
        gpu.state.depth_test_set(old_depth); gpu.state.depth_mask_set(old_mask); gpu.state.blend_set(old_blend)


def box_ray_face(lo, hi, origin, direction):
    """Ray/slab intersection: return entering face, or exit when inside."""
    near, far = -math.inf, math.inf
    enter, leave = None, None
    for i in range(3):
        d = direction[i]
        if abs(d) <= 1e-15:
            if origin[i] < lo[i] or origin[i] > hi[i]:
                return None
            continue
        a, b = (lo[i]-origin[i])/d, (hi[i]-origin[i])/d
        sign = -1 if d > 0 else 1
        if a > b: a, b = b, a
        if a > near: near, enter = a, (i, sign)
        if b < far: far, leave = b, (i, -sign)
        if near > far: return None
    if far < 0: return None
    return enter if near >= 0 else leave


def object_flip_support_offset(corners, original, rotation, anchor, normal):
    """Signed translation along the outward target normal for flipped bounds.

    Corners are captured in source-local space before dragging. Project the
    rotated bounds relative to the original grab point, not the object origin.
    The minimum projection is the side facing the target plane.
    """
    return -min(normal.dot(rotation @ (original @ Vector(corner) - anchor))
                for corner in corners)


def mesh_contact_minimum(mesh, direction):
    """Minimum support of the actual evaluated vertices in a local direction."""
    if mesh is None or not len(mesh.vertices):
        return None
    if np is not None:
        coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get('co', coords)
        coords = coords.reshape((-1, 3))
        axis = np.asarray(tuple(direction), dtype=np.float64)
        support = float('inf')
        for start in range(0, len(coords), 65536):
            support = min(support, float((coords[start:start+65536] @ axis).min()))
        return support if math.isfinite(support) else None
    support = min(direction.dot(vertex.co) for vertex in mesh.vertices)
    return support if math.isfinite(support) else None


def flipped_mesh_contact_offset(context, obj, original, rotation, anchor, normal, cache):
    """Exact support translation; a local AABB can overestimate oblique contact."""
    direction = original.to_3x3().transposed() @ (rotation.transposed() @ normal)
    length = direction.length
    if length <= 1e-20 or not math.isfinite(length):
        return None
    axis = direction / length
    # Cache only within one placement, not across unrelated mesh edits.
    key = tuple(round(v, 12) for v in axis)
    if key not in cache:
        evaluated = obj.evaluated_get(context.evaluated_depsgraph_get())
        value = mesh_contact_minimum(evaluated.data, axis)
        if value is None:
            return None
        if len(cache) >= 32:
            cache.clear()
        cache[key] = value
    origin_projection = normal.dot(rotation @ (original.translation - anchor))
    return -(cache[key] * length + origin_projection)


class OBJECT_OT_normal_align(bpy.types.Operator):
    bl_idname='object.normal_align_pick'
    bl_label='Normal Align'
    bl_description='Drag a selected mesh, or directly pick an unselected mesh when Direct Grab is enabled'
    bl_options={'REGISTER','UNDO','BLOCKING'}
    pivot_drag: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    auto_vertex_contact: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    direct_selected: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    mode: EnumProperty(name='Normal Mode',items=TARGET_ITEMS,default='FACE')
    grab: EnumProperty(name='Source Grab', items=GRAB_ITEMS, default='ORIGIN')
    flip: BoolProperty(name='Oppose Normals',default=True,description='Face the source surface toward the target surface')
    pitch: FloatProperty(name='Up / Down', subtype='ANGLE', default=0)
    yaw: FloatProperty(name='Left / Right', subtype='ANGLE', default=0)
    axis_flip: BoolProperty(name='Opposite Contact (X)', default=False)
    alignment: EnumProperty(name='Alignment', items=[('PIVOT','Pivot + Grabbed Face','Snap the selected grab point and align the grabbed normal to the target normal'),('SURFACE','Surface + Face Edges','Align picked normals and actual face edges without editing pivots'),('AXIS','Local Axis to Surface','Align an original local axis to the surface normal and use target axes for heading'),('UPRIGHT','Local Up to Surface','Rotate the original local up axis outward along the target normal, independent of the grabbed face'),('WORLD','World Axis to Surface','Align a chosen local axis to the surface normal and use projected world axes for heading'),('LOCAL','Match Target XYZ','Rotate whole object to match target local axes; picked normals may not match'),('POSITION','Position Only','Snap to the target without changing rotation') ], default='SURFACE')
    normal_axis: EnumProperty(name='Source Normal Axis', items=AXIS_ITEMS, default='AUTO')
    up_axis: EnumProperty(name='Up Axis', items=UP_AXIS_ITEMS, default='+Z')
    world_axis: EnumProperty(name='World Heading Axis', items=WORLD_AXIS_ITEMS, default='+X')
    target_rotation: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    target_frame: FloatVectorProperty(size=9, options={'HIDDEN','SKIP_SAVE'})
    target_tangent: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    align_heading: BoolProperty(name='Align Surface Heading', default=True, description='Match source and target tangent axes as well as normals')
    lock_rotation: BoolProperty(name='Lock Rotation', default=False, description='Preserve rotation during surface snapping; manual gizmo rotation remains available')
    lock_rotation_axes: BoolVectorProperty(name='Rotation Lock Axes', size=3, default=(True,True,True), description='Lock relative rotation in the drag-start gizmo frame. Z alone aligns the normal without changing surface heading')
    rotation_lock_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    twist: FloatProperty(name='Twist',subtype='ANGLE',default=0)
    snap_spin: FloatProperty(name='Snap Axis Rotation', subtype='ANGLE', default=0, options={'SKIP_SAVE'}, description='Deliberate rotation around the target normal (Z shortcut)')
    offset: FloatProperty(name='Surface Offset',subtype='DISTANCE',default=0)
    object_name: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    source_point: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    source_tangent: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    source_normal: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    target_point: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    target_normal: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    snapped: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    free_point: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    original: FloatVectorProperty(size=16,options={'HIDDEN','SKIP_SAVE'})
    flip_bounds: FloatVectorProperty(size=24,options={'HIDDEN','SKIP_SAVE'})
    flip_bounds_valid: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    @staticmethod
    def source_editable(obj):
        return (obj is not None and obj.type == 'MESH' and obj.is_editable
                and not obj.hide_select and obj.visible_get())

    @classmethod
    def poll(cls, c):
        if c.mode != 'OBJECT' or c.area is None or c.area.type != 'VIEW_3D':
            return False
        obj = c.active_object
        return ((cls.source_editable(obj) and obj.select_get()) or
                (c.scene.normal_align_object_direct_grab and normal_align_tool_active(c, 'OBJECT')))

    def restore_direct_object_selection(self, c):
        state = getattr(self, '_direct_selection_before', None)
        if state is None:
            return
        self._direct_selection_before = None
        selected, active = state
        # Native selection is performed without a separate undo step. Restore
        # it explicitly on cancellation or when the source pick misses.
        for ob in tuple(c.selected_objects):
            if ob not in selected:
                ob.select_set(False, view_layer=c.view_layer)
        for ob in selected:
            if c.view_layer.objects.get(ob.name) == ob:
                ob.select_set(True, view_layer=c.view_layer)
        c.view_layer.objects.active = active if active is not None and c.view_layer.objects.get(active.name) == active else None

    def direct_pick_object(self, c, e):
        """Use the original press, not the mouse position after drag threshold."""
        wx, wy = drag_press(e)
        hit = pick(c, e, 'FACE', window_xy=(wx, wy))
        visible_hit = getattr(hit[0], 'original', hit[0]) if hit else None
        active = c.active_object
        if visible_hit == active and self.source_editable(active) and active.select_get():
            return active
        # Let Blender's picker enforce collection selectability, local view,
        # and normal selection rules. Never select through a visible mesh.
        if visible_hit is not None and not self.source_editable(visible_hit):
            return None
        self._direct_selection_before = (tuple(c.selected_objects), active)
        try:
            bpy.ops.view3d.select('EXEC_DEFAULT', False,
                                  location=(wx-c.region.x, wy-c.region.y),
                                  deselect_all=True)
            obj = c.active_object
            if (not self.source_editable(obj) or not obj.select_get() or
                    (visible_hit is not None and obj != visible_hit)):
                self.restore_direct_object_selection(c)
                return None
            self.direct_selected = True
            return obj
        except Exception:
            self.restore_direct_object_selection(c)
            raise

    def invoke(self, c, e):
        self._direct_selection_before = None
        self.direct_selected = False
        self._invoke_source_ready = False
        try:
            result = self.invoke_drag(c, e)
            if 'RUNNING_MODAL' not in result:
                self.restore_direct_object_selection(c)
            return result
        except Exception:
            if self._invoke_source_ready:
                self.cancel(c)
            else:
                self.restore_direct_object_selection(c)
                self.finish_overlay(c)
            raise

    def invoke_drag(self,c,e):
        clear_box_hover(c)
        if c.region is None or c.region.type!='WINDOW':
            self.report({'INFO'},'Move mouse into the viewport and use F3 > Normal Align')
            return {'CANCELLED'}
        direct = (not self.pivot_drag and c.scene.normal_align_object_direct_grab
                  and normal_align_tool_active(c, 'OBJECT')
                  and e.type == 'LEFTMOUSE' and e.value == 'CLICK_DRAG')
        if direct:
            if self.direct_pick_object(c, e) is None:
                return {'PASS_THROUGH'}
        elif not self.source_editable(c.active_object) or not c.active_object.select_get():
            return {'PASS_THROUGH'}
        self.snap_spin=0.0
        self.object_name=c.active_object.name
        self.original=[v for row in c.active_object.matrix_world for v in row]
        # Freeze the evaluated local bounding box for modal updates and F9 redo.
        # No geometry scan or extra depsgraph evaluation is needed per mouse move.
        evaluated = c.active_object.evaluated_get(c.evaluated_depsgraph_get())
        corners = [tuple(v) for v in evaluated.bound_box]
        self._flip_contact_cache = {}
        self.flip_bounds_valid = (len(corners) == 8 and
                                  all(math.isfinite(v) for corner in corners for v in corner) and
                                  any(corner != corners[0] for corner in corners[1:]))
        if self.flip_bounds_valid:
            self.flip_bounds = [v for corner in corners for v in corner]
        self.mode=c.scene.normal_align_v178_mode
        self.grab=c.scene.normal_align_v178_grab
        self.lock_rotation=c.scene.normal_align_object_lock_rotation
        self.lock_rotation_axes=c.scene.normal_align_object_lock_rotation_axes
        self.normal_axis=c.scene.normal_align_v178_axis
        self.up_axis=c.scene.normal_align_v180_up_axis
        self.world_axis=c.scene.normal_align_v181_world_axis
        self.align_heading=c.scene.normal_align_v178_heading
        self.auto_vertex_contact = False
        # All Object Mode grabs share one alignment bank. Native vertex snap
        # affects the target only; the explicitly selected source is authoritative.
        for name in ('alignment','flip','pitch','yaw','twist','offset','axis_flip'):
            setattr(self, name, getattr(c.scene, 'normal_align_object_face_'+name))
        face_frame = object_transform_face_frame(c) if self.pivot_drag else None
        self._region=c.region
        self._rv=c.region_data
        self._source=False
        self._face_anchor_before = None
        self._face_anchor_touched = False
        self._valid=False
        self._last_mouse = None
        self._last_contact = None
        self._press = drag_press(e)
        self.snapped=False
        self._invoke_source_ready = True
        c.area.header_text_set('Normal Align: hold LMB on source, drag to target, release | Esc: cancel')
        # Toolbar invocation starts with the actual mouse press, not a second click.
        if self.pivot_drag:
            # Reuse the displayed pivot without silently switching source mode.
            if face_frame is None:
                # Without a remembered contact, drag from the object origin.
                # Keep the selected Grab mode for subsequent geometry picks.
                face_frame = object_origin_frame(c.active_object, self.up_axis)
                if face_frame is None:
                    self.report({'WARNING'}, 'No usable object transform')
                    self.finish_overlay(c)
                    return {'CANCELLED'}
            self.source_point = face_frame[0]
            self.source_normal = face_frame[1].col[2]
            self.source_tangent = face_frame[1].col[0]
            self.rotation_lock_basis = object_gizmo_rotation(c).to_quaternion().normalized()
            self._source = True
            self._drag_depth = Vector(self.source_point)
            wx, wy = drag_press(e)
            self._drag_bias = self._drag_depth - view3d_utils.region_2d_to_location_3d(self._region,self._rv,(wx-self._region.x,wy-self._region.y),self._drag_depth)
            self.free_point = self.source_point
            c.area.header_text_set(dict((a,b) for a,b,_ in GRAB_ITEMS)[self.grab] + ' pivot drag')
        elif e.type == 'LEFTMOUSE' and e.value in {'PRESS','CLICK_DRAG'}:
            self._initial_pick, self.auto_vertex_contact = pick_object_grab(
                c, e, c.active_object, self.grab, self.mode, self._region, self._rv, drag_press(e))
            if self._initial_pick is None:
                c.area.header_text_set(None)
                return {'PASS_THROUGH'}
            self.modal_step(c,e)
        if self._source and e.type == 'LEFTMOUSE' and e.value == 'CLICK_DRAG':
            self.modal_step(c,e)
        c.area.tag_redraw()
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}
    def finish_overlay(self,c):
        if c.area:
            c.area.header_text_set(None)
            c.area.tag_redraw()
    def cancel(self,c):
        obj=bpy.data.objects.get(self.object_name)
        try:
            if obj is not None: self.restore(c,obj)
        finally:
            self.restore_direct_object_selection(c)
            self.finish_overlay(c)
    def modal(self,c,e):
        try:
            result=self.modal_step(c,e)
        except Exception:
            self.cancel(c)
            raise
        if 'FINISHED' in result or 'CANCELLED' in result:
            if 'CANCELLED' in result:
                self.restore_direct_object_selection(c)
            else:
                self._direct_selection_before = None
            self.finish_overlay(c)
        elif c.area:
            c.area.tag_redraw()
        return result
    def modal_step(self,c,e):
        obj=bpy.data.objects.get(self.object_name)
        if obj is None:
            c.area.header_text_set(None)
            return {'CANCELLED'}
        if e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE'} and e.value == 'PRESS'):
            self.restore(c,obj)
            c.area.header_text_set(None)
            return {'CANCELLED'}
        if not self._source:
            if e.type in {'MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE','TRACKPADPAN','TRACKPADZOOM','NDOF_MOTION'}: return {'PASS_THROUGH'}
            if e.type=='LEFTMOUSE' and e.value in {'PRESS','CLICK_DRAG'}:
                result = getattr(self, '_initial_pick', None)
                if result is None:
                    result, self.auto_vertex_contact = pick_object_grab(
                        c, e, obj, self.grab, self.mode, self._region, self._rv, drag_press(e))
                self._initial_pick = None
                if result is None:
                    self.report({'WARNING'},'Click directly on the selected source mesh')
                if result is not None:
                    self.source_point=obj.matrix_world.translation.copy() if self.grab == 'ORIGIN' else result[1]
                    self.source_normal=result[2]; self.source_tangent=result[3]
                    self._face_anchor_before = snapshot_object_pivots(obj)
                    original = Matrix([self.original[i:i+4] for i in range(0,16,4)])
                    self._face_anchor_touched = remember_object_face(
                        obj, original, self.source_point, self.source_normal, self.source_tangent, self.grab)
                    self.rotation_lock_basis = object_gizmo_rotation(c).to_quaternion().normalized()
                    self._source=True
                    self._drag_depth=Vector(self.source_point)
                    wx, wy = drag_press(e)
                    self._drag_bias=self._drag_depth-view3d_utils.region_2d_to_location_3d(self._region,self._rv,(wx-self._region.x,wy-self._region.y),self._drag_depth)
                    self.free_point=self.source_point
                    c.area.header_text_set('Free drag or snap onto target | Release: confirm | Z: 90° around snap normal | Arrows: 90° | X: opposite contact | F: normals | Wheel: twist | Shift+Wheel: offset | Esc: cancel')
            return {'RUNNING_MODAL'}
        if e.type == 'MOUSEMOVE':
            xy = (e.mouse_x,e.mouse_y)
            if xy == self._last_mouse or (not self._valid and self.pivot_drag and (Vector(xy)-Vector(self._press)).length < 2):
                return {'RUNNING_MODAL'}
            self._last_mouse = xy
        if e.type == 'LEFTMOUSE' and e.value == 'RELEASE' and not self._valid and (Vector((e.mouse_x,e.mouse_y))-Vector(self._press)).length < 2:
            c.area.header_text_set(None)
            self.restore(c,obj)
            return {'CANCELLED'}
        if e.type == 'Z' and (e.value != 'PRESS' or not self.snapped or getattr(e, 'is_repeat', False)):
            return {'RUNNING_MODAL'}
        if e.value=='PRESS' and e.type=='Z':
            self.snap_spin = (self.snap_spin + (-1 if e.shift else 1)*math.pi/2) % (2*math.pi)
            if abs(self.snap_spin-2*math.pi)<1e-6 or abs(self.snap_spin)<1e-6: self.snap_spin=0.0
        if e.value=='PRESS' and e.type=='R': self.snap_spin=0.0
        if e.value=='PRESS' and not position_only_alignment(self):
            if e.type=='LEFT_ARROW': self.yaw -= math.pi/2
            if e.type=='RIGHT_ARROW': self.yaw += math.pi/2
            if e.type=='UP_ARROW': self.pitch += math.pi/2
            if e.type=='DOWN_ARROW': self.pitch -= math.pi/2
            if e.type=='X' and not getattr(e, 'is_repeat', False):
                if e.alt: self.flip=not self.flip
                else: self.axis_flip=not self.axis_flip
            if e.type=='R':
                self.pitch=0; self.yaw=0; self.axis_flip=False; self.twist=0
        if e.type=='F' and e.value=='PRESS' and not position_only_alignment(self): self.flip=not self.flip
        if e.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:
            sign=1 if e.type=='WHEELUPMOUSE' else -1
            if e.shift: self.offset += sign*0.001
            elif not position_only_alignment(self) and not surface_twist_locked(self): self.twist += sign*math.radians(5)
        if e.type in {'MOUSEMOVE','F','X','Z','R','LEFT_ARROW','RIGHT_ARROW','UP_ARROW','DOWN_ARROW','WHEELUPMOUSE','WHEELDOWNMOUSE','LEFTMOUSE','LEFT_CTRL','RIGHT_CTRL'}:
            if e.type == 'LEFTMOUSE' and e.value == 'RELEASE' and self._last_contact is not None and self._last_contact[:2] == ((e.mouse_x,e.mouse_y),bool(e.ctrl)):
                self.remember_settings(c)
                return {'FINISHED'}
            move_only = c.scene.normal_align_object_combined and c.scene.normal_align_object_transform_only
            vertex_target = not move_only and (self.mode == 'VERTEX' or object_vertex_snap_active(c.scene.tool_settings, e.ctrl))
            result = pick_object_vertex(c,e,obj,self._region,self._rv,'FACE' if self.grab in {'FACE','BOUNDS'} and self.mode != 'SMOOTH' else self.mode) if vertex_target else None
            vertex_hit = vertex_target and result is not None
            if not move_only and result is None and self.mode != 'VERTEX':
                result=pick(c,e,self.mode,exclude=obj,region=self._region,rv=self._rv,fallback_on_miss=True)
            if not move_only and result is None and self.mode == 'VERTEX':
                result=pick(c,e,'FACE',exclude=obj,region=self._region,rv=self._rv,fallback_on_miss=True)
            # X/F9-style adjustments must keep the current surface on a
            # stationary-cursor ray miss, including when a modifier is toggled.
            if result is None and not move_only and e.type in {'X','Z','R'} and self._last_contact is not None:
                last_xy, last_ctrl, last_result = self._last_contact
                if bool(e.ctrl) == last_ctrl and (Vector((e.mouse_x,e.mouse_y))-Vector(last_xy)).length <= 3:
                    result = last_result
            # Keep the last valid contact on a tiny release-only ray miss.
            if result is None and e.type == 'LEFTMOUSE' and e.value == 'RELEASE' and self._last_contact is not None:
                last_xy,last_ctrl,last_result = self._last_contact
                if bool(e.ctrl) == last_ctrl and (Vector((e.mouse_x,e.mouse_y))-Vector(last_xy)).length <= 3:
                    result = last_result
            self._last_contact = ((e.mouse_x,e.mouse_y),bool(e.ctrl),result) if result is not None else None
            if c.area:
                source_label = 'Vertex grab | ' if self.auto_vertex_contact else ''
                locked = position_only_alignment(self)
                flip_label = '' if locked else ' | X: Opposite surface contact' if self.axis_flip and result is not None else ' | X: Opposite contact'
                status = 'Position only (rotation locked)' if locked else 'Normal aligned | heading locked' if surface_twist_locked(self) else 'Vertex snap + align' if vertex_hit else 'Move / align'
                c.area.header_text_set('Normal Align | ' + source_label + status + flip_label + ' | Z: 90° | Release: confirm | Esc: cancel')
            if result is not None:
                self._valid=True
                self.snapped=True
                self.target_point=result[1]; self.target_normal=result[2]
                tn=Vector(self.target_normal).normalized()
                target_world = result[0].evaluated_get(c.evaluated_depsgraph_get()).matrix_world
                self.target_rotation = tuple(target_world.to_quaternion().normalized())
                target_basis = target_world.to_3x3()
                # Preserve target X heading where possible; use Y on X-facing surfaces.
                axes = [target_basis.col[i].normalized() for i in range(3)]
                right = axes[0] - tn * axes[0].dot(tn)
                if right.length < 0.1:
                    right = axes[1] - tn * axes[1].dot(tn)
                if right.length < 1e-6:
                    right = tn.orthogonal()
                right.normalize()
                up = tn.cross(right).normalized()
                frame = Matrix((right, up, tn)).transposed()
                self.target_frame = [v for row in frame for v in row]
                self.target_tangent = result[3]
                self.apply_alignment(c,obj)
            else:
                xy=(e.mouse_x-self._region.x,e.mouse_y-self._region.y)
                self.free_point=view3d_utils.region_2d_to_location_3d(self._region,self._rv,xy,self._drag_depth)+self._drag_bias
                self.snapped=False
                self._valid=True
                self.apply_free(c,obj)
        if e.type=='LEFTMOUSE' and e.value=='RELEASE':
            c.area.header_text_set(None)
            if self._valid:
                self.remember_settings(c)
                return {'FINISHED'}
            self.restore(c,obj)
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}
    def restore(self,c,obj):
        obj.matrix_world=Matrix([self.original[i:i+4] for i in range(0,16,4)])
        if getattr(self, '_face_anchor_touched', False):
            restore_object_pivots(obj, self._face_anchor_before)
            self._face_anchor_touched = False
    def apply_free(self,c,obj):
        m=Matrix([self.original[i:i+4] for i in range(0,16,4)])
        obj.matrix_world=Matrix.Translation(Vector(self.free_point)-(m.translation if self.grab == 'ORIGIN' and not getattr(self, 'pivot_drag', False) else Vector(self.source_point))) @ m
    def quarter_rotation(self):
        n=Vector(self.target_normal).normalized()
        x=Vector(self.target_tangent)
        x=x-n*x.dot(n)
        if x.length<1e-6: x=n.orthogonal()
        x.normalize()
        y=n.cross(x).normalized()
        # Opposite Contact is resolved in source space for every grab mode.
        return Quaternion(y,self.yaw) @ Quaternion(x,self.pitch)
    def apply_alignment(self,c,obj):
        m=Matrix([self.original[i:i+4] for i in range(0,16,4)])
        locked = position_only_alignment(self)
        spin = getattr(self, 'snap_spin', 0.0)
        if locked and self.grab != 'BOUNDS' and not spin:
            anchor = m.translation if self.grab == 'ORIGIN' and not getattr(self, 'pivot_drag', False) else self.source_point
            obj.matrix_world = Matrix.Translation(position_only_delta(anchor, self.target_point, self.target_normal, self.offset)) @ m
            return
        sn=Vector(self.source_normal).normalized(); tn=Vector(self.target_normal).normalized()
        p = m.translation.copy() if self.grab == 'ORIGIN' and not getattr(self, 'pivot_drag', False) else Vector(self.source_point)
        opposite = self.axis_flip and not locked
        if opposite:
            if self.grab == 'BOUNDS' and self.flip_bounds_valid:
                p, sn = opposite_box_frame(p, sn, (m @ Vector(self.flip_bounds[i:i+3]) for i in range(0,24,3)))
            else:
                # Preserve the picked tangential anchor; evaluated mesh support
                # below supplies the opposite contact depth.
                sn = -sn
        if locked:
            q = Quaternion()
        elif surface_twist_locked(self):
            axis = self.up_axis if self.alignment in {'UPRIGHT','WORLD'} else getattr(self,'normal_axis','AUTO')
            q = normal_only_alignment_rotation(self, m, sn, self.source_tangent, tn, opposite_signed_axis(axis, opposite))
        elif self.alignment == 'PIVOT':
            # Exact picked world-space face normal, not an assumed local Z axis.
            # Preserve heading by the shortest rotation; twist remains adjustable.
            q = (normal_only_alignment_rotation(self, m, sn, self.source_tangent, tn)
                 if opposite else sn.rotation_difference(-tn if self.flip else tn))
        elif self.alignment == 'LOCAL':
            q = Quaternion(self.target_rotation).normalized() @ m.to_quaternion().normalized().inverted()
        elif self.alignment == 'UPRIGHT':
            # Keep the original local axes and origin; rotate the whole object.
            q = axis_surface_rotation(m, self.target_rotation, tn, opposite_signed_axis(self.up_axis, opposite), sn, False)
        elif self.alignment == 'WORLD':
            q = world_surface_rotation(m, tn, opposite_signed_axis(self.up_axis, opposite), self.world_axis)
        elif self.alignment == 'AXIS' and self.normal_axis != 'AUTO':
            q = axis_surface_rotation(m, self.target_rotation, tn, opposite_signed_axis(self.normal_axis, opposite), sn, self.flip)
        elif self.align_heading or self.alignment == 'AXIS':
            source_frame = edge_frame(sn, self.source_tangent)
            target_frame = edge_frame(-tn if self.flip else tn, self.target_tangent)
            q = (target_frame @ source_frame.transposed()).to_quaternion()
        else:
            q = (normal_only_alignment_rotation(self, m, sn, self.source_tangent, tn)
                 if opposite else sn.rotation_difference(-tn if self.flip else tn))
        if not locked:
            if not surface_twist_locked(self):
                q=Quaternion(tn,self.twist) @ q
            q=self.quarter_rotation() @ q
            if not surface_twist_locked(self):
                q=constrain_alignment_rotation(self, q)
        # Z is an explicit manual turn, not automatic alignment.
        if spin:
            q = Quaternion(tn, spin) @ q
        target = Vector(self.target_point) + tn * self.offset
        rotation = q.to_matrix()
        if self.grab == 'BOUNDS' and self.flip_bounds_valid:
            corners = [self.flip_bounds[i:i+3] for i in range(0,24,3)]
            target += tn * object_flip_support_offset(corners, m, rotation, p, tn)
        elif self.axis_flip and not locked:
            cache = getattr(self, '_flip_contact_cache', None)
            if cache is None:
                self._flip_contact_cache = cache = {}
            correction = flipped_mesh_contact_offset(c, obj, m, rotation, p, tn, cache)
            if correction is None and self.flip_bounds_valid:
                # Preserve the old conservative fallback for empty/invalid evaluated geometry.
                corners = [self.flip_bounds[i:i+3] for i in range(0, 24, 3)]
                correction = object_flip_support_offset(corners, m, rotation, p, tn)
            if correction is not None:
                target += tn * correction
        obj.matrix_world = Matrix.Translation(target) @ rotation.to_4x4() @ Matrix.Translation(-p) @ m
    def remember_settings(self,c):
        if not self.pivot_drag:
            obj = bpy.data.objects.get(self.object_name)
            if obj is not None:
                original = Matrix([self.original[i:i+4] for i in range(0,16,4)])
                remember_object_face(obj, original, self.source_point, self.source_normal, self.source_tangent, self.grab)
        if c.scene.normal_align_object_combined and c.scene.normal_align_object_transform_only:
            return
        # Save only user-facing settings, never picked geometry or transforms.
        c.scene.normal_align_v178_mode=self.mode
        c.scene.normal_align_object_lock_rotation=self.lock_rotation
        c.scene.normal_align_object_lock_rotation_axes=self.lock_rotation_axes
        c.scene.normal_align_v178_axis=self.normal_axis
        c.scene.normal_align_v180_up_axis=self.up_axis
        c.scene.normal_align_v181_world_axis=self.world_axis
        c.scene.normal_align_v178_heading=self.align_heading
        for name in ('alignment','flip','pitch','yaw','twist','offset','axis_flip'):
            setattr(c.scene, 'normal_align_object_face_'+name, getattr(self, name))
    def execute(self,c):
        obj=bpy.data.objects.get(self.object_name)
        if obj is None or Vector(self.source_normal).length<1e-8 or (self.snapped and Vector(self.target_normal).length<1e-8):
            self.report({'WARNING'},'Use the interactive picker first')
            return {'CANCELLED'}
        if self.direct_selected:
            if not self.source_editable(obj) or c.view_layer.objects.get(obj.name) != obj:
                self.report({'WARNING'}, 'Direct Grab source is no longer editable or visible')
                return {'CANCELLED'}
            for selected in tuple(c.selected_objects):
                if selected != obj:
                    selected.select_set(False, view_layer=c.view_layer)
            obj.select_set(True, view_layer=c.view_layer)
            c.view_layer.objects.active = obj
        self._flip_contact_cache = {}
        if self.snapped: self.apply_alignment(c,obj)
        else: self.apply_free(c,obj)
        self.remember_settings(c)
        return {'FINISHED'}
    def draw(self,c):
        if self.grab == 'FACE':
            draw_alignment_redo(self.layout, self, 'Auto Vertex (face normal)' if self.auto_vertex_contact else 'Face (origin independent)')
        else:
            draw_alignment_redo(self.layout, self, dict((a,b) for a,b,_ in GRAB_ITEMS)[self.grab])
        if self.snapped:
            self.layout.prop(self, 'snap_spin', text='Snap Axis Rotation')


def configure_native_snap(context):
    ts = context.scene.tool_settings
    ts.use_snap = True
    ts.snap_target = 'CENTER'
    # Prefer the legacy combined setter where available; newer APIs expose
    # individual face projection separately from the base snap elements.
    if hasattr(ts, 'snap_elements'):
        ts.snap_elements = {'FACE_PROJECT'}
    elif hasattr(ts, 'snap_elements_individual'):
        ts.snap_elements_individual = {'FACE_PROJECT'}
    else:
        ts.snap_elements_base = {'FACE'}
    ts.use_snap_align_rotation = True
    ts.use_snap_translate = True
    ts.use_snap_rotate = False
    ts.use_snap_scale = False
    ts.use_snap_backface_culling = False
    # Use the active object's existing origin, not the selection median.
    ts.transform_pivot_point = 'ACTIVE_ELEMENT'
    if context.view_layer.objects.active not in context.selected_objects and context.selected_objects:
        context.view_layer.objects.active = context.selected_objects[0]
    if hasattr(ts, 'use_snap_selectable'):
        ts.use_snap_selectable = True
    if hasattr(ts, 'use_snap_self'):
        ts.use_snap_self = False
    if hasattr(ts, 'use_transform_data_origin'):
        ts.use_transform_data_origin = False
    if hasattr(ts, 'use_transform_pivot_point_align'):
        ts.use_transform_pivot_point_align = False
    if hasattr(ts, 'use_proportional_edit_objects'):
        ts.use_proportional_edit_objects = False
    context.scene.transform_orientation_slots[0].type = 'LOCAL'
    context.scene.transform_orientation_slots[1].type = 'LOCAL'
    context.space_data.show_gizmo = True
    context.space_data.show_gizmo_tool = True


class OBJECT_OT_normal_align_native(bpy.types.Operator):
    bl_idname = 'object.normal_align_native'
    bl_label = 'Normal Align (Native Move)'
    bl_description = 'Switch to native Move and persistently change scene snapping, pivot and orientation settings for surface placement'

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D' and context.mode == 'OBJECT'

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        configure_native_snap(context)
        result = bpy.ops.wm.tool_set_by_id(name='builtin.move')
        context.area.tag_redraw()
        return result



# Opt-in diagnostics, executed only inside existing callbacks (no timers).
_idle_profile = {}
_post_commit_timing = {}
_display_revision = 0
_history_started = None
_history_draw_pending = None
DISPLAY_CACHE_THRESHOLD = 4096
_repeat_snap = RepeatSnapCache()
_object_cage_projection_cache = {}


@bpy.app.handlers.persistent
def invalidate_display_on_edit(scene, depsgraph):
    """Invalidate computed gizmo values on edits, including selection updates."""
    global _display_revision
    # Skip unrelated depsgraph updates without walking the Python collection.
    # Object updates also matter: transforms can change the gizmo basis.
    if not (depsgraph.id_type_updated('MESH') or depsgraph.id_type_updated('OBJECT')):
        return
    clear_box_hover()
    edited_update = False
    affected = set()
    for update in depsgraph.updates:
        datablock = update.id
        original = getattr(datablock, 'original', datablock)
        if _object_cage_projection_cache and (isinstance(datablock, bpy.types.Mesh) or getattr(update, 'is_updated_geometry', False)):
            _object_cage_projection_cache.clear()
        if isinstance(datablock, bpy.types.Mesh):
            if datablock.is_editmode or getattr(original, 'is_editmode', False):
                edited_update = True
            if _repeat_snap.key is not None:
                affected.add(original.as_pointer())
        elif isinstance(datablock, bpy.types.Object) and datablock.type == 'MESH':
            if getattr(original, 'mode', None) == 'EDIT':
                edited_update = True
            if _repeat_snap.key is not None and original.data is not None:
                affected.add(original.data.as_pointer())
    if edited_update:
        _display_revision += 1
    # An unexpected notification for the cached mesh invalidates it. The
    # preview's known hide and commit updates are the only exceptions.
    if _repeat_snap.key in affected:
        _repeat_snap.observe_update()


@bpy.app.handlers.persistent
def invalidate_display_on_history(*_args):
    global _display_revision
    _display_revision += 1
    _object_cage_projection_cache.clear()
    clear_box_hover()


@bpy.app.handlers.persistent
def profile_history_pre(*_args):
    global _history_started, _history_draw_pending
    _history_draw_pending = None
    _post_commit_timing.clear()
    cleanup_active_previews()
    _repeat_snap.clear('undo/redo started')
    invalidate_display_on_history()
    _history_started = (perf_counter() if _PROFILE_IDLE else None)


@bpy.app.handlers.persistent
def profile_history_post(*_args):
    global _history_started, _history_draw_pending
    _repeat_snap.clear('undo/redo finished')
    invalidate_display_on_history()
    now = perf_counter()
    if _history_started is not None:
        print('[Normal Align undo/redo] native history: %.3f ms' % ((now-_history_started)*1000))
        _history_draw_pending = now
    _history_started = None


@bpy.app.handlers.persistent
def invalidate_repeat_on_load(*_args):
    cleanup_active_previews()
    _repeat_snap.clear('file loaded')


def report_history_draw(context):
    global _history_draw_pending
    started = _history_draw_pending
    if started is None:
        return
    _history_draw_pending = None
    if _PROFILE_IDLE:
        print('[Normal Align undo/redo] post history to first gizmo draw: %.3f ms' %
              ((perf_counter()-started)*1000))


def display_cache_key(context, live_meshes):
    """View-independent, O(number of edited objects), not O(selected vertices)."""
    scene = context.scene
    ts = scene.tool_settings
    objects = []
    for ob in context.objects_in_mode_unique_data:
        if ob.type != 'MESH' or ob.mode != 'EDIT':
            continue
        mesh = ob.data
        bm = live_meshes.get(mesh.as_pointer())
        if bm is None:
            continue
        objects.append((ob.as_pointer(), mesh.as_pointer(), id(bm),
                        mesh.total_vert_sel, mesh.total_edge_sel, mesh.total_face_sel,
                        len(bm.verts), len(bm.edges), len(bm.faces),
                        bm.select_history.active, bm.faces.active,
                        tuple(x for row in ob.matrix_world for x in row)))
    return (_display_revision, scene.as_pointer(), context.active_object.as_pointer(),
            ts.transform_pivot_point, tuple(ts.mesh_select_mode),
            tuple(scene.cursor.location), scene.normal_align_edit_gizmo_orientation,
            use_fast_components(scene), linked_grab_scope(scene),
            scene.normal_align_edit_scale_cage, scene.normal_align_slide_mode, tuple(objects))

def profile_idle_call(label, fn, context, *args):
    if not _PROFILE_IDLE or context.mode != 'EDIT_MESH':
        return fn(context, *args)
    start = perf_counter()
    try:
        return fn(context, *args)
    finally:
        now = perf_counter()
        count,total,peak,last = _idle_profile.get(label,(0,0.,0.,now))
        elapsed = (now-start)*1000
        count += 1; total += elapsed; peak = max(peak,elapsed)
        if now-last >= 2.0:
            print('[Normal Align idle] %s: %d calls, %.3f ms average, %.3f ms peak' % (label,count,total/count,peak))
            count,total,peak,last=0,0.,0.,now
        _idle_profile[label]=(count,total,peak,last)


def drag_timing(label, start):
    if _PROFILE_IDLE:
        print('[Normal Align drag] %s: %.3f ms' % (label,(perf_counter()-start)*1000))


def release_transform_snapshots(owner):
    # Redo reconstructs snapshots from the current edit mesh. Do not retain
    # old modal BMesh element references in the operator history.
    for name in ('meshes','update_regions','moving_vertices','_normal_regions','bm'):
        if hasattr(owner,name): delattr(owner,name)


def mark_post_commit(context):
    # Also invalidate immediately, before Blender delivers the depsgraph update.
    invalidate_display_on_history()
    if _PROFILE_IDLE and context.area and context.region:
        _post_commit_timing[preview_key(context.area,context.region)] = perf_counter()
        # Avoid accumulating stale regions if the layout changes.
        if len(_post_commit_timing)>16:
            _post_commit_timing.pop(next(iter(_post_commit_timing)))


def report_post_commit(context):
    if context.area is None or context.region is None: return
    start = _post_commit_timing.pop(preview_key(context.area,context.region),None)
    if start is not None and _PROFILE_IDLE:
        print('[Normal Align drag] finish to next gizmo draw: %.3f ms' % ((perf_counter()-start)*1000))


def set_gizmo_hidden(g, hidden):
    # Rewriting RNA visibility flags may invalidate the gizmo map.
    if g.hide != hidden:
        g.hide = hidden


def set_gizmo_basis(g, basis):
    # Avoid repeated writes caused by RNA float32 round trips.
    if any(abs(a-b)>1e-7*max(1.,abs(a),abs(b)) for old,new in zip(g.matrix_basis,basis) for a,b in zip(old,new)):
        g.matrix_basis = basis


def visible_selected_vertices(ob, bm, cache=None):
    # Most placement operations have one active vertex, edge or face.
    # Validate selection counts before avoiding the full BMesh walk.
    count = ob.data.total_vert_sel
    if count == 0:
        return []
    for el in (bm.select_history.active, bm.faces.active):
        if el is None or not el.is_valid or not el.select or el.hide:
            continue
        verts = element_vertices(el)
        if len(verts) == count and all(v.select and not v.hide for v in verts):
            return list(verts)
    key = ob.data.as_pointer()
    # Cache only for gizmo display. Native selection counts may temporarily
    # disagree with visible BMesh vertices after selection, before a mesh update.
    # Never require a fresh BMesh wrapper or arbitrary first vertex to compare
    # equal. Validate actual cached elements and the current selection metadata.
    stamp = None
    if cache is not None:
        stamp = (count, ob.data.total_edge_sel, ob.data.total_face_sel,
                 len(bm.verts), len(bm.edges), len(bm.faces),
                 bm.select_history.active, bm.faces.active)
        old = cache.get(key)
        if old is not None:
            old_stamp, old_verts = old
            try:
                if (old_stamp == stamp and old_verts and
                        all(v.is_valid and v.select and not v.hide for v in old_verts)):
                    return old_verts
            except (ReferenceError, RuntimeError):
                pass
    # Cold selection cache: grow from selected history only, rather than
    # walking a 400k-vertex BMesh for a small selected island or edge loop.
    # The native selected count is the proof that no selected island was missed.
    # Limit the speculative search; disconnected/huge selections use the exact
    # original full-scan path, never an approximate subset.
    result = None
    if count <= 16384:
        found = set()
        stack = []
        def seed(el):
            if el is not None and el.is_valid and el.select and not el.hide:
                for v in element_vertices(el):
                    if v.select and not v.hide and v not in found:
                        found.add(v)
                        stack.append(v)
        seed(bm.select_history.active)
        seed(bm.faces.active)
        if len(found) < count:
            for i, el in enumerate(bm.select_history):
                if i >= 4096 or len(found) >= count:
                    break
                seed(el)
        while stack and len(found) < count:
            v = stack.pop()
            for edge in v.link_edges:
                if edge.hide:
                    continue
                other = edge.other_vert(v)
                if other.select and not other.hide and other not in found:
                    found.add(other)
                    stack.append(other)
        if len(found) == count:
            result = list(found)
    if result is None:
        if cache is not None:
            start = perf_counter()
        result = [v for v in bm.verts if v.select and not v.hide]
        if cache is not None and _PROFILE_IDLE:
            print('[Normal Align idle] selection scan: %.3f ms; native=%d visible=%d mesh=%d' %
                  ((perf_counter()-start)*1000, count, len(result), len(bm.verts)))
    if cache is not None:
        cache[key] = (stamp, result)
    return result


def edit_selection(context):
    obj = context.active_object
    if obj is None or obj.type != 'MESH' or context.mode != 'EDIT_MESH':
        return None, []
    bm = bmesh.from_edit_mesh(obj.data)
    return bm, visible_selected_vertices(obj, bm)


def edit_center(context, bm, verts):
    active = bm.select_history.active
    if context.scene.tool_settings.transform_pivot_point == 'ACTIVE_ELEMENT' and active is not None and active.select:
        if isinstance(active, bmesh.types.BMVert):
            return active.co.copy()
        if isinstance(active, bmesh.types.BMEdge):
            return (active.verts[0].co + active.verts[1].co) * .5
        if isinstance(active, bmesh.types.BMFace):
            return active.calc_center_median()
    return sum((v.co for v in verts), Vector((0,0,0))) / len(verts)


def linked_visible_vertices(seeds):
    """Connected visible component, without changing mesh selection flags."""
    found = set(seeds)
    stack = list(found)
    while stack:
        v = stack.pop()
        for edge in v.link_edges:
            if edge.hide:
                continue
            other = edge.other_vert(v)
            if not other.hide and other not in found:
                found.add(other)
                stack.append(other)
    return found


def expand_linked_snapshots(meshes):
    """Expand each selected mesh snapshot to the union of touched visible islands.

    Keep original selection flags and source pivot untouched; visit each linked
    vertex at most once, even when many selected elements share an island.
    """
    expanded = []
    for ob, bm, mat, inv, originals in meshes:
        if len(originals) == len(bm.verts):
            expanded.append((ob, bm, mat, inv, originals))
            continue
        seeds = {v: co for v, co in originals}
        linked = linked_visible_vertices(seeds)
        items = list(originals)
        items.extend((v, v.co.copy()) for v in linked if v not in seeds)
        expanded.append((ob, bm, mat, inv, items))
    return expanded


def element_vertices(elem):
    return (elem,) if isinstance(elem, bmesh.types.BMVert) else tuple(elem.verts)


def element_kind(elem):
    if isinstance(elem, bmesh.types.BMVert): return 'VERTEX'
    if isinstance(elem, bmesh.types.BMEdge): return 'EDGE'
    return 'FACE'


def element_center(elem):
    if isinstance(elem, bmesh.types.BMVert): return elem.co.copy()
    if isinstance(elem, bmesh.types.BMEdge): return (elem.verts[0].co + elem.verts[1].co)*.5
    return elem.calc_center_median()


def element_normal(elem):
    if not isinstance(elem, bmesh.types.BMEdge): return elem.normal.copy()
    n = sum((f.normal for f in elem.link_faces if not f.hide), Vector((0,0,0)))
    if n.length_squared < 1e-12:
        n = sum((v.normal for v in elem.verts), Vector((0,0,0)))
    return n


EDIT_GIZMO_ORIENTATION_ITEMS = [
    ('NORMAL', 'Selection Normal', 'Follow the selected closed loop plane or active face, edge or vertex'),
    ('LOCAL', 'Object Local', 'Keep the gizmo aligned to the original object axes'),
    ('GLOBAL', 'Global', 'Keep the gizmo aligned to the world axes'),
]


def edit_gizmo_frame(normal, tangents, fallback, edge=False):
    """Right-handed world frame. A directed topology edge preserves roll
    across rotation; never reselect a tangent by proximity to world axes."""
    n = Vector(normal)
    if edge:
        x = next((t.normalized() for t in tangents if t.length_squared > 1e-20), None)
        if x is None:
            return fallback.copy()
        for candidate in (n, fallback.col[2], fallback.col[1], fallback.col[0]):
            z = candidate - x * candidate.dot(x)
            if z.length_squared > 1e-16:
                z.normalize()
                return Matrix((x, z.cross(x).normalized(), z)).transposed()
        return fallback.copy()
    if n.length_squared < 1e-20:
        return fallback.copy()
    z = n.normalized()
    for t in (*tangents, fallback.col[0], fallback.col[1], fallback.col[2]):
        x = t - z * t.dot(z)
        if x.length_squared > max(1e-20, t.length_squared * 1e-12):
            x.normalize()
            return Matrix((x, z.cross(x).normalized(), z)).transposed()
    return fallback.copy()


def selected_loop_frame(ob, bm, linear, base, selection_cache=None):
    """Use the area normal of closed selected edge loops, including loose edges.

    Walk only selected vertices and their incident edges; reject branches,
    open paths, mixed face selections and incompatible loop planes.
    World-space area handles non-uniform object scale correctly.
    """
    count = ob.data.total_vert_sel
    if count < 3 or ob.data.total_edge_sel != count or ob.data.total_face_sel:
        return None
    verts = visible_selected_vertices(ob, bm, selection_cache)
    if len(verts) != count:
        return None
    selected = set(verts)
    neighbors = {}
    for v in verts:
        adjacent = [e.other_vert(v) for e in v.link_edges
                    if e.select and not e.hide and e.other_vert(v) in selected]
        if len(adjacent) != 2 or adjacent[0] == adjacent[1]:
            return None
        neighbors[v] = adjacent
    remaining = set(verts)
    area = Vector((0, 0, 0))
    reference = None
    while remaining:
        first = next(iter(remaining))
        path = [first]
        remaining.remove(first)
        prev, cur = first, neighbors[first][0]
        while cur != first:
            if cur not in remaining:
                return None
            remaining.remove(cur)
            path.append(cur)
            a, b = neighbors[cur]
            prev, cur = cur, b if a == prev else a
        if len(path) < 3:
            return None
        center = sum((v.co for v in path), Vector((0, 0, 0))) / len(path)
        points = [linear @ (v.co - center) for v in path]
        n = sum((a.cross(b) for a, b in zip(points, points[1:] + points[:1])), Vector((0, 0, 0)))
        if n.length_squared <= 1e-30:
            return None
        if reference is None:
            reference = n.normalized()
        elif abs(reference.dot(n.normalized())) < 0.95:
            return None
        if n.dot(reference) < 0:
            n.negate()
        area += n
    if area.length_squared <= 1e-30:
        return None
    z = area.normalized()
    # Prefer the mesh normal where meaningful; loose loops use object up.
    hint = linear.inverted().transposed() @ sum((v.normal for v in verts), Vector((0, 0, 0)))
    for axis in (hint, base.col[2], base.col[1], base.col[0]):
        if axis.length_squared > 1e-20 and abs(z.dot(axis.normalized())) > 0.05:
            if z.dot(axis) < 0:
                z.negate()
            break
    return edit_gizmo_frame(z, (), base)


def edit_gizmo_rotation(context, selection_cache=None):
    """Single source of truth for drawing and all constrained edit operators.
    No mesh edits, normal recalculation, timers or persistent BMesh references.
    """
    obj = context.active_object
    fallback = obj.matrix_world.to_quaternion().normalized().to_matrix()
    mode = context.scene.normal_align_edit_gizmo_orientation
    if mode == 'GLOBAL':
        return Matrix.Identity(3)
    if mode != 'NORMAL':
        return fallback
    vm, em, fm = context.scene.tool_settings.mesh_select_mode
    def valid(el):
        return el is not None and el.is_valid and el.select and not el.hide
    def reference(ob, bm):
        active = bm.select_history.active
        if valid(active) and ((fm and isinstance(active, bmesh.types.BMFace)) or
                              (em and isinstance(active, bmesh.types.BMEdge)) or
                              (vm and isinstance(active, bmesh.types.BMVert))):
            return active
        if fm and valid(bm.faces.active):
            return bm.faces.active
        # Search only selected vertices and their incident topology when
        # there is no active element (e.g. Select Linked / box selection).
        selected = visible_selected_vertices(ob, bm, selection_cache)
        for enabled, dimension in ((fm, 'FACE'), (em, 'EDGE'), (vm, 'VERTEX')):
            if not enabled: continue
            for v in selected:
                elements = v.link_faces if dimension == 'FACE' else v.link_edges if dimension == 'EDGE' else (v,)
                el = next((el for el in elements if valid(el)), None)
                if el is not None: return el
        return None
    objects = (obj, *(ob for ob in context.objects_in_mode_unique_data if ob != obj))
    for ob in objects:
        if ob.type != 'MESH' or ob.mode != 'EDIT' or ob.data.total_vert_sel == 0:
            continue
        bm = bmesh.from_edit_mesh(ob.data)
        linear = ob.matrix_world.to_3x3()
        base = ob.matrix_world.to_quaternion().normalized().to_matrix()
        if abs(linear.determinant()) < 1e-12:
            return base
        if vm or em:
            loop_frame = selected_loop_frame(ob, bm, linear, base, selection_cache)
            if loop_frame is not None:
                return loop_frame
        el = reference(ob, bm)
        if el is None:
            continue
        normal = linear.inverted().transposed() @ element_normal(el)
        if isinstance(el, bmesh.types.BMFace):
            tangents = (linear @ (loop.link_loop_next.vert.co - loop.vert.co) for loop in el.loops)
            return edit_gizmo_frame(normal, tangents, base)
        if isinstance(el, bmesh.types.BMEdge):
            tangent = linear @ (el.verts[1].co - el.verts[0].co)
            return edit_gizmo_frame(normal, (tangent,), base, edge=True)
        tangents = (linear @ (e.other_vert(el).co - el.co) for e in el.link_edges if not e.hide)
        return edit_gizmo_frame(normal, tangents, base)
    return fallback


def edit_gizmo_orientation_label(context):
    return {'NORMAL': 'Normal', 'LOCAL': 'Local', 'GLOBAL': 'Global'}.get(
        context.scene.normal_align_edit_gizmo_orientation, 'Normal')


def redraw_edit_orientation(self, context):
    for window in context.window_manager.windows:
        if window.screen is None:
            continue
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def single_selected_element(context, meshes):
    if len(meshes) != 1: return None
    _, bm, _, _, originals = meshes[0]
    selected = {v for v,_ in originals}
    vm, em, fm = context.scene.tool_settings.mesh_select_mode
    # Prefer the highest enabled selection dimension, then fall back to a lone edge or vertex.
    if not selected: return None
    # A matching edge or face must be incident to any selected vertex.
    # No need to scan every face/edge of a dense object.
    seed = next(iter(selected))
    for enabled, elements in ((fm,seed.link_faces),(em,seed.link_edges)):
        if enabled:
            matches = [el for el in elements if el.select and not el.hide and set(el.verts) == selected]
            if len(matches) == 1: return matches[0]
    if vm and len(selected) == 1: return next(iter(selected))
    return None


def pick_edit_element(context, region, rv, window_xy, meshes=None, owner=None):
    """Pick a selected vertex, edge or face at the original press position.
    Project vertices/edges in screen space, so wire geometry and silhouettes
    can be picked even when a surface ray misses. Respect mesh select mode.
    """
    xy = Vector((window_xy[0]-region.x, window_xy[1]-region.y))
    ray_o = view3d_utils.region_2d_to_origin_3d(region,rv,xy)
    ray_d = view3d_utils.region_2d_to_vector_3d(region,rv,xy)
    vm, em, fm = context.scene.tool_settings.mesh_select_mode
    candidates = []
    # Screen-space hit tolerance (in region pixels), scaled for HiDPI.
    radius = 12.0 * max(1.0, context.preferences.system.ui_scale)
    snapshots = meshes if meshes is not None else axis_move_meshes(context)
    for ob,bm,mat,_,originals in snapshots:
        selected = [v for v,_ in originals]
        if not selected: continue
        projected = {}
        def projection(v):
            if v not in projected:
                world = mat @ v.co
                projected[v] = (world, view3d_utils.location_3d_to_region_2d(region,rv,world))
            return projected[v]
        if vm:
            for v in selected:
                if v.hide or not v.select: continue
                world, screen = projection(v)
                if screen is None: continue
                d = (screen-xy).length_squared
                if d <= radius*radius:
                    candidates.append((0,d,(world-ray_o).dot(ray_d),ob,bm,v,world,screen))
        if em:
            for edge in {e for v in selected for e in v.link_edges if e.select}:
                if edge.hide or not edge.select or any(v.hide or not v.select for v in edge.verts): continue
                a,sa = projection(edge.verts[0]); b,sb = projection(edge.verts[1])
                if sa is None or sb is None: continue
                sp = segment_point(xy,sa,sb)
                d = (sp-xy).length_squared
                if d > radius*radius: continue
                # Recover the perspective-correct 3D point on this edge.
                o = view3d_utils.region_2d_to_origin_3d(region,rv,sp)
                direction = view3d_utils.region_2d_to_vector_3d(region,rv,sp)
                delta = b-a
                perp = delta-direction*delta.dot(direction)
                t = max(0.0,min(1.0,(o-a).dot(perp)/perp.length_squared)) if perp.length_squared > 1e-20 else .5
                world = a+delta*t
                candidates.append((1,d,(world-ray_o).dot(ray_d),ob,bm,edge,world,sp))
    # Build native acceleration only when visibility/face picking needs it.
    tree = None
    def source_tree():
        nonlocal tree
        if tree is None:
            tree = LocalEditSurface(context, (), respect_snap=False)
            if owner is not None and context.scene.normal_align_edit_local_search:
                owner.local_surface = tree
        return tree
    shading = context.space_data.shading
    xray = shading.show_xray_wireframe if shading.type == 'WIREFRAME' else shading.show_xray
    for _,_,depth,ob,bm,elem,world,screen in sorted(candidates,key=lambda row: row[:3]):
        if depth < 0: continue
        if not xray:
            origin = view3d_utils.region_2d_to_origin_3d(region,rv,screen)
            direction = view3d_utils.region_2d_to_vector_3d(region,rv,screen)
            hit = source_tree().ray(origin,direction)
            dist = hit[3] if hit else None
            own_depth = (world-origin).dot(direction)
            # Allow a subpixel surface-depth error at silhouettes/vertices.
            tolerance = (view3d_utils.region_2d_to_location_3d(region,rv,screen+Vector((1,0)),world)-world).length*2 + 1e-6
            if dist is not None and own_depth > dist+tolerance: continue
        return ob,bm,elem,world
    if fm:
        hit = source_tree().ray(ray_o,ray_d)
        if hit is not None:
            ob,face,point,_,_ = hit
            bm = bmesh.from_edit_mesh(ob.data)
            if face.select and all(v.select and not v.hide for v in face.verts):
                return ob,bm,face,point
    return None


def resolve_edit_grab(context, region, rv, window_xy, meshes, single_element, owner=None):
    """Smart single-element drags never fall through to native Move.
    Preserve exact-click anchors on edges/faces when requested, using only
    the selected element's geometry, not a BVH of the entire edited mesh.
    """
    direct_source = getattr(owner, '_direct_source', None)
    if direct_source is not None:
        ob, bm, single_element = direct_source
        mat = next(row[2] for row in meshes if row[0] == ob)
    elif linked_grab_scope(context.scene) and single_element is not None:
        ob, bm, mat, _, _ = meshes[0]
    else:
        return pick_edit_element(context, region, rv, window_xy, meshes, owner)
    if single_element is not None:
        point = mat @ element_center(single_element)
        if context.scene.normal_align_edit_grab != 'FACE_CENTER':
            xy = Vector((window_xy[0]-region.x, window_xy[1]-region.y))
            if isinstance(single_element, bmesh.types.BMEdge):
                a,b = (mat @ v.co for v in single_element.verts)
                sa = view3d_utils.location_3d_to_region_2d(region,rv,a)
                sb = view3d_utils.location_3d_to_region_2d(region,rv,b)
                if sa is not None and sb is not None:
                    hit,screen = screen_edge_point(region,rv,xy,a,b,sa,sb,False)
                    if hit is not None and screen is not None and (screen-xy).length <= 12*max(1.0,context.preferences.system.ui_scale):
                        point = hit
            elif isinstance(single_element, bmesh.types.BMFace):
                coords = [mat @ v.co for v in single_element.verts]
                tree = BVHTree.FromPolygons(coords,[list(range(len(coords)))])
                origin = view3d_utils.region_2d_to_origin_3d(region,rv,xy)
                direction = view3d_utils.region_2d_to_vector_3d(region,rv,xy)
                hit,_,_,_ = tree.ray_cast(origin,direction)
                if hit is not None: point = hit
        return ob,bm,single_element,point
    return pick_edit_element(context, region, rv, window_xy, meshes, owner)


def preview_key(area, region):
    return (area.as_pointer(), region.as_pointer())


def preview_shading_supported(shading):
    if shading.type in {'MATERIAL', 'RENDERED'}:
        return True
    return (shading.type == 'SOLID' and not shading.show_xray and
            (shading.light == 'MATCAP' or shading.color_type in {'MATERIAL','OBJECT','SINGLE'}))


def preview_is_matcap(shading):
    return shading.type == 'SOLID' and shading.light == 'MATCAP'


def preview_approximate_lights():
    # View-space lighting for HDRI/scene-lit modes: no Workbench studio-light
    # lookup, no HDRI loading, and no render-engine or viewport state changes.
    directions = ((.35,.45,.82,0.),(-.65,.25,.65,0.),(0.,-.7,.714,0.),(0.,0.,1.,0.))
    diffuse = ((.75,.75,.75,.35),(.32,.32,.32,.55),(.18,.18,.18,.65),(0.,0.,0.,0.))
    specular = ((.6,.6,.6,0.),(.25,.25,.25,0.),(.12,.12,.12,0.),(0.,0.,0.,0.))
    return (.23,.23,.23,1.),directions,diffuse,specular


def preview_viewport_material(shading, ob, face):
    """Cheap viewport colors; approximate constant Principled inputs in Eevee."""
    mode = shading.color_type if shading.type == 'SOLID' else 'MATERIAL'
    if mode == 'SINGLE': return tuple(shading.single_color), .4, 0.0
    if mode == 'OBJECT': return tuple(ob.color[:3]), .4, 0.0
    slot = ob.material_slots[face.material_index] if 0 <= face.material_index < len(ob.material_slots) else None
    mat = slot.material if slot else None
    if mat is None: return (.8,.8,.8),.4,0.0
    color, rough, metal = tuple(mat.diffuse_color[:3]), float(mat.roughness), float(mat.metallic)
    if shading.type in {'MATERIAL','RENDERED'} and mat.use_nodes and mat.node_tree:
        node = next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'),None)
        if node is not None:
            for name in ('Base Color','Roughness','Metallic'):
                sock = node.inputs.get(name)
                if sock is None or sock.is_linked: continue
                if name == 'Base Color': color = tuple(sock.default_value[:3])
                elif name == 'Roughness': rough = float(sock.default_value)
                else: metal = float(sock.default_value)
    return color, rough, metal


def preview_corner_normal(face, vert, cache):
    # Respect sharp edges and flat faces. Traverse just the local smooth fan.
    if not face.smooth: return face.normal
    k=(face,vert)
    if k in cache: return cache[k]
    linked=list(vert.link_faces)
    if all(f.smooth for f in linked) and all(e.smooth for e in vert.link_edges):
        n=vert.normal.copy()
        for f in linked: cache[(f,vert)]=n
        return n
    found={face}; stack=[face]
    while stack:
        f=stack.pop()
        for e in f.edges:
            if not e.smooth or vert not in e.verts or len(e.link_faces)!=2: continue
            for other in e.link_faces:
                if other.smooth and other not in found:
                    found.add(other); stack.append(other)
    n=Vector((0,0,0))
    for f in found:
        loop=next((l for l in f.loops if l.vert==vert),None)
        n+=f.normal*(loop.calc_angle() if loop is not None else 1.0)
    n=n.normalized() if n.length_squared>1e-20 else face.normal.copy()
    for f in found: cache[(f,vert)]=n
    return n


def preview_world_corner_normal(face, vert, normal_matrix, local_cache, world_cache, flat):
    """Share normalized world-space directions within a preview build only."""
    if not face.smooth:
        return flat if any(flat) else (0.0, 0.0, 1.0)
    local = preview_corner_normal(face, vert, local_cache)
    key = tuple(local)
    result = world_cache.get(key)
    if result is None:
        n = normal_matrix @ local
        result = tuple(n.normalized() if n.length_squared > 1e-20 else Vector((0, 0, 1)))
        world_cache[key] = result
    return result


def preview_surface_shader(matcap=False):
    if matcap in _preview_surface_shaders: return _preview_surface_shaders[matcap]
    iface=gpu.types.GPUStageInterfaceInfo('na_surface_iface_'+str(int(matcap)))
    for name in ('pNow','pRest','nSmooth','nFace','faceColor'): iface.smooth('VEC3',name)
    iface.flat('VEC4','surfaceParams')
    info=gpu.types.GPUShaderCreateInfo()
    info.push_constant('MAT4','mvp')
    info.typedef_source('struct PreviewData { mat4 transform; mat4 view; vec4 ambient; vec4 options; vec4 dirs[4]; vec4 diffuse[4]; vec4 specular[4]; };')
    info.uniform_buf(0,'PreviewData','previewData')
    for i,(typ,name) in enumerate((('VEC3','position'),('FLOAT','weight'),('VEC3','normal'),('VEC3','faceNormal'),('VEC3','color'),('VEC4','params'))): info.vertex_in(i,typ,name)
    if matcap: info.sampler(0,'FLOAT_2D','matcapImage')
    info.vertex_out(iface); info.fragment_out(0,'VEC4','fragColor')
    info.vertex_source('''
    void main(){
      vec4 p=mix(vec4(position,1.0),previewData.transform*vec4(position,1.0),weight);
      pNow=p.xyz; pRest=position; nSmooth=normal; nFace=faceNormal;
      if(params.z>0.5){ mat3 nm=transpose(inverse(mat3(previewData.transform))); nSmooth=nm*normal; nFace=nm*faceNormal; }
      faceColor=color; surfaceParams=params; gl_Position=mvp*p;
    }''')
    common='''
    vec3 safe_normal(vec3 v,vec3 fallback){float m=dot(v,v);return m>1e-20?v*inversesqrt(m):fallback;}
    vec3 surface_normal(){
      vec3 n=safe_normal(nSmooth,vec3(0,0,1));
      if(surfaceParams.z<0.5){
        vec3 ref=safe_normal(nFace,n);
        vec3 a=safe_normal(cross(dFdx(pRest),dFdy(pRest)),ref);
        vec3 b=safe_normal(cross(dFdx(pNow),dFdy(pNow)),a);
        if(dot(a,ref)<0.0){a=-a;b=-b;}
        vec3 k=cross(a,b); float d=clamp(dot(a,b),-1.0,1.0);
        if(d> -0.9999) n=n+cross(k,n)+cross(k,cross(k,n))/max(1.0+d,0.0001);
        else n=b;
      }
      return safe_normal(mat3(previewData.view)*n,vec3(0,0,1));
    }
    float wrap_diff(float x,float w){return clamp((x+w)/((1.0+w)*(1.0+w)),0.0,1.0);}
    '''
    # Output is linear Rec.709 in the viewport overlay framebuffer.
    if matcap:
        body='''
        vec3 N=surface_normal(); vec3 I=previewData.options.y>0.5?safe_normal(-(previewData.view*vec4(pNow,1.0)).xyz,vec3(0,0,1)):vec3(0,0,1);
        if(dot(N,I)<0.0) N=-N;
        vec3 X=safe_normal(vec3(I.z,0,-I.x),vec3(1,0,0)); vec3 Y=cross(I,X);
        vec2 uv=vec2(dot(N,X),dot(N,Y))*0.495+0.5;
        if(previewData.options.z>0.5) uv.x=1.0-uv.x;
        vec3 lit=texture(matcapImage,clamp(uv,vec2(0),vec2(1))).rgb*faceColor;
        '''
    else:
        body='''
        vec3 N=surface_normal(); vec3 I=previewData.options.y>0.5?safe_normal(-(previewData.view*vec4(pNow,1.0)).xyz,vec3(0,0,1)):vec3(0,0,1);
        if(dot(N,I)<0.0) N=-N;
        vec3 lit=faceColor;
        if(previewData.ambient.w>0.5){
          float rough=clamp(surfaceParams.x,0.0,1.0), metal=clamp(surfaceParams.y,0.0,1.0);
          bool spec=previewData.options.x>0.5;
          vec3 diffuseBase=spec?faceColor*(1.0-metal):faceColor;
          vec3 specBase=spec?mix(vec3(0.05),faceColor,metal):vec3(0.0);
          vec3 dl=previewData.ambient.rgb, sl=previewData.ambient.rgb;
          for(int i=0;i<4;i++){
            vec3 L=previewData.dirs[i].xyz;
            float w=clamp(previewData.diffuse[i].w,0.0,1.0);
            float NL=dot(N,L);
            dl+=previewData.diffuse[i].rgb*wrap_diff(NL,w);
            if(spec){
              vec3 H=safe_normal(L+I,N);
              float exponent=exp2(1.0+10.0*(1.0-rough)*(1.0-w));
              float shine=pow(max(dot(H,N),0.0),exponent)*max(NL,0.0)*(1.0+exponent*0.125);
              float env=wrap_diff(dot(L,-reflect(I,N)),mix(w,1.0,rough));
              sl+=previewData.specular[i].rgb*mix(shine,env,w*w);
            }
          }
          if(spec) specBase=mix(specBase,vec3(1.0),exp2(-8.35*max(dot(N,I),0.0))*(1.0-rough));
          lit=dl*diffuseBase*(1.0-dot(specBase,vec3(0.333333)))+sl*specBase;
        }
        '''
    info.fragment_source(common+'void main(){'+body+'fragColor=vec4(max(lit,vec3(0)),surfaceParams.w);}')
    sh=gpu.shader.create_from_info(info); _preview_surface_shaders[matcap]=sh; return sh


def preview_viewport_lights(c):
    sh=c.space_data.shading
    if sh.type in {'MATERIAL','RENDERED'}: return preview_approximate_lights()
    if sh.light!='STUDIO': return (0.,0.,0.,0.),[(0.,0.,1.,0.)]*4,[(0.,0.,0.,0.)]*4,[(0.,0.,0.,0.)]*4
    studio=getattr(sh,'selected_studio_light',None)
    if studio is None: studio=c.preferences.studio_lights.get(sh.studio_light)
    if studio is None: raise ValueError('Studio light not available')
    ambient=tuple(studio.light_ambient)+(1.0,)
    dirs=[]; diffuse=[]; specular=[]
    for light in list(studio.solid_lights)[:4]:
        d=Vector(light.direction)
        if d.length_squared<1e-20: d=Vector((0,0,1))
        d.normalize()
        # Workbench uses view-space lighting unless world lighting is enabled.
        if getattr(sh,'use_world_space_lighting',False):
            d=c.region_data.view_rotation.inverted() @ (Quaternion((0,0,1),getattr(sh,'studiolight_rotate_z',0.0)) @ d)
        dirs.append(tuple(d)+(0.,))
        diffuse.append(tuple(light.diffuse_color if light.use else (0,0,0))+(float(light.smooth),))
        specular.append(tuple(light.specular_color if light.use else (0,0,0))+(0.,))
    while len(dirs)<4:
        dirs.append((0.,0.,1.,0.)); diffuse.append((0.,0.,0.,0.)); specular.append((0.,0.,0.,0.))
    return ambient,dirs,diffuse,specular


def preview_surface_buffer_data(c, transform, lights):
    ambient,dirs,diffuse,specular=lights
    sh=c.space_data.shading
    options=(float(sh.type in {'MATERIAL','RENDERED'} or sh.show_specular_highlight),float(c.region_data.is_perspective),float(getattr(sh,'show_matcap_flip',getattr(sh,'use_matcap_flip',False))),0.)
    return [float(m[i][j]) for m in (transform,c.region_data.view_matrix) for j in range(4) for i in range(4)]+list(ambient)+list(options)+[float(x) for group in (dirs,diffuse,specular) for v in group for x in v]


class EditTransformPreview:
    """Immutable GPU geometry and reversible source visibility transaction."""
    def __init__(self, meshes, context, shaded=True, hide_original=True, regions=None, repeat_token=None):
        self.repeat_token = repeat_token
        self.transform = Matrix.Identity(4)
        self.failed = False
        self.hidden = []
        self.shaded = False
        self.hide_original = hide_original
        self.batch = self.shader = self.surface = self.surface_shader = None
        coords, indices = [], []
        positions, normals, flat_normals, colors, params = [], [], [], [], []
        self.matcap_key = self.matcap_texture = None
        self.surface_buffer = None
        plans = []
        shading = context.space_data.shading
        is_matcap = preview_is_matcap(shading)
        if shaded and not preview_shading_supported(shading):
            shaded = False  # keep deferred wire preview rather than live mesh updates
            self.hide_original = False
        for ob, bm, mat, inv, items in meshes:
            index = {v: len(coords)+i for i,(v,co) in enumerate(items)}
            original = {v: tuple(mat @ co) for v,co in items}
            local_coords = dict(items)
            coords.extend(original[v] for v,co in items)
            edges = {edge for v,co in items for edge in v.link_edges if not edge.hide}
            region = regions.get(ob.as_pointer()) if regions is not None else None
            faces = ({face for face in region[0] if not face.hide} if region is not None
                     else {face for v,co in items for face in v.link_faces if not face.hide})
            # Never hide geometry bordering a stationary visible component.
            complete = all(all(v in index for v in el.verts) for el in edges | faces)
            if not complete:
                shaded = False
            for edge in edges:
                a,b = edge.verts
                if a in index and b in index:
                    indices.append((index[a], index[b]))
            if shaded:
                nm = inv.to_3x3().transposed()
                normal_cache = {}
                world_normal_cache = {}
                material_cache = {}
                for face in faces:
                    verts = list(face.verts)
                    # Triangles need neither fresh coordinate copies nor a lookup map.
                    if len(verts) == 3:
                        triangles = [(0,1,2)]
                        lookup = None
                    else:
                        local = [local_coords[v] for v in verts]
                        lookup = {tuple(co): v for co,v in zip(local,verts)}
                        triangles = tessellate_polygon([local])
                    if len(verts) >= 3 and not triangles:
                        raise ValueError('Unable to tessellate preview face')
                    mi = face.material_index
                    if mi not in material_cache:
                        material_cache[mi] = ((1.,1.,1.),.4,0.) if is_matcap else preview_viewport_material(shading, ob, face)
                    color, rough, metal = material_cache[mi]
                    flat = tuple((nm @ face.normal).normalized())
                    corner_normals = {v: preview_world_corner_normal(face, v, nm, normal_cache, world_normal_cache, flat) for v in verts}
                    face_params = (rough, metal, 1.0, 1.0)
                    for tri in triangles:
                        if len(tri) != 3: continue
                        for co in tri:
                            v = verts[co] if isinstance(co, int) else lookup[tuple(co)]
                            positions.append(original[v])
                            normals.append(corner_normals[v])
                            flat_normals.append(flat)
                            colors.append(color)
                            # Entire preview islands move as one affine transform.
                            params.append(face_params)
                if hide_original: plans.append((ob,bm,[(el, bool(el.select)) for el in (*faces,*edges,*index) if not el.hide],
                              list(bm.select_history),bm.faces.active))
        if not coords: raise ValueError('Empty preview')
        self.shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        self.batch = batch_for_shader(self.shader, 'LINES' if indices else 'POINTS',
                                      {'pos': coords}, indices=indices if indices else None)
        if shaded:
            try:
                if positions:
                    self.surface_shader = preview_surface_shader(is_matcap)
                    self.lights = preview_viewport_lights(context)
                    if is_matcap:
                        light = getattr(shading, 'selected_studio_light', None)
                        if light is None: light = context.preferences.studio_lights.get(shading.studio_light)
                        if light is None or not light.path: raise ValueError('MatCap image unavailable')
                        self.matcap_key, self.matcap_texture = acquire_matcap(light.path)
                    self.surface = batch_for_shader(self.surface_shader, 'TRIS',
                        {'position': positions, 'weight': [1.0]*len(positions),
                         'normal': normals, 'faceNormal': flat_normals, 'color': colors, 'params': params})
                    data = preview_surface_buffer_data(context, self.transform, self.lights)
                    self.surface_buffer = gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', len(data), data))
                if hide_original: self.hide_source(plans)
                self.shaded = True
            except Exception as exc:
                self.restore_source(update=True)
                self.surface = self.surface_shader = None
                print('Normal Align: shaded preview unavailable; using wire preview:', exc)

    def hide_source(self, plans):
        started = perf_counter()
        # Save flags/history before touching any element. Only complete visible
        # islands are eligible, so direct flags cannot hide neighboring parts.
        for ob,bm,flags,history,active_face in plans:
            self.hidden.append(VisibilitySnapshot(ob,bm,flags,history,active_face))
            for el,selected in flags:
                if selected: el.select = False
                el.hide = True
            bm.select_history.validate()
            if bm.faces.active is not None and bm.faces.active.hide:
                bm.faces.active = None
            update_started = perf_counter()
            _repeat_snap.expect_update(self.repeat_token, ob.data.as_pointer(), bm)
            bmesh.update_edit_mesh(ob.data, loop_triangles=False, destructive=False)
            drag_timing('source hide mesh update', update_started)
        drag_timing('source hide total', started)

    def release_matcap(self):
        self.matcap_texture = None
        key, self.matcap_key = self.matcap_key, None
        release_matcap(key)

    def restore_source(self, update=True):
        self.release_matcap()
        pending, self.hidden = self.hidden, []
        failures = restore_visibility(pending, update, lambda: _repeat_snap.abort(self.repeat_token))
        if failures:
            _repeat_snap.abort(self.repeat_token)
            self.failed = True
            self.restore_failed = True
        return not failures

    def draw(self, context):
        if self.failed: return
        if not self.shaded:
            with gpu.matrix.push_pop():
                gpu.matrix.multiply_matrix(self.transform)
                self.shader.bind()
                self.shader.uniform_float('color', (1.0,.64,.16,1.0))
                self.batch.draw(self.shader)
            return
        old_depth = gpu.state.depth_test_get()
        old_mask = gpu.state.depth_mask_get()
        try:
            gpu.state.depth_test_set('LESS_EQUAL')
            gpu.state.depth_mask_set(True)
            if self.surface is not None:
                rv = context.region_data
                self.surface_shader.bind()
                self.surface_shader.uniform_float('mvp', rv.perspective_matrix)
                data = preview_surface_buffer_data(context, self.transform, self.lights)
                self.surface_buffer.update(gpu.types.Buffer('FLOAT', len(data), data))
                self.surface_shader.uniform_block('previewData', self.surface_buffer)
                if self.matcap_texture is not None:
                    self.surface_shader.uniform_sampler('matcapImage', self.matcap_texture)
                self.surface.draw(self.surface_shader)
            gpu.state.depth_mask_set(False)
            with gpu.matrix.push_pop():
                gpu.matrix.multiply_matrix(self.transform)
                self.shader.bind()
                self.shader.uniform_float('color', (1.0,.64,.16,1.0))
                self.batch.draw(self.shader)
        finally:
            gpu.state.depth_mask_set(old_mask)
            gpu.state.depth_test_set(old_depth)


def draw_edit_preview():
    c = bpy.context
    if c.mode != 'EDIT_MESH' or c.area is None or c.region is None: return
    preview = _edit_previews.get(preview_key(c.area,c.region))
    if preview is None or preview.failed: return
    try:
        preview.draw(c)
        started = getattr(preview, '_first_draw_started', None)
        if started is not None:
            preview._first_draw_started = None
            drag_timing('preview init to first draw', started)
            drag_timing('preview ready to first draw', preview._ready_draw_started)
    except Exception as exc:
        preview.failed = True
        print('Normal Align: GPU preview unavailable; falling back to live update:', exc)


def init_edit_preview(owner, context):
    owner._preview = None
    owner._preview_committing = False
    owner._preview_key = preview_key(owner.area, owner.region)
    # Auto threshold: keep ordinary small-mesh interaction unchanged. Preview
    # only complete visible islands, not partial component edits, and cap the
    # batch size so starting a huge selection does not allocate unbounded data.
    count = sum(len(items) for _,_,_,_,items in owner.meshes)
    scene = context.scene
    owner._preview_shaded = scene.normal_align_edit_preview_style != 'WIRE'
    owner._preview_hide_original = owner._preview_shaded and hide_source_for_preview(context)
    owner._preview_enabled = ((scene.normal_align_edit_fast_preview if scene.normal_align_component_mode else scene.normal_align_normal_preview)
        and owner.redo_linked and 0 < count <= 50000
        and any(len(bm.verts) >= (context.scene.normal_align_component_min_verts if context.scene.normal_align_component_mode else 100000) for _,bm,_,_,_ in owner.meshes))


def clear_edit_preview(owner):
    key = getattr(owner, '_preview_key', None)
    preview = getattr(owner, '_preview', None)
    if preview is not None:
        restored = preview.restore_source(update=True)
        if not restored:
            owner.report({'ERROR'}, 'Source visibility recovery failed; see system console')
        if not getattr(owner, '_preview_committing', False):
            _repeat_snap.abort(getattr(owner, '_repeat_snap_token', None))
        if _edit_previews.get(key) is preview:
            _edit_previews.pop(key, None)
    owner._preview = None
    try: owner.area.tag_redraw()
    except (AttributeError, ReferenceError, RuntimeError): pass


def update_edit_preview(owner, transform):
    if not getattr(owner, '_preview_enabled', False): return False
    preview = getattr(owner, '_preview', None)
    if preview is not None and preview.failed:
        if getattr(preview, 'restore_failed', False):
            raise RuntimeError('Source visibility recovery failed; transform cancelled')
        clear_edit_preview(owner)
        owner._preview_enabled = False
        return False
    if preview is None:
        try:
            started = perf_counter()
            regions = getattr(owner,'update_regions',None)
            if regions is None:
                regions = owner.update_regions = transform_update_regions(owner.meshes)
            preview = EditTransformPreview(owner.meshes, bpy.context, shaded=owner._preview_shaded, hide_original=owner._preview_hide_original, regions=regions, repeat_token=getattr(owner, '_repeat_snap_token', None))
            drag_timing('preview build + hide',started)
            preview._first_draw_started = started
            preview._ready_draw_started = perf_counter()
            owner._preview = preview
            _edit_previews[owner._preview_key] = preview
        except Exception as exc:
            owner._preview_enabled = False
            print('Normal Align: preview initialization failed:', exc)
            return False
    if getattr(preview, 'restore_failed', False):
        raise RuntimeError('Source visibility recovery failed; transform cancelled')
    preview.transform = transform.copy()
    owner.area.tag_redraw()
    return True


def preview_hint(owner):
    preview = getattr(owner, '_preview', None)
    return ((' | GPU shaded (hide source)' if preview.hide_original else ' | GPU shaded (overlay)') if preview.shaded else ' | GPU wire preview') if preview is not None else ' | Live mesh update'


def preview_uncommitted(owner):
    return getattr(owner, '_preview', None) is not None and not getattr(owner, '_preview_committing', False)


def preserves_tessellation(transform):
    # Local-space similarity: translation, rotation, uniform positive scale.
    # Nonuniform scale/shear and degeneracy may change n-gon triangulation.
    a = transform.to_3x3()
    gram = a.transposed() @ a
    q = sum(gram[i][i] for i in range(3))/3.0
    return (q > 1e-12 and a.determinant() > 0.0 and
            all(abs(gram[i][j] - (q if i == j else 0.0)) <= q*2e-6
                for i in range(3) for j in range(3)))


def preserves_normals(transform):
    # Translation and uniform positive scale do not change normal directions.
    a = transform.to_3x3()
    q = sum(a[i][i] for i in range(3))/3.0
    return q > 1e-12 and all(abs(a[i][j] - (q if i == j else 0.0)) <= q*1e-7
                            for i in range(3) for j in range(3))


def commit_edit_preview(owner):
    """Restore source visibility and commit once, with no intermediate upload."""
    preview = getattr(owner, '_preview', None)
    if preview is None: return False
    for ob,bm,_,_,originals in owner.meshes:
        if not bm.is_valid or ob.mode != 'EDIT':
            raise ReferenceError('Edited mesh is no longer available')
    started = perf_counter()
    if not preview.restore_source(update=False):
        raise RuntimeError('Source visibility could not be restored; transform cancelled')
    owner._preview_committing = True
    MESH_OT_normal_align_edit.transform_meshes(owner.meshes, preview.transform)
    regions = getattr(owner, 'update_regions', None)
    for ob,bm,mat,inv,originals in owner.meshes:
        region = regions.get(ob.as_pointer()) if regions is not None else affected_mesh_region(bm, originals)
        faces, _, whole = region
        local = inv @ preview.transform @ mat
        normal_start = perf_counter()
        if not (whole and preserves_normals(local)):
            refresh_affected_normals(bm, originals, region)
        drag_timing('commit normals', normal_start)
        retessellate = not ((whole and preserves_tessellation(local)) or
                            all(len(f.verts)==3 for f in faces))
        update_start = perf_counter()
        _repeat_snap.expect_update(getattr(owner, '_repeat_snap_token', None), ob.data.as_pointer(), bm)
        bmesh.update_edit_mesh(ob.data, loop_triangles=retessellate, destructive=False)
        drag_timing('commit mesh update',update_start)
    _repeat_snap.finish(getattr(owner, '_repeat_snap_token', None))
    drag_timing('restore + commit',started)
    return True


def edit_has_selection(context):
    return any(ob.type == 'MESH' and ob.data.total_vert_sel > 0
               for ob in context.objects_in_mode_unique_data)


def capture_edit_selection(context):
    """Keep selected elements/history only; no coordinate or whole-mesh copy."""
    state = []
    for ob in context.objects_in_mode_unique_data:
        if ob.type != 'MESH':
            continue
        bm = bmesh.from_edit_mesh(ob.data)
        verts = visible_selected_vertices(ob, bm)
        edges = {ed for v in verts for ed in v.link_edges if ed.select and not ed.hide}
        faces = {f for v in verts for f in v.link_faces if f.select and not f.hide}
        state.append((ob, bm, (set(verts), edges, faces),
                      tuple(bm.select_history), bm.faces.active))
    return (context.active_object, state)


def restore_edit_selection(context, state):
    if state is None or context.mode != 'EDIT_MESH':
        return
    active, rows = state
    bpy.ops.mesh.select_all('EXEC_DEFAULT', False, action='DESELECT')
    for ob, bm, groups, history, active_face in rows:
        if not bm.is_valid or ob.mode != 'EDIT':
            continue
        # Deselect already synchronized the empty rows. Avoid publishing
        # untouched meshes just to restore an empty selection/history.
        if not any(groups) and not history and bm.faces.active == active_face:
            continue
        for group in groups:
            for elem in group:
                if elem.is_valid and not elem.hide:
                    elem.select = True
        bm.select_flush_mode()
        bm.select_history.clear()
        for elem in history:
            if elem.is_valid and elem.select and not elem.hide:
                bm.select_history.add(elem)
        bm.faces.active = active_face if active_face is not None and active_face.is_valid else None
        bmesh.update_edit_mesh(ob.data, loop_triangles=False, destructive=False)
    if active is not None and active.mode == 'EDIT':
        context.view_layer.objects.active = active


def pick_direct_edit_source(context, region, window_xy):
    """Return (source, previous selection if changed). Native pick respects
    vertex/edge/face mode, X-ray, visibility and multi-object edit mode.
    A drag on an already selected element retains the multi-selection.
    """
    before = capture_edit_selection(context)
    try:
        # Clear the old selection first: a native pick on a selected element
        # can otherwise retain the entire selection, obscuring the true source.
        if any(groups[0] for _, _, groups, _, _ in before[1]):
            bpy.ops.mesh.select_all('EXEC_DEFAULT', False, action='DESELECT')
        result = bpy.ops.view3d.select('EXEC_DEFAULT', False,
            location=(window_xy[0]-region.x, window_xy[1]-region.y),
            extend=False, toggle=False, deselect=False, deselect_all=True, select_passthrough=False)
        if 'FINISHED' not in result:
            restore_edit_selection(context, before)
            return None, None
        vm, em, fm = context.scene.tool_settings.mesh_select_mode
        enabled = ((fm, bmesh.types.BMFace), (em, bmesh.types.BMEdge), (vm, bmesh.types.BMVert))
        source = None
        for ob in context.objects_in_mode_unique_data:
            if ob.type != 'MESH':
                continue
            bm = bmesh.from_edit_mesh(ob.data)
            # Native selection sets history (or active face). Prefer these
            # over potentially stale Mesh.total_vert_sel immediately after pick.
            candidates = (bm.select_history.active, bm.faces.active)
            elem = next((el for use, typ in enabled if use for el in candidates
                         if isinstance(el, typ) and el.is_valid and el.select and not el.hide), None)
            if elem is None and ob.data.total_vert_sel:
                verts = visible_selected_vertices(ob, bm)
                if verts:
                    elem = single_selected_element(context, [(ob,bm,None,None,[(v,None) for v in verts])])
            if elem is not None:
                source = (ob, bm, elem)
                # Synchronize native counts if the selection has not yet been
                # published to the Mesh, without tessellating unchanged faces.
                if ob.data.total_vert_sel != len(element_vertices(elem)):
                    bmesh.update_edit_mesh(ob.data, loop_triangles=False, destructive=False)
                break
        if source is None:
            restore_edit_selection(context, before)
            return None, None
        ob, bm, elem = source
        old_groups = next((groups for old_ob, _, groups, _, _ in before[1] if old_ob == ob), ())
        if any(elem in group for group in old_groups):
            restore_edit_selection(context, before)
            return source, None
        return source, before
    except Exception:
        restore_edit_selection(context, before)
        raise


def direct_source_id(source):
    ob, bm, elem = source
    kind = element_kind(elem)
    {'VERTEX': bm.verts, 'EDGE': bm.edges, 'FACE': bm.faces}[kind].index_update()
    return ob.name, kind, elem.index


def select_redo_direct_source(context, ob, bm, elem):
    """Redo can start with the prior (possibly nonempty) selection restored."""
    before = capture_edit_selection(context)
    try:
        bpy.ops.mesh.select_all('EXEC_DEFAULT', False, action='DESELECT')
        elem.select_set(True)
        bm.select_flush_mode()
        bm.select_history.clear()
        bm.select_history.add(elem)
        if isinstance(elem, bmesh.types.BMFace):
            bm.faces.active = elem
        context.view_layer.objects.active = ob
        bmesh.update_edit_mesh(ob.data, loop_triangles=False, destructive=False)
    except Exception:
        restore_edit_selection(context, before)
        raise


def direct_edit_element(bm, kind, index):
    seq = {'VERTEX': bm.verts, 'EDGE': bm.edges, 'FACE': bm.faces}.get(kind)
    if seq is None or index < 0 or index >= len(seq): return None
    seq.ensure_lookup_table()
    el = seq[index]
    return el if el.is_valid and not el.hide and all(not v.hide for v in element_vertices(el)) else None


class MESH_OT_normal_align_edit(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_pick'
    bl_label = 'Normal Align'
    bl_description = 'Drag a selected vertex, edge, face or center gizmo to align the whole selection'
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}
    pivot_drag: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    face_drag: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    # RNA properties survive Blender's undo/re-execute cycle. Never retain
    # BMesh references in the redo path: undo can invalidate them.
    alignment: EnumProperty(name='Alignment', items=EDIT_ALIGNMENT_ITEMS, default='SURFACE')
    align_heading: BoolProperty(name='Align Surface Heading', default=True, description='Match source and target tangent axes as well as normals')
    lock_rotation: BoolProperty(name='Lock Rotation', default=False, description='Preserve rotation during surface snapping; manual gizmo rotation remains available')
    lock_rotation_axes: BoolVectorProperty(name='Rotation Lock Axes', size=3, default=(True,True,True), description='Lock relative rotation in the drag-start gizmo frame. Z alone aligns the normal without changing surface heading')
    rotation_lock_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    flip: BoolProperty(name='Oppose Normals', default=True)
    twist: FloatProperty(name='Twist', subtype='ANGLE', default=0)
    offset: FloatProperty(name='Surface Offset', subtype='DISTANCE', default=0)
    pitch: FloatProperty(name='Up / Down', subtype='ANGLE', default=0)
    yaw: FloatProperty(name='Left / Right', subtype='ANGLE', default=0)
    axis_flip: BoolProperty(name='Opposite Contact (X)', default=False)
    normal_axis: EnumProperty(name='Source Normal Axis', items=AXIS_ITEMS, default='AUTO')
    up_axis: EnumProperty(name='Up Axis', items=UP_AXIS_ITEMS, default='+Z')
    world_axis: EnumProperty(name='World Heading Axis', items=WORLD_AXIS_ITEMS, default='+X')
    free_delta: FloatVectorProperty(name='Move', size=3, subtype='TRANSLATION', unit='LENGTH', default=(0,0,0))
    redo_ready: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_snapped: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_vertex_position: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_linked: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_source_kind: StringProperty(default='PIVOT', options={'HIDDEN','SKIP_SAVE'})
    redo_bounds: FloatVectorProperty(size=24, options={'HIDDEN','SKIP_SAVE'})
    redo_center: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_normal: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_tangent: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    redo_target_point: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_target_normal: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_target_tangent: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_target_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    redo_target_mode: EnumProperty(items=TARGET_ITEMS, default='FACE', options={'HIDDEN','SKIP_SAVE'})
    redo_signature: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_direct_object: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_direct_kind: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_direct_index: IntProperty(default=-1, options={'HIDDEN','SKIP_SAVE'})

    @classmethod
    def poll(cls, c):
        return c.mode == 'EDIT_MESH' and c.area is not None and c.area.type == 'VIEW_3D' and c.active_object is not None

    def invoke(self, c, e):
        clear_box_hover(c)
        _edit_box_hover_cache.clear()
        if c.scene.normal_align_slide_mode != 'OFF' and self.face_drag and not self.pivot_drag:
            return {'PASS_THROUGH'}
        if use_fast_components(c.scene) and self.face_drag and not self.pivot_drag:
            return {'PASS_THROUGH'}
        if c.region is None or c.region.type != 'WINDOW' or c.region_data is None:
            return {'CANCELLED'}
        self._waiting_for_drag = False
        self._prepared_drag = False
        self._direct_selection_active = False
        self._direct_selection_before = None
        self._direct_source = None
        self.redo_direct_object = self.redo_direct_kind = ''
        self.redo_direct_index = -1
        self.redo_ready = False
        # A normal click must not build a BVH, hash geometry, or traverse
        # connected islands. Intercept the press only for Smart Element Grab;
        # preserve the Selected Only native-Move pass-through contract.
        if (self.face_drag and not self.pivot_drag and e.type == 'LEFTMOUSE'
                and e.value == 'PRESS' and linked_grab_scope(c.scene)):
            if not edit_has_selection(c) and not c.scene.normal_align_edit_direct_grab:
                return {'CANCELLED', 'PASS_THROUGH'}
            self._waiting_for_drag = True
            self._press_xy = (e.mouse_x, e.mouse_y)
            self.region, self.rv, self.area = c.region, c.region_data, c.area
            c.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        try:
            result = self.prepare_drag(c, e)
            if 'RUNNING_MODAL' in result and e.type == 'LEFTMOUSE' and e.value == 'CLICK_DRAG':
                self.started = True
                self.apply_drag(c,e)
            elif 'RUNNING_MODAL' not in result:
                self.restore_direct_selection(c)
            return result
        except Exception as exc:
            self.cancel(c)
            self.report({'ERROR'}, 'Normal Align: ' + str(exc))
            return {'CANCELLED'}

    def restore_direct_selection(self, c):
        state = getattr(self, '_direct_selection_before', None)
        self._direct_selection_before = None
        self._direct_selection_active = False
        self._direct_source = None
        restore_edit_selection(c, state)

    def prepare_drag(self, c, e, deferred_start=None):
        setup_started = perf_counter()
        self.redo_ready = False
        self.redo_snapped = False
        self.redo_vertex_position = False
        self.redo_linked = False
        if self.pivot_drag:
            self.face_drag = False
        self.region, self.rv, self.area = c.region, c.region_data, c.area
        self.start = deferred_start if deferred_start is not None else ((e.mouse_x, e.mouse_y) if e.value == 'PRESS' else drag_press(e))
        if (self.face_drag and not self.pivot_drag
                and c.scene.normal_align_edit_direct_grab):
            self._direct_source, self._direct_selection_before = pick_direct_edit_source(c, self.region, self.start)
            if self._direct_source is None:
                return {'CANCELLED', 'PASS_THROUGH'}
            self._direct_selection_active = self._direct_selection_before is not None
        self.obj = c.active_object
        self.bm, verts = None, []
        self.local_surface = None
        self._repeat_snap_token = object()
        self.meshes = []
        for ob in c.objects_in_mode_unique_data:
            if ob.type != 'MESH' or not ob.data.total_vert_sel: continue
            bm = bmesh.from_edit_mesh(ob.data)
            selected = visible_selected_vertices(ob, bm)
            if not selected: continue
            mat = ob.matrix_world.copy()
            if abs(mat.to_3x3().determinant()) < 1e-12:
                self.report({'WARNING'}, 'Apply nonzero object scale first')
                return {'CANCELLED'}
            self.meshes.append((ob, bm, mat, mat.inverted_safe(), [(v,v.co.copy()) for v in selected]))
            if ob == self.obj: self.bm, verts = bm, selected
        if not self.meshes:
            return {'CANCELLED', 'PASS_THROUGH'}
        if not verts:
            self.obj, self.bm, _, _, originals = self.meshes[0]
            verts = [v for v,co in originals]
        self.mat = self.obj.matrix_world.copy()
        self.inv = self.mat.inverted_safe()
        if abs(self.mat.to_3x3().determinant()) < 1e-12:
            self.report({'WARNING'}, 'Apply nonzero object scale first')
            return {'CANCELLED'}
        self.region, self.rv = c.region, c.region_data
        self.area = c.area
        self.start = deferred_start if deferred_start is not None else ((e.mouse_x, e.mouse_y) if e.value == 'PRESS' else drag_press(e))
        self.started = False
        self.select_on_click = self.face_drag and (deferred_start is not None or (e.type == 'LEFTMOUSE' and e.value == 'PRESS'))
        self.center = self.mat @ edit_center(c, self.bm, verts)
        if len(self.meshes) > 1 and c.scene.tool_settings.transform_pivot_point != 'ACTIVE_ELEMENT':
            count = sum(len(originals) for _,_,_,_,originals in self.meshes)
            self.center = sum((mat @ co for _,_,mat,_,originals in self.meshes for _,co in originals), Vector((0,0,0))) / count
        active = self.bm.select_history.active
        source_element = None
        single_element = single_selected_element(c,self.meshes)
        if self._direct_selection_active:
            if single_element is None:
                self.restore_direct_selection(c)
                return {'CANCELLED'}
            self.redo_direct_object, self.redo_direct_kind, self.redo_direct_index = direct_source_id(self._direct_source)
        if self.pivot_drag and single_element is not None:
            source_element = single_element
            self.face_drag = True
            active = source_element
            self.center = self.mat @ element_center(source_element)
        elif self.face_drag and not self.pivot_drag:
            # A multi-element Smart free/step drag already uses its selection
            # pivot when the source is missed. Avoid the full source visibility
            # BVH in this explicitly non-aligning mode.
            if (self._direct_source is None and linked_grab_scope(c.scene) and single_element is None and
                    (c.scene.normal_align_transform_only or linked_step_mode(c.scene))):
                hit = None
            else:
                hit = resolve_edit_grab(c, self.region, self.rv, self.start,
                                        self.meshes, single_element, self)
            if hit is None:
                if not linked_grab_scope(c.scene):
                    self.local_surface = None
                    return {'CANCELLED', 'PASS_THROUGH'}
                # A smart drag that misses a multi-element selection uses the
                # original selection pivot rather than native partial Move.
            else:
                ob,bm,source_element,point = hit
                self.obj,self.bm = ob,bm
                self.mat = ob.matrix_world.copy()
                self.inv = self.mat.inverted_safe()
                verts = [v for mesh_ob,_,_,_,items in self.meshes if mesh_ob == ob for v,_ in items]
                self.center = (self.mat @ element_center(source_element)
                               if c.scene.normal_align_edit_grab == 'FACE_CENTER' or element_kind(source_element) == 'VERTEX'
                               else point.copy())
                active = source_element
        self.redo_signature = self.selection_signature(self.meshes)
        self.redo_linked = linked_grab_scope(c.scene)
        if self.redo_linked:
            self.meshes = expand_linked_snapshots(self.meshes)
        self.moving_vertices = {ob.as_pointer(): {v for v,_ in originals}
                                for ob,_,_,_,originals in self.meshes}
        if self.local_surface is not None:
            self.local_surface.exclude_moving(self.meshes)
        self.source_kind = element_kind(source_element) if source_element is not None else 'PIVOT'
        normal = sum((v.normal for v in verts), Vector((0,0,0)))
        if source_element is not None:
            normal = element_normal(source_element)
        elif isinstance(active,(bmesh.types.BMFace,bmesh.types.BMVert,bmesh.types.BMEdge)) and active.select:
            normal = element_normal(active)
        if normal.length_squared < 1e-12:
            normal = Vector((0,0,1))
        self.normal = (self.inv.to_3x3().transposed() @ normal).normalized()
        self.tangent = surface_frame(self.normal,self.mat.to_quaternion()).col[0].copy()
        if self.source_kind == 'EDGE':
            tangent = self.mat.to_3x3() @ (source_element.verts[1].co-source_element.verts[0].co)
            if tangent.length_squared > 1e-12:
                self.tangent = tangent.normalized()
                n = self.normal-self.tangent*self.normal.dot(self.tangent)
                self.normal = n.normalized() if n.length_squared > 1e-12 else self.tangent.orthogonal().normalized()
        elif self.source_kind == 'FACE':
            edges = [self.mat.to_3x3() @ (edge.verts[1].co-edge.verts[0].co) for edge in source_element.edges]
            if edges:
                length = max(edge.length for edge in edges)
                candidates = [edge.normalized() for edge in edges if edge.length > 1e-8 and edge.length >= length*.999]
                if candidates:
                    tangent = max(candidates,key=lambda edge:abs(edge.dot(self.tangent)))
                    self.tangent = tangent if tangent.dot(self.tangent) >= 0 else -tangent
        self.redo_bounds = (0.0,) * 24
        if c.scene.normal_align_edit_grab == 'BOUNDS':
            contact = edit_bounds_contact(self.meshes,self.mat,self.region,self.rv,self.start,self.normal,
                                          opposite=c.scene.normal_align_edit_box_opposite)
            if contact is not None:
                (self.center,self.normal,self.tangent), self.redo_bounds = contact
                self.source_kind = 'BOUNDS'
        if self.source_kind != 'BOUNDS':
            box = edit_grab_box(self.meshes, self.mat)
            if box is not None:
                self.redo_bounds = tuple(v for pt in box_corners(*box) for v in pt)
        self.bias = self.center - self.mouse_point(e, self.start)
        self.precision = TransformPrecision((0.0, 0.0, 0.0))
        # Keep legacy POSITION enum identifier for saved scenes, but make
        # normal alignment the default. Translation-only is now explicit.
        vertex_grab = c.scene.normal_align_edit_vertex_grab
        self.vertex_workflow = self.source_kind == 'VERTEX' and vertex_grab != 'ALIGNMENT'
        self.vertex_translate_only = self.vertex_workflow and vertex_grab == 'TRANSLATE'
        self.mode = c.scene.normal_align_v178_mode
        self.vertex_targets = None
        self.edge_targets = None
        self.flip = c.scene.normal_align_edit_flip if self.face_drag or self.source_kind == 'BOUNDS' else c.scene.normal_align_v178_flip
        self.twist = c.scene.normal_align_edit_twist
        self.offset = c.scene.normal_align_edit_offset
        self.pitch = c.scene.normal_align_edit_pitch
        self.yaw = c.scene.normal_align_edit_yaw
        self.axis_flip = c.scene.normal_align_edit_axis_flip
        self.align_heading = c.scene.normal_align_v178_heading
        self.alignment = c.scene.normal_align_edit_alignment
        self.lock_rotation = c.scene.normal_align_edit_lock_rotation
        self.lock_rotation_axes = c.scene.normal_align_edit_lock_rotation_axes
        self.rotation_lock_basis = edit_gizmo_rotation(c).to_quaternion().normalized()
        self.vertex_count = sum(len(originals) for _, _, _, _, originals in self.meshes)
        self.normal_axis = c.scene.normal_align_v178_axis
        self.up_axis = c.scene.normal_align_v180_up_axis
        self.world_axis = c.scene.normal_align_v181_world_axis
        self.redo_center = self.center
        self.redo_normal = self.normal
        self.redo_tangent = self.tangent
        self.redo_basis = self.mat.to_quaternion().normalized()
        self.redo_source_kind = self.source_kind
        self.redo_target_mode = self.mode
        # Build stationary surface geometry only when a surface drag needs it.
        self.edited_objects = {ob for ob in c.objects_in_mode if ob.type == 'MESH'}
        self.surface_targets_ready = False
        self.tree = None
        self.last_world_transform = None
        self.changed = False
        if hasattr(self, "_normal_regions"): del self._normal_regions
        self.last_mouse = None
        self.last_drag_modifiers = None
        self._last_surface_contact = None
        self.area.header_text_set('Normal Align | Drag to surface | Magnet + Vertex/Edge: geometry snap | Ctrl toggles | Esc: cancel')
        init_edit_preview(self,c)
        # Build target acceleration only when the first actual snap query needs it.
        self._prepared_drag = True
        drag_timing('free transform startup', setup_started)
        # The lightweight press path already registered the modal handler.
        if deferred_start is None:
            c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def mouse_point(self, e, window_xy=None):
        wx, wy = window_xy if window_xy is not None else (e.mouse_x,e.mouse_y)
        xy = (wx-self.region.x, wy-self.region.y)
        return view3d_utils.region_2d_to_location_3d(self.region, self.rv, xy, self.center)

    def geometry_position_target(self, c, e, modes):
        xy = Vector((e.mouse_x-self.region.x, e.mouse_y-self.region.y))
        candidates = geometry_snap_candidates(self,c,e,xy,modes,frames=True,fallback_on_miss=True)
        if not candidates: return None, None
        mode,(ob,point,normal,tangent) = candidates[0]
        if normal.length_squared < 1e-12:
            # A loose edge or vertex has no intrinsic surface normal.
            normal = -self.normal if self.flip else self.normal.copy()
            if mode=='VERTEX': tangent=self.tangent.copy()
            else:
                normal=normal-tangent*normal.dot(tangent)
                normal=normal.normalized() if normal.length_squared>1e-12 else tangent.orthogonal().normalized()
        return mode,(ob,point,normal,tangent)

    def build_surface_targets(self, c):
        # Only faces unaffected by the selection can be targets on the same mesh.
        coords, polygons, face_refs, vertex_refs = [], [], [], []
        vertex_ids, self.target_objects = {}, []
        for ob in c.objects_in_mode_unique_data:
            if ob.type != 'MESH': continue
            bm = bmesh.from_edit_mesh(ob.data)
            mat = ob.matrix_world.copy()
            normal_matrix = mat.to_3x3().inverted_safe().transposed()
            moved = self.moving_vertices.get(ob.as_pointer(), set())
            for face in bm.faces:
                if face.hide or any(v in moved or v.hide for v in face.verts):
                    continue
                ids = []
                for v in face.verts:
                    key = (ob.as_pointer(), v)
                    if key not in vertex_ids:
                        vertex_ids[key] = len(coords)
                        coords.append(mat @ v.co)
                        vertex_refs.append((v,normal_matrix))
                    ids.append(vertex_ids[key])
                polygons.append(ids)
                face_refs.append((face,normal_matrix))
                self.target_objects.append(ob)
        self.coords, self.polygons, self.face_refs, self.vertex_refs = coords, polygons, face_refs, vertex_refs
        self.tree = BVHTree.FromPolygons(coords, polygons) if polygons else None
        self.surface_targets_ready = True

    def target(self, c, e, mode):
        if c.scene.normal_align_edit_local_search:
            xy = (e.mouse_x-self.region.x, e.mouse_y-self.region.y)
            result = local_edit_surface(self,c).surface(self.region,self.rv,xy,mode)
            external = None
            if any(ob.type=='MESH' and ob not in self.edited_objects for ob in c.visible_objects):
                external = pick(c,e,mode,exclude=self.edited_objects,region=self.region,rv=self.rv,fallback_on_miss=True,with_depth=True,external_only=True)
            if external is not None and (result is None or external[4] < result[4]): result = external
            return result[:4] if result is not None else None
        if not self.surface_targets_ready:
            self.build_surface_targets(c)
        xy = (e.mouse_x-self.region.x, e.mouse_y-self.region.y)
        origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv, xy)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv, xy)
        result = pick(c, e, mode, exclude=self.edited_objects, region=self.region, rv=self.rv, fallback_on_miss=True, with_depth=True)
        if self.tree:
            point, normal, index, distance = self.tree.ray_cast(origin, direction)
            if point is not None and (result is None or distance < result[4]):
                ids = self.polygons[index]
                face,nm = self.face_refs[index]
                normal = (nm @ face.normal).normalized()
                def vertex_normal(i):
                    v,nm = self.vertex_refs[i]
                    return (nm @ v.normal).normalized()
                edge_tangent = None
                if mode in {'EDGE','EDGE_MIDPOINT'}:
                    point, edge_tangent = nearest_boundary(point,[self.coords[i] for i in ids],mode == 'EDGE_MIDPOINT')
                elif mode == 'FACE_CENTER':
                    point = sum((self.coords[i] for i in ids), Vector((0,0,0))) / len(ids)
                elif mode == 'VERTEX':
                    def dist(i):
                        p = view3d_utils.location_3d_to_region_2d(self.region, self.rv, self.coords[i])
                        return (p-Vector(xy)).length_squared if p is not None else float('inf')
                    i = min(ids, key=dist)
                    point, normal = self.coords[i], vertex_normal(i)
                elif mode == 'SMOOTH':
                    weights = [1/max((self.coords[i]-point).length, 1e-8) for i in ids]
                    n = sum((vertex_normal(i)*w for i,w in zip(ids,weights)), Vector((0,0,0)))
                    if n.length > 1e-8: normal = n.normalized()
                tangent = max((self.coords[b]-self.coords[a] for a,b in zip(ids,ids[1:]+ids[:1])), key=lambda v:v.length_squared)
                return self.target_objects[index], point, normal, edge_tangent if edge_tangent is not None else tangent
        return result[:4] if result is not None else None

    def update_mesh(self, final=False):
        if not hasattr(self, '_normal_regions'):
            self._normal_regions = []
            for ob,bm,_,_,items in self.meshes:
                moved = {v for v,_ in items}
                faces = {f for v in moved for f in v.link_faces}
                affected = moved | {v for f in faces for v in f.verts}
                whole_faces = all(all(v in moved for v in f.verts) for f in faces)
                self._normal_regions.append((ob,bm,faces,affected,whole_faces))
        for ob,bm,faces,verts,whole_faces in self._normal_regions:
            if bm.is_valid and ob.mode == 'EDIT':
                if len(verts) > len(bm.verts)*.35:
                    bm.normal_update()
                else:
                    for f in faces:
                        if f.is_valid: f.normal_update()
                    for v in verts:
                        if v.is_valid: v.normal_update()
                bmesh.update_edit_mesh(ob.data, loop_triangles=final or not whole_faces, destructive=False)
        self.area.tag_redraw()

    def cleanup(self):
        clear_edit_preview(self)
        if not getattr(self, '_preview_committing', False):
            _repeat_snap.abort(getattr(self, '_repeat_snap_token', None))
        self.vertex_targets = self.edge_targets = self.tree = self.local_surface = None
        self.coords = self.polygons = self.face_refs = self.vertex_refs = self.target_objects = None
        try: self.area.header_text_set(None)
        except ReferenceError: pass

    def cancel(self, c):
        if not getattr(self, '_prepared_drag', False):
            # No geometry has changed during the click/drag waiting stage.
            self._waiting_for_drag = False
            self.restore_direct_selection(c)
            return
        try:
            if preview_uncommitted(self): return
            for ob, bm, _, _, originals in self.meshes:
                if bm.is_valid and ob.mode == 'EDIT':
                    for v, co in originals:
                        if v.is_valid: v.co = co
            if self.changed: self.update_mesh(final=True)
        finally:
            try: self.cleanup()
            finally: self.restore_direct_selection(c)

    def modal(self, c, e):
        if getattr(getattr(self, '_preview', None), 'invalidated', False):
            self.cleanup()
            return {'CANCELLED'}
        try:
            return self.step(c,e)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.cancel(c)
            self.report({'ERROR'}, 'Normal Align: ' + str(exc))
            return {'CANCELLED'}

    def step(self, c, e):
        if e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE','TAB'} and e.value == 'PRESS') or c.mode != 'EDIT_MESH':
            self.cancel(c); return {'CANCELLED'}
        if getattr(self, '_waiting_for_drag', False):
            release = e.type == 'LEFTMOUSE' and e.value in {'RELEASE','CLICK'}
            moving = e.type == 'MOUSEMOVE' or (e.type == 'LEFTMOUSE' and e.value == 'CLICK_DRAG')
            if not release and not moving:
                return {'RUNNING_MODAL'}
            dx, dy = e.mouse_x-self._press_xy[0], e.mouse_y-self._press_xy[1]
            if dx*dx + dy*dy < 9:
                if release:
                    self._waiting_for_drag = False
                    # Native selection runs without allocating any snapshots.
                    bpy.ops.view3d.select('EXEC_DEFAULT', location=(self._press_xy[0]-self.region.x, self._press_xy[1]-self.region.y), deselect_all=True)
                    return {'CANCELLED'}
                return {'RUNNING_MODAL'}
            self._waiting_for_drag = False
            result = self.prepare_drag(c, e, deferred_start=self._press_xy)
            if 'RUNNING_MODAL' not in result:
                self.restore_direct_selection(c)
                return {'CANCELLED'}
            # Fall through to the normal drag/release path on the same event.
        if e.type == 'LEFTMOUSE' and e.value in {'RELEASE', 'CLICK'}:
            if not self.changed and self.select_on_click and (Vector((e.mouse_x, e.mouse_y))-Vector(self.start)).length < 3:
                self.cleanup()
                self.restore_direct_selection(c)
                # A plain click is still Blender's own mesh selection operation.
                bpy.ops.view3d.select('EXEC_DEFAULT', location=(self.start[0]-self.region.x, self.start[1]-self.region.y), deselect_all=True)
                return {'CANCELLED'}
            # Some devices send only the final position after a short drag.
            if (Vector((e.mouse_x, e.mouse_y))-Vector(self.start)).length >= 3 and (self.last_mouse != (e.mouse_x, e.mouse_y) or self.last_drag_modifiers != (e.ctrl,e.shift) or not self.changed):
                self.apply_drag(c,e)
            if not self.changed:
                self.cancel(c); return {'CANCELLED'}
            if not commit_edit_preview(self):
                regions = {ob.as_pointer(): (faces, verts, whole)
                           for ob, bm, faces, verts, whole in self._normal_regions}
                finalize_live_shape(self.meshes, self.last_world_transform, regions)
            self.cleanup()
            self._direct_selection_active = False
            self._direct_selection_before = None
            self._direct_source = None
            self.redo_ready = True
            self.remember_settings(c)
            release_transform_snapshots(self)
            mark_post_commit(c)
            return {'FINISHED'}
        if e.type == 'INBETWEEN_MOUSEMOVE': return {'RUNNING_MODAL'}
        if not self.started:
            if e.type not in {'MOUSEMOVE', 'LEFTMOUSE'} or (Vector((e.mouse_x,e.mouse_y))-Vector(self.start)).length < 3:
                return {'RUNNING_MODAL'}
            self.started = True
        if e.value == 'PRESS' and not position_only_alignment(self):
            if e.type == 'F': self.flip = not self.flip
            elif e.type == 'X' and not getattr(e, 'is_repeat', False):
                if e.alt: self.flip = not self.flip
                else: self.axis_flip = not self.axis_flip
            elif e.type == 'R': self.pitch = self.yaw = self.twist = 0; self.axis_flip = False
            elif e.type == 'LEFT_ARROW': self.yaw -= math.pi/2
            elif e.type == 'RIGHT_ARROW': self.yaw += math.pi/2
            elif e.type == 'UP_ARROW': self.pitch += math.pi/2
            elif e.type == 'DOWN_ARROW': self.pitch -= math.pi/2
        if e.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:
            sign = 1 if e.type == 'WHEELUPMOUSE' else -1
            if e.shift: self.offset += sign*.001
            elif not position_only_alignment(self) and not surface_twist_locked(self): self.twist += sign*math.radians(5)
        if e.type not in {'MOUSEMOVE','F','X','R','LEFT_ARROW','RIGHT_ARROW','UP_ARROW','DOWN_ARROW','WHEELUPMOUSE','WHEELDOWNMOUSE'} and e.type not in _TRANSFORM_MODIFIER_EVENTS and not (e.type == 'LEFTMOUSE' and e.value == 'CLICK_DRAG'):
            return {'RUNNING_MODAL'}
        if e.type == 'MOUSEMOVE':
            xy = (e.mouse_x,e.mouse_y)
            if xy == self.last_mouse or (not self.changed and (Vector(xy)-Vector(self.start)).length < 3):
                return {'RUNNING_MODAL'}
            self.last_mouse = xy
        self.apply_drag(c,e)
        return {'RUNNING_MODAL'}

    def apply_drag(self,c,e):
        previous_mouse = self.last_mouse
        previous_modifiers = self.last_drag_modifiers
        previous_contact = getattr(self, "_last_surface_contact", None)
        self.last_mouse = (e.mouse_x,e.mouse_y)
        self.last_drag_modifiers = (e.ctrl,e.shift)
        dest = self.mouse_point(e)+self.bias
        # Free translation is independent of ray casting. If an evaluated
        # target cannot be read, the drag must still move the selection.
        ts = c.scene.tool_settings
        # Native vertex snapping is optional. The dedicated Normal Align
        # tool must still align to surfaces when the magnet is off.
        transform_only = c.scene.normal_align_transform_only or linked_step_mode(c.scene)
        modes = () if transform_only else active_geometry_snap_modes(ts,e.ctrl)
        target_mode = edit_grab_target_mode(self.mode,ts,e.ctrl)
        result = None
        try:
            if transform_only:
                pass
            elif modes:
                snapped_mode,result = self.geometry_position_target(c,e,modes)
                target_mode = snapped_mode or modes[0]
                if result is None:
                    target_mode = edit_grab_target_mode(self.mode,ts,e.ctrl)
                    result = self.target(c,e,target_mode)
            else:
                result = self.target(c,e,target_mode)
        except (RuntimeError, ReferenceError, ValueError, IndexError, AttributeError) as exc:
            if not getattr(self, '_target_warned', False):
                print('Normal Align: target ray cast unavailable:', exc)
                self._target_warned = True
            result = None
        if (result is None and not transform_only and previous_contact is not None
                and e.type == 'LEFTMOUSE' and e.value in {'RELEASE','CLICK'}
                and previous_mouse is not None and previous_modifiers == (e.ctrl,e.shift)
                and (Vector(self.last_mouse)-Vector(previous_mouse)).length <= 3):
            target_mode,result = previous_contact
        self._last_surface_contact = (target_mode,result) if result is not None else None
        self.redo_target_mode = target_mode
        self.redo_vertex_position = not position_only_alignment(self) and target_mode == 'VERTEX' and bool(modes) and self.vertex_translate_only
        self.redo_snapped = result is not None
        free = self.precision.update(tuple(dest - self.center), linked_increment(c.scene,e.ctrl) if linked_step_mode(c.scene) else e.ctrl and (transform_only or not configured_geometry_snap_modes(ts)), e.shift, 1.0, 0.1)
        if free is None:
            return {'RUNNING_MODAL'}
        self.free_delta = free
        if result is not None:
            target_obj, point, normal, tangent = result
            self.redo_target_point = point
            self.redo_target_normal = normal
            self.redo_target_tangent = tangent
            self.redo_target_basis = target_obj.matrix_world.to_quaternion().normalized()
        world_transform = self.alignment_transform()
        # Identical vertex/midpoint snaps may arrive on many mouse events.
        # Avoid mesh upload, normal work and depsgraph evaluation if unchanged.
        previous = self.last_world_transform
        if previous is None or any(abs(world_transform[i][j]-previous[i][j]) > 1e-9 for i in range(4) for j in range(4)):
            self.changed = True
            if not update_edit_preview(self, world_transform):
                self.transform_meshes(self.meshes, world_transform)
                self.update_mesh()
            self.last_world_transform = world_transform.copy()
        if transform_only:
            status = ('Step | Free move' if linked_step_mode(c.scene) else 'Transform Only | Free move')
        elif position_only_alignment(self) and result is not None:
            status = 'Position only (rotation locked)'
        elif surface_twist_locked(self) and result is not None:
            status = 'Normal aligned | heading locked'
        elif modes:
            label = {'VERTEX':'Vertex','EDGE':'Edge','EDGE_MIDPOINT':'Edge Center','FACE_CENTER':'Face Center','FACE':'Face','SMOOTH':'Smooth'}.get(target_mode,target_mode.title())
            status = (label+' snapped' + ('' if self.redo_vertex_position else ' + aligned')) if result is not None else 'Free move | No geometry in snap radius'
        else:
            status = ('Surface aligned (' + target_mode.title() + ')') if result is not None else 'Free move | No surface target'
        self.area.header_text_set('Normal Align | %s grab | %s | %d vertices | Release: confirm | Esc: cancel' %
                                  (self.source_kind.title(), status, self.vertex_count) + (transform_modifier_hint(e) if result is None and (transform_only or not configured_geometry_snap_modes(ts)) else '') + preview_hint(self))
        return {'RUNNING_MODAL'}

    def alignment_transform(self):
        center = Vector(self.redo_center)
        if position_only_alignment(self):
            delta = position_only_delta(center, self.redo_target_point, self.redo_target_normal, self.offset) if self.redo_snapped else Vector(self.free_delta)
            if self.redo_snapped and getattr(self,'redo_source_kind','PIVOT') == 'BOUNDS':
                n = Vector(self.redo_target_normal).normalized()
                delta += n * edit_bounds_support(self,center,Matrix.Identity(3),n)
            return Matrix.Translation(delta)
        if self.redo_vertex_position:
            # Exact contact from the original grabbed vertex. Do not apply
            # remembered surface offsets, normal rotations or twist.
            delta = Vector(self.redo_target_point)-center if self.redo_snapped else Vector(self.free_delta)
            return Matrix.Translation(delta)
        source_normal = Vector(self.redo_normal).normalized()
        source_tangent = Vector(self.redo_tangent)
        source_basis = Quaternion(self.redo_basis).normalized().to_matrix().to_4x4()
        q = Quaternion()
        dest = center + Vector(self.free_delta)
        if self.redo_snapped:
            opposite = self.axis_flip
            if opposite:
                if self.redo_source_kind == 'BOUNDS':
                    center, source_normal = opposite_box_frame(center, source_normal,
                        (self.redo_bounds[i:i+3] for i in range(0,24,3)))
                else:
                    source_normal = -source_normal
            point = Vector(self.redo_target_point)
            normal = Vector(self.redo_target_normal)
            tangent = Vector(self.redo_target_tangent)
            n = normal.normalized()
            desired = -n if self.flip else n
            if n.length_squared < 1e-12:
                n = source_normal.copy()
                desired = -n if self.flip else n
            target_rotation = Quaternion(self.redo_target_basis).normalized()
            if self.redo_source_kind == 'EDGE' and ((self.alignment == 'SURFACE' and self.align_heading) or (self.alignment == 'AXIS' and self.normal_axis == 'AUTO')):
                expected = source_normal.rotation_difference(desired) @ source_tangent
                if expected.dot(tangent) < 0:
                    tangent = -tangent
            if surface_twist_locked(self):
                axis = self.up_axis if self.alignment in {'UPRIGHT','WORLD'} else getattr(self,'normal_axis','AUTO')
                q = normal_only_alignment_rotation(self, source_basis, source_normal, source_tangent, n, opposite_signed_axis(axis, opposite))
            elif self.alignment == 'PIVOT':
                q = (normal_only_alignment_rotation(self, source_basis, source_normal, source_tangent, n)
                     if opposite else source_normal.rotation_difference(desired))
            elif self.alignment == 'LOCAL':
                q = target_rotation @ source_basis.to_quaternion().normalized().inverted()
            elif self.alignment == 'UPRIGHT':
                q = axis_surface_rotation(source_basis, target_rotation, n, opposite_signed_axis(self.up_axis, opposite), source_normal, False)
            elif self.alignment == 'WORLD':
                q = world_surface_rotation(source_basis, n, opposite_signed_axis(self.up_axis, opposite), self.world_axis)
            elif self.alignment == 'AXIS' and self.normal_axis != 'AUTO':
                q = axis_surface_rotation(source_basis, target_rotation, n, opposite_signed_axis(self.normal_axis, opposite), source_normal, self.flip)
            elif self.align_heading or self.alignment == 'AXIS':
                q = (edge_frame(desired,tangent) @ edge_frame(source_normal,source_tangent).transposed()).to_quaternion()
            else:
                q = (normal_only_alignment_rotation(self, source_basis, source_normal, source_tangent, n)
                     if opposite else source_normal.rotation_difference(desired))
            x = edge_frame(n,tangent).col[0].copy()
            y = n.cross(x).normalized()
            if not surface_twist_locked(self):
                q = Quaternion(n,self.twist) @ q
            q = Quaternion(y,self.yaw) @ Quaternion(x,self.pitch) @ q
            if not surface_twist_locked(self):
                q = constrain_alignment_rotation(self, q)
            dest = point+n*self.offset
            if self.redo_source_kind == 'BOUNDS' or opposite:
                dest += n * edit_bounds_support(self,center,q.to_matrix(),n)
        return Matrix.Translation(dest) @ q.to_matrix().to_4x4() @ Matrix.Translation(-center)

    @staticmethod
    def transform_meshes(meshes, world_transform):
        # One affine matrix per object; no incremental vertex rotations.
        for ob, bm, mat, inv, originals in meshes:
            if not bm.is_valid: continue
            transform = inv @ world_transform @ mat
            for v, co in originals:
                if v.is_valid: v.co = transform @ co

    @staticmethod
    def selection_signature(meshes):
        # Compact deterministic guard against Repeat Last on unrelated geometry.
        # Use indices only for comparison, never to dereference old BMesh data.
        import hashlib
        import struct
        digest = hashlib.sha256()
        for ob, bm, mat, _, originals in sorted(meshes, key=lambda item: item[0].name):
            bm.verts.index_update()
            digest.update(repr((ob.name, ob.data.name, len(bm.verts), len(bm.edges), len(bm.faces))).encode('utf-8'))
            digest.update(struct.pack('<16f', *(x for row in mat for x in row)))
            for v, co in sorted(originals, key=lambda item: item[0].index):
                digest.update(struct.pack('<I3f', v.index, *co))
        return digest.hexdigest()

    def remember_settings(self, c):
        scene = c.scene
        values = {'normal_align_edit_'+name: getattr(self,name)
                  for name in ('twist','offset','pitch','yaw','axis_flip','alignment','lock_rotation','lock_rotation_axes')}
        values.update({('normal_align_edit_flip' if self.face_drag else 'normal_align_v178_flip'): self.flip,
                       'normal_align_v178_heading': self.align_heading,
                       'normal_align_v178_axis': self.normal_axis,
                       'normal_align_v180_up_axis': self.up_axis,
                       'normal_align_v181_world_axis': self.world_axis})
        for name, value in values.items():
            previous = getattr(scene,name)
            if isinstance(value,float):
                if abs(previous-value) <= 1e-7*max(1.0,abs(value)): continue
            elif previous == value: continue
            setattr(scene,name,value)

    def execute(self, c):
        if not self.redo_ready or c.mode != 'EDIT_MESH' or Vector(self.redo_normal).length_squared < 1e-12:
            self.report({'WARNING'}, 'Drag selected geometry with Normal Align first')
            return {'CANCELLED'}
        # Blender restores the pre-operation mesh before calling execute from
        # Adjust Last Operation. Rebuild all references from that restored mesh.
        meshes = []
        for ob in c.objects_in_mode_unique_data:
            if ob.type != 'MESH' or not ob.data.total_vert_sel: continue
            bm = bmesh.from_edit_mesh(ob.data)
            selected = visible_selected_vertices(ob, bm)
            if not selected: continue
            mat = ob.matrix_world.copy()
            if abs(mat.to_3x3().determinant()) < 1e-12:
                self.report({'WARNING'}, 'Apply nonzero object scale first')
                return {'CANCELLED'}
            meshes.append((ob, bm, mat, mat.inverted_safe(), [(v, v.co.copy()) for v in selected]))
        direct = None
        if self.redo_direct_object and self.redo_direct_index >= 0:
            meshes = []
            ob = next((ob for ob in c.objects_in_mode_unique_data if ob.type == 'MESH' and ob.name == self.redo_direct_object), None)
            if ob is not None:
                bm = bmesh.from_edit_mesh(ob.data)
                elem = direct_edit_element(bm, self.redo_direct_kind, self.redo_direct_index)
                mat = ob.matrix_world.copy()
                if elem is not None and abs(mat.to_3x3().determinant()) >= 1e-12:
                    meshes = [(ob,bm,mat,mat.inverted_safe(),[(v,v.co.copy()) for v in element_vertices(elem)])]
                    direct = (ob, bm, elem)
        if not meshes or self.selection_signature(meshes) != self.redo_signature:
            self.report({'WARNING'}, 'The original mesh selection or coordinates have changed; start a new drag')
            return {'CANCELLED'}
        if self.redo_linked:
            meshes = expand_linked_snapshots(meshes)
        try:
            self.transform_meshes(meshes, self.alignment_transform())
            for ob, bm, _, _, _ in meshes:
                bm.normal_update()
                bmesh.update_edit_mesh(ob.data, loop_triangles=True, destructive=False)
            if direct is not None:
                select_redo_direct_source(c, *direct)
        except Exception as exc:
            for ob, bm, _, _, originals in meshes:
                if bm.is_valid:
                    for v, co in originals:
                        if v.is_valid: v.co = co
                    bm.normal_update()
                    bmesh.update_edit_mesh(ob.data, loop_triangles=True, destructive=False)
            self.report({'ERROR'}, 'Normal Align: ' + str(exc))
            return {'CANCELLED'}
        self.remember_settings(c)
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

    def draw(self, c):
        label = 'Selection Pivot' if self.redo_source_kind == 'PIVOT' else 'Bounding Box' if self.redo_source_kind == 'BOUNDS' else self.redo_source_kind.title()
        if not self.redo_snapped:
            self.layout.label(text='Source grab: ' + label)
            self.layout.prop(self, 'free_delta')
            self.layout.label(text='Free move (no surface target)')
            return
        if self.redo_vertex_position:
            self.layout.label(text='Source grab: Vertex')
            self.layout.label(text='Vertex to Vertex (preserve orientation)')
            self.layout.prop(self, 'redo_target_point', text='Target Position')
            return
        draw_alignment_redo(self.layout, self, label)


# Shared modal transform precision. No global keymap changes are needed.
_TRANSFORM_MODIFIER_EVENTS = {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'}


class TransformPrecision:
    def __init__(self, initial):
        self.previous = tuple(initial)
        self.value = tuple(initial)

    def update(self, raw, ctrl, shift, coarse, fine):
        raw = tuple(raw)
        if not all(math.isfinite(x) for x in raw):
            return None
        gain = 0.1 if shift else 1.0
        self.value = tuple(v + (r-p)*gain for v,r,p in zip(self.value,raw,self.previous))
        self.previous = raw
        if ctrl:
            step = fine if shift else coarse
            # Round half away from zero (symmetric for positive/negative moves).
            return tuple(math.copysign(math.floor(abs(v)/step + 0.5)*step,v) for v in self.value)
        return self.value


def transform_modifier_hint(event):
    if event.ctrl and event.shift:
        return ' | Fine increment'
    if event.ctrl:
        return ' | Increment'
    if event.shift:
        return ' | Precision 10%'
    return ' | Ctrl: increment | Shift: precision'


def affected_mesh_region(bm, originals):
    moved = {v for v,_ in originals if v.is_valid}
    faces = {f for v in moved for f in v.link_faces}
    verts = moved | {v for f in faces for v in f.verts}
    whole = all(all(v in moved for v in f.verts) for f in faces)
    return faces,verts,whole


def transform_update_regions(meshes):
    return {ob.as_pointer(): affected_mesh_region(bm,originals) for ob,bm,_,_,originals in meshes}


def refresh_affected_normals(bm, originals, region=None):
    faces,verts,whole = affected_mesh_region(bm,originals) if region is None else region
    if len(verts) > len(bm.verts)*.25:
        bm.normal_update()
    else:
        for f in faces:
            if f.is_valid: f.normal_update()
        for v in verts:
            if v.is_valid: v.normal_update()
    return whole


def finalize_live_shape(meshes, world_transform, regions):
    """Only retessellate live transforms whose last event left it necessary."""
    for ob, bm, mat, inv, originals in meshes:
        if not bm.is_valid or ob.mode != 'EDIT':
            continue
        faces, _, whole = regions[ob.as_pointer()]
        if whole and not preserves_tessellation(inv @ world_transform @ mat):
            if any(len(face.verts) > 3 for face in faces):
                bmesh.update_edit_mesh(ob.data, loop_triangles=True, destructive=False)


def axis_move_meshes(context, linked=False, selection_cache=None):
    """Snapshot the selected vertices; expand only for Smart Element Grab."""
    meshes = []
    for ob in context.objects_in_mode_unique_data:
        if ob.type != 'MESH' or not ob.data.total_vert_sel:
            continue
        bm = bmesh.from_edit_mesh(ob.data)
        selected = visible_selected_vertices(ob, bm, selection_cache)
        if not selected:
            continue
        mat = ob.matrix_world.copy()
        if abs(mat.to_3x3().determinant()) < 1e-12:
            raise ValueError('Apply nonzero object scale first')
        meshes.append((ob, bm, mat, mat.inverted(), [(v, v.co.copy()) for v in selected]))
    return expand_linked_snapshots(meshes) if linked else meshes


def axis_ray_parameter(axis, center, origin, direction):
    """Closest point on the world-space axis to the view ray."""
    dot = axis.dot(direction)
    denominator = 1.0 - dot * dot
    if denominator < 0.025:
        return None
    relative = origin - center
    return (relative.dot(axis) - dot * relative.dot(direction)) / denominator


class MESH_OT_normal_align_axis_move(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_axis_move'
    bl_label = 'Normal Align Axis Move'
    bl_description = 'Move selected geometry along a local axis; Smart Element Grab moves all touched visible connected islands'
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    axis: EnumProperty(name='Axis', items=[(a, a, 'Gizmo '+a+' axis') for a in 'XYZ'], default='X', options={'SKIP_SAVE'})
    distance: FloatProperty(name='Distance', subtype='DISTANCE', unit='LENGTH', default=0.0, options={'SKIP_SAVE'})
    redo_ready: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_linked: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_signature: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})

    @classmethod
    def poll(cls, c):
        return c.mode == 'EDIT_MESH' and c.area is not None and c.area.type == 'VIEW_3D' and c.active_object is not None

    def axis_vector(self):
        return Quaternion(self.redo_basis).normalized().to_matrix().col['XYZ'.index(self.axis)].copy()

    @staticmethod
    def apply(meshes, delta, regions=None):
        # Translation only. Convert the same world delta into every mesh's
        # local space, including rotated/nonuniformly scaled objects.
        for ob, bm, mat, inv, originals in meshes:
            if not bm.is_valid:
                raise ReferenceError('Edited mesh is no longer available')
            local_delta = inv.to_3x3() @ delta
            for v, co in originals:
                if v.is_valid:
                    v.co = co + local_delta
            region = regions.get(ob.as_pointer()) if regions is not None else affected_mesh_region(bm,originals)
            # Translating complete faces does not change their normals.
            if not region[2]: refresh_affected_normals(bm, originals, region)
            bmesh.update_edit_mesh(ob.data, loop_triangles=not region[2] or regions is None, destructive=False)

    def invoke(self, c, e):
        self.redo_ready = False
        self.distance = 0.0
        self.meshes = []
        self.area = c.area
        self.region, self.rv = c.region, c.region_data
        if self.region is None or self.region.type != 'WINDOW' or self.rv is None:
            return {'CANCELLED'}
        try:
            setup_started = perf_counter()
            selection_cache = {}
            selected = axis_move_meshes(c, selection_cache=selection_cache)
            if not selected:
                return {'CANCELLED'}
            drag_timing('transform selection', setup_started)
            signature_started = perf_counter()
            self.redo_signature = MESH_OT_normal_align_edit.selection_signature(selected)
            drag_timing('redo signature', signature_started)
            self.redo_linked = linked_grab_scope(c.scene)
            self.redo_basis = edit_gizmo_rotation(c, selection_cache).to_quaternion().normalized()
            self.orientation_label = edit_gizmo_orientation_label(c)
            self.direction = self.axis_vector()
            self.center = connected_transform_pivot(c, selected, selection_cache)
            if self.center is None:
                return {'CANCELLED'}
            self.meshes = expand_linked_snapshots(selected) if self.redo_linked else selected
            self.update_regions = transform_update_regions(self.meshes)
            self.start = Vector((e.mouse_x-self.region.x, e.mouse_y-self.region.y))
            # Use a fixed screen fallback near an end-on view; avoid division
            # by a tiny axis/ray angle and keep the first delta at zero.
            screen = view3d_utils.location_3d_to_region_2d(self.region, self.rv, self.center)
            if screen is None:
                return {'CANCELLED'}
            unit = (view3d_utils.region_2d_to_location_3d(self.region,self.rv,screen+Vector((64,0)),self.center)-self.center).length
            if unit < 1e-12:
                return {'CANCELLED'}
            tip = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.center+self.direction*unit)
            projected = tip-screen if tip is not None else Vector((0,0))
            self.screen_direction = projected.normalized() if projected.length > 2 else Vector((0,1))
            self.screen_scale = unit/max(projected.length,16.0)
            self.start_parameter = self.ray_parameter(self.start)
            self.last_xy = self.start.copy()
            self.last_distance = 0.0
            self.raw_distance = 0.0
            self.precision = TransformPrecision((0.0,))
            self.applied = False
            init_edit_preview(self,c)
            drag_timing('constrained transform startup', setup_started)
            self.vertex_count = sum(len(items) for _,_,_,_,items in self.meshes)
            self.area.header_text_set('Normal Align | %s %s | %d vertices | Release: confirm | Esc: cancel' % (self.orientation_label,self.axis,self.vertex_count))
            c.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except (RuntimeError, ValueError, ReferenceError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}

    def ray_parameter(self, xy):
        origin = view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy)
        direction = view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
        return axis_ray_parameter(self.direction,self.center,origin,direction)

    def drag(self, c, e):
        xy = Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
        if xy == self.last_xy and e.type not in _TRANSFORM_MODIFIER_EVENTS and e.type != 'LEFTMOUSE':
            return
        self.last_xy = xy
        parameter = self.ray_parameter(xy) if self.start_parameter is not None else None
        if parameter is None:
            # If the view ray becomes nearly parallel mid-drag, anchor the
            # screen fallback at the last valid result instead of jumping.
            if self.start_parameter is not None:
                self.start_parameter = None
                self.fallback_origin = xy.copy()
                self.fallback_distance = self.raw_distance
            amount = getattr(self,'fallback_distance',0.0) + (xy-getattr(self,'fallback_origin',self.start)).dot(self.screen_direction)*self.screen_scale
        else:
            amount = parameter - self.start_parameter
        if not math.isfinite(amount):
            return
        self.raw_distance = amount
        result = self.precision.update((amount,), linked_increment(c.scene,e.ctrl), e.shift, 1.0, 0.1)
        if result is None:
            return
        amount = result[0]
        if abs(amount-self.last_distance) < 1e-9:
            return
        self.distance = amount
        self.applied = True
        if not update_edit_preview(self, Matrix.Translation(self.direction*amount)):
            self.apply(self.meshes,self.direction*amount,self.update_regions)
        self.last_distance = amount
        self.area.header_text_set('Normal Align | %s %s | %.4g | %d vertices | Release: confirm | Esc: cancel' % (self.orientation_label,self.axis,amount,self.vertex_count) + transform_modifier_hint(e) + preview_hint(self))
        self.area.tag_redraw()

    def cleanup(self):
        clear_edit_preview(self)
        try:
            self.area.header_text_set(None)
            self.area.tag_redraw()
        except (ReferenceError, RuntimeError):
            pass

    def cancel(self, c):
        try:
            if getattr(self,'applied',False) and not preview_uncommitted(self):
                self.apply(self.meshes,Vector((0,0,0)))
        except (ReferenceError,RuntimeError):
            pass
        finally:
            self.cleanup()

    def modal(self,c,e):
        if getattr(getattr(self, '_preview', None), 'invalidated', False):
            self.cleanup()
            return {'CANCELLED'}
        try:
            if c.mode != 'EDIT_MESH' or e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE','TAB'} and e.value == 'PRESS'):
                self.cancel(c)
                return {'CANCELLED'}
            if e.type == 'MOUSEMOVE' or e.type in _TRANSFORM_MODIFIER_EVENTS:
                self.drag(c,e)
            elif (e.type == 'LEFTMOUSE' and e.value in {'RELEASE','CLICK'}) or (e.type in {'RET','NUMPAD_ENTER'} and e.value == 'PRESS'):
                if e.type == 'LEFTMOUSE':
                    self.drag(c,e)
                if not self.applied or abs(self.distance) < 1e-9:
                    self.cancel(c)
                    return {'CANCELLED'}
                commit_edit_preview(self)  # Live translation already updated the mesh.
                self.cleanup()
                self.redo_ready = True
                release_transform_snapshots(self)
                mark_post_commit(c)
                return {'FINISHED'}
            return {'RUNNING_MODAL'}
        except Exception as exc:
            self.cancel(c)
            self.report({'ERROR'}, 'Normal Align: '+str(exc))
            return {'CANCELLED'}

    def execute(self,c):
        if not self.redo_ready or c.mode != 'EDIT_MESH':
            return {'CANCELLED'}
        meshes = []
        try:
            selected = axis_move_meshes(c)
            if not selected or MESH_OT_normal_align_edit.selection_signature(selected) != self.redo_signature:
                self.report({'WARNING'}, 'The original mesh selection has changed; start a new drag')
                return {'CANCELLED'}
            meshes = expand_linked_snapshots(selected) if self.redo_linked else selected
            self.apply(meshes,self.axis_vector()*self.distance)
        except Exception as exc:
            if meshes:
                try: self.apply(meshes,Vector((0,0,0)))
                except (ReferenceError,RuntimeError): pass
            self.report({'ERROR'},'Normal Align: '+str(exc))
            return {'CANCELLED'}
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

    def draw(self,c):
        self.layout.label(text='Move Scope: ' + ('Connected Mesh' if self.redo_linked else 'Selection'))
        self.layout.prop(self,'axis',expand=True)
        self.layout.prop(self,'distance')


class MESH_OT_normal_align_plane_move(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_plane_move'
    bl_label = 'Normal Align Plane Move'
    bl_description = 'Move selected geometry along a local plane; Smart Element Grab moves all touched visible connected islands'
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    plane: EnumProperty(name='Plane', items=[('XY', 'XY', 'Move on the gizmo XY plane'), ('YZ', 'YZ', 'Move on the gizmo YZ plane'), ('XZ', 'XZ', 'Move on the gizmo XZ plane')], default='XY', options={'SKIP_SAVE'})
    distance: FloatVectorProperty(name='Distance', size=2, subtype='XYZ', default=(0.0, 0.0), options={'SKIP_SAVE'})
    redo_ready: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_linked: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_signature: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})

    @classmethod
    def poll(cls, c):
        return c.mode == 'EDIT_MESH' and c.area is not None and c.area.type == 'VIEW_3D' and c.active_object is not None

    def plane_vectors(self):
        basis = Quaternion(self.redo_basis).normalized().to_matrix()
        i, j = 'XYZ'.index(self.plane[0]), 'XYZ'.index(self.plane[1])
        return basis.col[i].copy(), basis.col[j].copy()

    @staticmethod
    def apply(meshes, delta, regions=None):
        for ob, bm, mat, inv, originals in meshes:
            if not bm.is_valid:
                raise ReferenceError('Edited mesh is no longer available')
            local_delta = inv.to_3x3() @ delta
            for v, co in originals:
                if v.is_valid:
                    v.co = co + local_delta
            region = regions.get(ob.as_pointer()) if regions is not None else affected_mesh_region(bm,originals)
            # Translating complete faces does not change their normals.
            if not region[2]: refresh_affected_normals(bm, originals, region)
            bmesh.update_edit_mesh(ob.data, loop_triangles=not region[2] or regions is None, destructive=False)

    def invoke(self, c, e):
        self.redo_ready = False
        self.distance = (0.0, 0.0)
        self.meshes = []
        self.area = c.area
        self.region, self.rv = c.region, c.region_data
        if self.region is None or self.region.type != 'WINDOW' or self.rv is None:
            return {'CANCELLED'}
        try:
            setup_started = perf_counter()
            selection_cache = {}
            selected = axis_move_meshes(c, selection_cache=selection_cache)
            if not selected:
                return {'CANCELLED'}
            drag_timing('transform selection', setup_started)
            signature_started = perf_counter()
            self.redo_signature = MESH_OT_normal_align_edit.selection_signature(selected)
            drag_timing('redo signature', signature_started)
            self.redo_linked = linked_grab_scope(c.scene)
            self.redo_basis = edit_gizmo_rotation(c, selection_cache).to_quaternion().normalized()
            self.orientation_label = edit_gizmo_orientation_label(c)
            self.u_dir, self.v_dir = self.plane_vectors()
            self.normal = self.u_dir.cross(self.v_dir).normalized()
            self.center = connected_transform_pivot(c, selected, selection_cache)
            if self.center is None:
                return {'CANCELLED'}
            self.meshes = expand_linked_snapshots(selected) if self.redo_linked else selected
            self.update_regions = transform_update_regions(self.meshes)
            self.start_xy = Vector((e.mouse_x-self.region.x, e.mouse_y-self.region.y))
            origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv, self.start_xy)
            direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv, self.start_xy)
            self.start_hit = ray_plane_hit(self.center, self.normal, origin, direction)
            if self.start_hit is None:
                return {'CANCELLED'}
            self.last_xy = self.start_xy.copy()
            self.last_du = 0.0
            self.last_dv = 0.0
            self.precision = TransformPrecision((0.0, 0.0))
            self.applied = False
            init_edit_preview(self,c)
            drag_timing('constrained transform startup', setup_started)
            self.vertex_count = sum(len(items) for _,_,_,_,items in self.meshes)
            self.area.header_text_set('Normal Align | %s %s | %d vertices | Release: confirm | Esc: cancel' % (self.orientation_label,self.plane,self.vertex_count))
            c.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except (RuntimeError, ValueError, ReferenceError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}

    def drag(self, c, e):
        xy = Vector((e.mouse_x-self.region.x, e.mouse_y-self.region.y))
        if xy == self.last_xy and e.type not in _TRANSFORM_MODIFIER_EVENTS and e.type != 'LEFTMOUSE':
            return
        self.last_xy = xy
        origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv, xy)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv, xy)
        hit = ray_plane_hit(self.center, self.normal, origin, direction)
        if hit is None:
            return
        delta = hit - self.start_hit
        result = self.precision.update((delta.dot(self.u_dir), delta.dot(self.v_dir)), linked_increment(c.scene,e.ctrl), e.shift, 1.0, 0.1)
        if result is None:
            return
        du, dv = result
        if abs(du-self.last_du) < 1e-9 and abs(dv-self.last_dv) < 1e-9:
            return
        self.distance = (du, dv)
        self.applied = True
        delta = self.u_dir * du + self.v_dir * dv
        if not update_edit_preview(self, Matrix.Translation(delta)):
            self.apply(self.meshes, delta,self.update_regions)
        self.last_du, self.last_dv = du, dv
        self.area.header_text_set('Normal Align | %s %s | (%.4g, %.4g) | %d vertices | Release: confirm | Esc: cancel' % (self.orientation_label,self.plane, du, dv, self.vertex_count) + transform_modifier_hint(e) + preview_hint(self))
        self.area.tag_redraw()

    def cleanup(self):
        clear_edit_preview(self)
        try:
            self.area.header_text_set(None)
            self.area.tag_redraw()
        except (ReferenceError, RuntimeError):
            pass

    def cancel(self, c):
        try:
            if getattr(self,'applied',False) and not preview_uncommitted(self):
                self.apply(self.meshes, Vector((0,0,0)))
        except (ReferenceError, RuntimeError):
            pass
        finally:
            self.cleanup()

    def modal(self, c, e):
        if getattr(getattr(self, '_preview', None), 'invalidated', False):
            self.cleanup()
            return {'CANCELLED'}
        try:
            if c.mode != 'EDIT_MESH' or e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE','TAB'} and e.value == 'PRESS'):
                self.cancel(c)
                return {'CANCELLED'}
            if e.type == 'MOUSEMOVE' or e.type in _TRANSFORM_MODIFIER_EVENTS:
                self.drag(c,e)
            elif (e.type == 'LEFTMOUSE' and e.value in {'RELEASE','CLICK'}) or (e.type in {'RET','NUMPAD_ENTER'} and e.value == 'PRESS'):
                if e.type == 'LEFTMOUSE':
                    self.drag(c,e)
                if (not self.applied) or (abs(self.distance[0]) < 1e-9 and abs(self.distance[1]) < 1e-9):
                    self.cancel(c)
                    return {'CANCELLED'}
                commit_edit_preview(self)  # Live translation already updated the mesh.
                self.cleanup()
                self.redo_ready = True
                release_transform_snapshots(self)
                mark_post_commit(c)
                return {'FINISHED'}
            return {'RUNNING_MODAL'}
        except Exception as exc:
            self.cancel(c)
            self.report({'ERROR'}, 'Normal Align: ' + str(exc))
            return {'CANCELLED'}

    def execute(self, c):
        if not self.redo_ready or c.mode != 'EDIT_MESH':
            return {'CANCELLED'}
        meshes = []
        try:
            selected = axis_move_meshes(c)
            if not selected or MESH_OT_normal_align_edit.selection_signature(selected) != self.redo_signature:
                self.report({'WARNING'}, 'The original mesh selection has changed; start a new drag')
                return {'CANCELLED'}
            meshes = expand_linked_snapshots(selected) if self.redo_linked else selected
            u_dir, v_dir = self.plane_vectors()
            self.apply(meshes, u_dir * self.distance[0] + v_dir * self.distance[1])
        except Exception as exc:
            if meshes:
                try:
                    self.apply(meshes, Vector((0,0,0)))
                except (ReferenceError, RuntimeError):
                    pass
            self.report({'ERROR'}, 'Normal Align: ' + str(exc))
            return {'CANCELLED'}
        if c.area:
            c.area.tag_redraw()
        return {'FINISHED'}

    def draw(self, c):
        self.layout.label(text='Move Scope: ' + ('Connected Mesh' if self.redo_linked else 'Selection'))
        self.layout.prop(self, 'plane', expand=True)
        col = self.layout.column(align=True)
        col.prop(self, 'distance', index=0, text=self.plane[0])
        col.prop(self, 'distance', index=1, text=self.plane[1])




def connected_transform_pivot(context, selected=None, selection_cache=None):
    obj = context.active_object
    if context.scene.tool_settings.transform_pivot_point == 'ACTIVE_ELEMENT':
        bm = bmesh.from_edit_mesh(obj.data)
        verts = visible_selected_vertices(obj, bm, selection_cache)
        if verts:
            return obj.matrix_world @ edit_center(context, bm, verts)
    if selected is not None:
        count = sum(len(items) for _,_,_,_,items in selected)
        if count:
            return sum((mat @ co for _,_,mat,_,items in selected for _,co in items), Vector((0,0,0))) / count
    else:
        total, count = Vector((0,0,0)), 0
        for ob in context.objects_in_mode_unique_data:
            if ob.type != 'MESH' or not ob.data.total_vert_sel: continue
            mat = ob.matrix_world
            bm = bmesh.from_edit_mesh(ob.data)
            for v in visible_selected_vertices(ob, bm, selection_cache):
                total += mat @ v.co
                count += 1
        if count:
            return total / count
    return None


def scale_cage_bounds(context, rotation, selected=None, pivot=None, selection_cache=None, expanded=None):
    """Oriented bounds of the visible geometry, plus extents measured from the current selection pivot."""
    selected = axis_move_meshes(context, selection_cache=selection_cache) if selected is None else selected
    if not selected:
        return None
    smart = linked_grab_scope(context.scene)
    meshes = expanded if expanded is not None else (expand_linked_snapshots(selected) if smart else selected)
    pivot = connected_transform_pivot(context, selected) if pivot is None else Vector(pivot)
    if pivot is None:
        return None
    inverse = rotation.transposed()
    lo, hi = [float('inf')]*3, [float('-inf')]*3
    for _, _, mat, _, items in meshes:
        for _, co in items:
            v = inverse @ (mat @ co)
            for i in range(3):
                lo[i] = min(lo[i], v[i]); hi[i] = max(hi[i], v[i])
    if not all(math.isfinite(x) for x in lo+hi):
        return None
    lo_v, hi_v = Vector(lo), Vector(hi)
    center_local = (lo_v + hi_v) * .5
    half = (hi_v - lo_v) * .5
    pivot_local = inverse @ pivot
    anchor_half = Vector((max(abs(lo_v[i] - pivot_local[i]), abs(hi_v[i] - pivot_local[i])) for i in range(3)))
    return {
        'pivot': pivot,
        'center': rotation @ center_local,
        'half': half,
        'anchor_half': anchor_half,
    }


def cage_grip_specs():
    """26 actual bounding-box points: face centers, edge centers, corners."""
    return [(x,y,z) for x in (-1,0,1) for y in (-1,0,1) for z in (-1,0,1) if (x,y,z) != (0,0,0)]


def cage_grip_position(bounds, rotation, signs):
    return bounds['center'] + rotation @ Vector(tuple(bounds['half'][i]*signs[i] for i in range(3)))


def object_cage_grip_pivot(bounds, rotation, signs):
    """Anchor each cage grip to its opposite bounding-box feature.

    Face centers hold the opposite plane fixed, edge centers hold the
    opposite edge fixed, and corners hold the opposite corner fixed.
    This temporary anchor never replaces the remembered face/vertex pivot.
    """
    return cage_grip_position(bounds, rotation, tuple(-sign for sign in signs))


def cage_grip_axes(signs, offset, half):
    """A coincident pivot component cannot be scaled from that grip."""
    if any(signs[i] and half[i] < 1e-8 for i in range(3)):
        return None  # avoid overlapping handles on flat bounds
    active = ''.join(a for i,a in enumerate('XYZ') if signs[i] and abs(offset[i]) > 1e-8)
    if not active:
        return None
    if sum(bool(t) for t in signs) == 3:
        return 'UNIFORM'
    return active


def cage_screen_factors(delta, columns):
    """Damped projected drag fallback for shallow viewing angles."""
    a = columns[0]
    if len(columns) == 1:
        return (delta.dot(a)/max(a.dot(a), 16.0),)
    if len(columns) == 3:
        # Two screen coordinates cannot uniquely specify three factors.
        # Damped minimum-norm solution keeps the fallback stable.
        xx = sum(v[0]*v[0] for v in columns) + 16.0
        yy = sum(v[1]*v[1] for v in columns) + 16.0
        xy = sum(v[0]*v[1] for v in columns)
        det = xx*yy-xy*xy
        u = (yy*delta[0]-xy*delta[1])/det
        v = (xx*delta[1]-xy*delta[0])/det
        return tuple(col[0]*u+col[1]*v for col in columns)
    b = columns[1]
    aa, bb, ab = a.dot(a)+16.0, b.dot(b)+16.0, a.dot(b)
    det = aa*bb-ab*ab
    da, db = delta.dot(a), delta.dot(b)
    return ((bb*da-ab*db)/det, (aa*db-ab*da)/det)


def cage_vertex_factors(axis, grip_offset, target_offset, link_xy=False):
    """Solve constrained scale from the original, signed grip lever arms."""
    if axis == 'XY' and link_xy:
        den = grip_offset.x**2 + grip_offset.y**2
        if den < 1e-16: return None
        factor = (grip_offset.x*target_offset.x + grip_offset.y*target_offset.y)/den
        values = (factor,factor)
    elif axis == 'UNIFORM':
        den = grip_offset.dot(grip_offset)
        if den < 1e-16:
            return None
        values = (grip_offset.dot(target_offset) / den,)
    else:
        indices = ['XYZ'.index(a) for a in axis]
        if any(abs(grip_offset[i]) < 1e-8 for i in indices):
            return None
        values = tuple(target_offset[i] / grip_offset[i] for i in indices)
    if not all(math.isfinite(v) and .001 <= v <= 1000.0 for v in values):
        return None
    return values


GEOMETRY_SNAP_MODES = ('VERTEX','EDGE_MIDPOINT','FACE_CENTER','EDGE')


def configured_geometry_snap_modes(ts):
    elements = set(getattr(ts, 'snap_elements', ())) | set(getattr(ts, 'snap_elements_base', ()))
    if getattr(ts.id_data, 'normal_align_snap_face_center', False): elements.add('FACE_CENTER')
    return tuple(mode for mode in GEOMETRY_SNAP_MODES if mode in elements)


def vertex_snap_enabled(ts):
    return 'VERTEX' in configured_geometry_snap_modes(ts)


def active_geometry_snap_modes(ts, ctrl=False, move=True):
    if bool(ts.use_snap) == bool(ctrl) or (move and not getattr(ts,'use_snap_translate',True)):
        return ()
    return configured_geometry_snap_modes(ts)


def edit_grab_target_mode(preferred, ts, ctrl=False):
    # Native geometry snapping overrides the dedicated surface target only
    # while active; magnet off retains the original Normal Align workflow.
    return 'FACE' if preferred == 'VERTEX' else preferred




def local_screen_projection(region, rv, matrix):
    clip = rv.perspective_matrix @ matrix
    width,height = region.width*.5,region.height*.5
    def project(co):
        v = clip @ Vector((co.x,co.y,co.z,1.0))
        if v.w <= 0.0: return None
        return Vector((width*(1.0+v.x/v.w),height*(1.0+v.y/v.w)))
    return project


class LocalEditSurface:
    """Native BMesh BVH snapshot; only cursor-hit faces enter Python target evaluation.

    Tree lifetime is one operation. Geometry is unchanged topologically during
    the drag; moving faces are rejected even if present in the original BVH.
    """
    def __init__(self, context, meshes, respect_snap=True, repeat_token=None):
        self.entries = []
        self.repeat_token = repeat_token if getattr(normal_align_preferences(context), 'repeat_snap_cache', False) else None
        self.reused_trees = set()
        self.trees = {}
        self.lookup_ready = set()
        self.edited = {ob for ob in context.objects_in_mode if ob.type == 'MESH'}
        moving = {ob.data.as_pointer(): {v for v,_ in items} for ob,_,_,_,items in meshes}
        ts = context.scene.tool_settings
        for ob in context.objects_in_mode_unique_data:
            if ob.type != 'MESH' or not ob.visible_get(): continue
            if respect_snap:
                if ob == context.active_object and not getattr(ts,'use_snap_self',True): continue
                if ob != context.active_object and not getattr(ts,'use_snap_edit',True): continue
                if getattr(ts,'use_snap_selectable',False) and ob.hide_select: continue
            bm = bmesh.from_edit_mesh(ob.data)
            if not len(bm.faces): continue
            mat = ob.matrix_world.copy()
            if abs(mat.to_3x3().determinant()) < 1e-12: continue
            inv = mat.inverted()
            self.entries.append((ob,bm,mat,inv,inv.to_3x3().transposed(),None,moving.get(ob.data.as_pointer(),set())))
        # Never reuse an index across multi-object edits, empty source picks,
        # or a large affected set. Strict identity guards favor cache misses.
        if len(self.entries) != 1 or not (0 < len(self.entries[0][-1]) <= 50000):
            self.repeat_token = None

    def exclude_moving(self, meshes):
        moving = {ob.data.as_pointer(): {v for v,_ in items} for ob,_,_,_,items in meshes}
        self.entries = [(*entry[:-1], moving.get(entry[0].data.as_pointer(),set())) for entry in self.entries]

    @staticmethod
    def stationary(face, excluded):
        return face.is_valid and not face.hide and all(not v.hide and v not in excluded for v in face.verts)

    def _tree(self, key, bm, excluded, *, force=False):
        token = self.repeat_token
        stamp = (len(bm.verts), len(bm.edges), len(bm.faces))
        if token is not None and not force:
            started = perf_counter()
            tree = _repeat_snap.take(key, bm, stamp, excluded, token)
            if tree is not None:
                self.trees[key] = tree
                self.reused_trees.add(key)
                drag_timing('stationary BVH cache hit', started)
                return tree
            if _PROFILE_IDLE:
                print('[Normal Align drag] stationary BVH cache miss: ' + _repeat_snap.last_miss_reason)
        elif token is not None and force and _PROFILE_IDLE:
            print('[Normal Align drag] stationary BVH rebuild: ray intersects previous source geometry')
        started = perf_counter()
        bm.faces.index_update()
        bm.faces.ensure_lookup_table()
        tree = BVHTree.FromBMesh(bm)
        self.trees[key] = tree
        self.reused_trees.discard(key)
        self.lookup_ready.discard(key)
        drag_timing('local BVH build', started)
        if token is not None:
            _repeat_snap.store(key, bm, stamp, excluded, tree, token)
        return tree

    def ray(self, origin, direction, entries=None):
        best = None
        for entry in self.entries if entries is None else entries:
            ob,bm,mat,inv,nm,tree,excluded = entry
            if not bm.is_valid or len(excluded) == len(bm.verts): continue
            # No target faces exist if all vertices belong to the moving patch.
            # Native BVHs are snapshots: retain them only within this drag.
            key = ob.data.as_pointer()
            tree = self.trees.get(key)
            if tree is None:
                tree = self._tree(key, bm, excluded)
            o = inv @ origin
            d = (inv.to_3x3() @ direction).normalized()
            # Skip original source/hidden faces, not the whole edited object.
            # Bound work for pathologically many occluding layers.
            for _ in range(64):
                point,_,index,_ = tree.ray_cast(o,d)
                if point is None or index is None or not 0 <= index < len(bm.faces): break
                if key not in self.lookup_ready:
                    bm.faces.ensure_lookup_table()
                    self.lookup_ready.add(key)
                face = bm.faces[index]
                # A reused snapshot contains old source triangles. Rebuild
                # rather than advancing past them: a coincident stationary
                # face could otherwise be skipped by the ray epsilon.
                if key in self.reused_trees and any(v in excluded for v in face.verts):
                    tree = self._tree(key, bm, excluded, force=True)
                    o = inv @ origin
                    continue
                world = mat @ point
                depth = (world-origin).dot(direction)
                if best is not None and depth > best[3]: break
                if depth >= 0 and self.stationary(face,excluded):
                    best = (ob,face,world,depth,entry)
                    break
                # Float32 BVH coordinates need a magnitude-aware step.
                eps = max(1e-7, max(abs(x) for x in point)*3e-7)
                o = point + d*eps
        return best

    def surface(self, region, rv, xy, mode):
        origin = view3d_utils.region_2d_to_origin_3d(region,rv,xy)
        direction = view3d_utils.region_2d_to_vector_3d(region,rv,xy)
        hit = self.ray(origin,direction)
        if hit is None: return None
        ob,face,point,depth,entry = hit
        _,_,mat,_,nm,_,_ = entry
        coords = [mat @ v.co for v in face.verts]
        normal = (nm @ face.normal).normalized()
        tangent = max((b-a for a,b in zip(coords,coords[1:]+coords[:1])),key=lambda v:v.length_squared)
        if mode in {'EDGE','EDGE_MIDPOINT'}:
            point,edge_tangent = nearest_boundary(point,coords,mode=='EDGE_MIDPOINT')
            if edge_tangent is not None: tangent = edge_tangent
        elif mode == 'FACE_CENTER':
            point = mat @ face.calc_center_median()
        elif mode == 'VERTEX':
            def distance(v):
                sp = view3d_utils.location_3d_to_region_2d(region,rv,mat @ v.co)
                return (sp-Vector(xy)).length_squared if sp is not None else float('inf')
            v = min(face.verts,key=distance)
            point,normal = mat @ v.co,(nm @ v.normal).normalized()
        elif mode == 'SMOOTH':
            n = sum(((nm @ v.normal).normalized()/max((co-point).length,1e-8) for v,co in zip(face.verts,coords)),Vector((0,0,0)))
            if n.length_squared > 1e-12: normal = n.normalized()
        return ob,point,normal,tangent,depth

    def candidates(self, context, event, region, rv, xy, modes, frames, fallback_on_miss):
        radius = (20.0 if frames else 14.0)*max(1.0,context.preferences.system.ui_scale)
        face_normals = frames and context.scene.normal_align_v178_mode == 'FACE'
        hits, seen = [], set()
        origin = view3d_utils.region_2d_to_origin_3d(region,rv,xy)
        direction = view3d_utils.region_2d_to_vector_3d(region,rv,xy)
        def add(mode,frame):
            sp = view3d_utils.location_3d_to_region_2d(region,rv,frame[1])
            if sp is None: return False
            dist = (sp-xy).length_squared; depth = (frame[1]-origin).dot(direction)
            if dist > radius*radius or depth < 0: return False
            hits.append((dist,depth,GEOMETRY_SNAP_MODES.index(mode),mode,frame if frames else frame[1]))
            return True
        # Probe one cursor-sized patch. Collect one-ring neighbors across
        # polygon boundaries, not every linked island or on-screen vertex.
        offsets = ((0,0),(.7,0),(-.7,0),(0,.7),(0,-.7),(.7,.7),(.7,-.7),(-.7,.7),(-.7,-.7))
        local_faces = {}
        ts = context.scene.tool_settings
        entries = [entry for entry in self.entries if
                   (getattr(ts,'use_snap_self',True) if entry[0] == context.active_object else getattr(ts,'use_snap_edit',True))
                   and (not getattr(ts,'use_snap_selectable',False) or not entry[0].hide_select)]
        for dx,dy in offsets:
            sample=xy+Vector((dx,dy))*radius
            ray_o=view3d_utils.region_2d_to_origin_3d(region,rv,sample)
            ray_d=view3d_utils.region_2d_to_vector_3d(region,rv,sample)
            hit=self.ray(ray_o,ray_d,entries)
            if hit is None: continue
            ob,face,_,_,entry=hit
            key=ob.data.as_pointer(),face
            if key in local_faces: continue
            local_faces[key]=entry
        # First record all directly hit faces, then add their neighbors.
        for (mesh_key,face),entry in list(local_faces.items()):
            for edge in face.edges:
                for neighbor in edge.link_faces:
                    if self.stationary(neighbor,entry[-1]): local_faces.setdefault((mesh_key,neighbor),entry)
        for (_,face),entry in local_faces.items():
            ob,_,mat,_,nm,_,excluded=entry
            if 'FACE_CENTER' in modes:
                normal = (nm @ face.normal).normalized()
                add('FACE_CENTER',(ob,mat @ face.calc_center_median(),normal,surface_frame(normal,mat.to_quaternion()).col[0].copy()))
            if 'VERTEX' in modes:
                for v in face.verts:
                    key=(ob.as_pointer(),v,'VERTEX')
                    if key in seen or v.hide or v in excluded: continue
                    seen.add(key)
                    point=mat @ v.co
                    sp=view3d_utils.location_3d_to_region_2d(region,rv,point)
                    if sp is None or (sp-xy).length_squared>radius*radius: continue
                    n=(nm @ (face.normal if face_normals else v.normal)).normalized()
                    t=surface_frame(n,mat.to_quaternion()).col[0].copy() if n.length_squared>1e-12 else mat.to_quaternion() @ Vector((1,0,0))
                    add('VERTEX',(ob,point,n,t))
            for mode in ('EDGE','EDGE_MIDPOINT'):
                if mode not in modes: continue
                for edge in face.edges:
                    key=(ob.as_pointer(),edge,mode)
                    if key in seen or edge.hide or any(v.hide or v in excluded for v in edge.verts): continue
                    seen.add(key)
                    a,b=(mat @ v.co for v in edge.verts)
                    sa=view3d_utils.location_3d_to_region_2d(region,rv,a); sb=view3d_utils.location_3d_to_region_2d(region,rv,b)
                    if sa is None or sb is None or (b-a).length_squared<1e-20 or (segment_point(xy,sa,sb)-xy).length_squared>radius*radius: continue
                    point,sp=screen_edge_point(region,rv,xy,a,b,sa,sb,mode=='EDGE_MIDPOINT')
                    if point is None or sp is None or (sp-xy).length_squared>radius*radius: continue
                    n=(nm @ face.normal).normalized() if face_normals else sum(((nm @ f.normal).normalized() for f in edge.link_faces if self.stationary(f,excluded)),Vector((0,0,0)))
                    add(mode,(ob,point,n.normalized(),(b-a).normalized()))
        ts=context.scene.tool_settings
        # Avoid scene depsgraph/ray queries altogether for a single edited
        # object in Local View (or any viewport with no external meshes).
        if getattr(ts,'use_snap_nonedit',True) and any(ob.type=='MESH' and ob not in self.edited for ob in context.visible_objects):
            for mode in modes:
                for dx,dy in offsets[:5]:
                    sample=xy+Vector((dx,dy))*radius
                    frame=pick(context,event,mode,exclude=self.edited,region=region,rv=rv,window_xy=(sample.x+region.x,sample.y+region.y),fallback_on_miss=fallback_on_miss,edge_screen=mode!='VERTEX',edge_query_xy=xy,external_only=True,normal_mode='FACE' if face_normals else None)
                    if frame is None: continue
                    ob=frame[0]
                    if ob in self.edited or ob.original in self.edited or not ob.visible_get() or (getattr(ts,'use_snap_selectable',False) and ob.hide_select): continue
                    if add(mode,frame) and dx==dy==0: break
        hits.sort(key=lambda row:row[:3])
        return [(mode,frame) for _,_,_,mode,frame in hits]


def local_edit_surface(owner, context):
    cache = getattr(owner,'local_surface',None)
    if cache is None:
        token = getattr(owner, '_repeat_snap_token', None) if getattr(owner, 'redo_linked', False) else None
        cache = owner.local_surface = LocalEditSurface(context,owner.meshes,respect_snap=False,repeat_token=token)
    return cache


class CageVertexTargets:
    """Per-drag screen index of stationary edit vertices; ray-pick other meshes."""
    def __init__(self, context, region, rv, meshes, frames=False):
        self.region, self.rv = region, rv
        self.frames = frames
        self.radius = (20.0 if frames else 14.0) * max(1.0, context.preferences.system.ui_scale)
        self.edited = {ob for ob in context.objects_in_mode if ob.type == 'MESH'}
        moving = {ob.data.as_pointer(): {v for v, _ in items} for ob, _, _, _, items in meshes}
        self.cells = {}
        ts = context.scene.tool_settings
        for ob in context.objects_in_mode_unique_data:
            if ob.type != 'MESH' or not ob.visible_get(): continue
            if ob == context.active_object and not getattr(ts, 'use_snap_self', True): continue
            if ob != context.active_object and not getattr(ts, 'use_snap_edit', True): continue
            if getattr(ts, 'use_snap_selectable', False) and ob.hide_select: continue
            excluded = moving.get(ob.data.as_pointer(), set())
            mat = ob.matrix_world.copy()
            normal_matrix = mat.to_3x3().inverted_safe().transposed()
            rotation = mat.to_quaternion()
            bm = bmesh.from_edit_mesh(ob.data)
            project = local_screen_projection(region,rv,mat)
            for v in bm.verts:
                if v.hide or v in excluded: continue
                screen = project(v.co)
                if screen is None or not (-self.radius <= screen.x <= region.width+self.radius and -self.radius <= screen.y <= region.height+self.radius): continue
                key = self.cell(screen)
                world = mat @ v.co
                # Defer target normals and tangent frames until the cursor
                # is actually close. BMesh references live only in this drag.
                frame = (ob,v,normal_matrix,rotation,excluded) if frames else None
                self.cells.setdefault(key, []).append((screen, world, frame))

    def cell(self, xy):
        return tuple(math.floor(v / self.radius) for v in xy)

    def candidates(self, context, event, xy, fallback_on_miss=False):
        cx, cy = self.cell(xy)
        radius_sq = self.radius ** 2
        candidates = []
        def add(screen, world, frame=None):
            if screen is None: return
            d = (screen - xy).length_squared
            if d <= radius_sq:
                if self.frames and frame is not None and isinstance(frame[1],bmesh.types.BMVert):
                    ob,v,nm,rot,excluded = frame
                    n = nm @ v.normal
                    if context.scene.normal_align_v178_mode == 'FACE':
                        direction = view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
                        normals = [(nm@f.normal).normalized() for f in v.link_faces if LocalEditSurface.stationary(f,excluded)]
                        if normals: n = min(normals,key=lambda normal:normal.dot(direction))
                    if n.length_squared > 1e-12:
                        n.normalize()
                        tangent = surface_frame(n,rot).col[0].copy()
                    else:
                        tangent = rot @ Vector((1,0,0))
                    frame = (ob,world,n,tangent)
                candidates.append((d, world, frame))
        for i in range(cx-1, cx+2):
            for j in range(cy-1, cy+2):
                for screen, world, frame in self.cells.get((i,j), ()):
                    add(screen, world, frame)
        if getattr(context.scene.tool_settings, 'use_snap_nonedit', True):
            # Surface rays avoid indexing every vertex in large external scenes.
            # Probe around the cursor only when the central ray yields no
            # nearby vertex, including just outside a mesh silhouette.
            for dx,dy in ((0,0),(.65,0),(-.65,0),(0,.65),(0,-.65)):
                sample = xy + Vector((dx,dy))*self.radius
                result = pick(context, event, 'VERTEX', exclude=self.edited,
                              region=self.region, rv=self.rv,
                              window_xy=(sample.x+self.region.x, sample.y+self.region.y),
                              fallback_on_miss=fallback_on_miss,normal_mode=context.scene.normal_align_v178_mode if self.frames else None)
                if result is None: continue
                ob, world = result[:2]
                if ob in self.edited or ob.original in self.edited or not ob.visible_get(): continue
                if getattr(context.scene.tool_settings, 'use_snap_selectable', False) and ob.hide_select: continue
                before = len(candidates)
                add(view3d_utils.location_3d_to_region_2d(self.region,self.rv,world), world, result[:4] if self.frames else None)
                if len(candidates) > before and dx == dy == 0: break
        # When screen distances tie, prefer the nearer vertex in view depth.
        origin = view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy)
        direction = view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
        ordered = sorted((item for item in candidates if (item[1]-origin).dot(direction) >= 0), key=lambda x:(x[0],(x[1]-origin).dot(direction)))
        return [frame if self.frames else world for _,world,frame in ordered]


def clipped_edge_interval(a,b,width,height,pad):
    lo,hi = 0.0,1.0
    for i,limit in enumerate((width,height)):
        d = b[i]-a[i]
        if abs(d)<1e-12:
            if not -pad <= a[i] <= limit+pad: return None
            continue
        x,y = sorted(((-pad-a[i])/d,(limit+pad-a[i])/d))
        lo,hi = max(lo,x),min(hi,y)
        if lo>hi: return None
    return lo,hi


class EdgeSnapTargets:
    """Immutable stationary edit edges, indexed once per drag in screen cells."""
    def __init__(self,context,region,rv,meshes,frames=False):
        self.region,self.rv,self.frames = region,rv,frames
        self.radius = (20.0 if frames else 14.0)*max(1.0,context.preferences.system.ui_scale)
        self.edited = {ob for ob in context.objects_in_mode if ob.type=='MESH'}
        self.cells = {}
        moving = {ob.data.as_pointer():{v for v,_ in items} for ob,_,_,_,items in meshes}
        ts = context.scene.tool_settings
        for ob in context.objects_in_mode_unique_data:
            if ob.type!='MESH' or not ob.visible_get(): continue
            if ob==context.active_object and not getattr(ts,'use_snap_self',True): continue
            if ob!=context.active_object and not getattr(ts,'use_snap_edit',True): continue
            if getattr(ts,'use_snap_selectable',False) and ob.hide_select: continue
            excluded = moving.get(ob.data.as_pointer(),set())
            mat=ob.matrix_world.copy(); nm=mat.to_3x3().inverted_safe().transposed()
            bm=bmesh.from_edit_mesh(ob.data)
            project=local_screen_projection(region,rv,mat)
            projected={}
            for edge in bm.edges:
                if edge.hide or any(v.hide or v in excluded for v in edge.verts): continue
                for v in edge.verts:
                    if v not in projected:
                        w=mat@v.co
                        projected[v]=(w,project(v.co))
                (a,sa),(b,sb)=(projected[v] for v in edge.verts)
                if sa is None or sb is None or (b-a).length_squared<1e-20: continue
                interval=clipped_edge_interval(sa,sb,region.width,region.height,self.radius)
                if interval is None: continue
                record=(ob,a,b,sa,sb,edge,nm,excluded)
                lo,hi=interval; delta=sb-sa
                steps=max(1,math.ceil(delta.length*(hi-lo)/self.radius))
                keys={self.cell(sa+delta*(lo+(hi-lo)*i/steps)) for i in range(steps+1)}
                for key in keys: self.cells.setdefault(key,[]).append(record)

    def cell(self,xy):
        return tuple(math.floor(v/self.radius) for v in xy)

    def candidates(self,context,event,xy,mode,fallback_on_miss=False):
        cx,cy=self.cell(xy); results=[]; seen=set()
        origin=view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy)
        direction=view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
        def add(frame,sp):
            if sp is None: return False
            d=(sp-xy).length_squared; depth=(frame[1]-origin).dot(direction)
            if d>self.radius**2 or depth<0: return False
            results.append((d,depth,frame)); return True
        for i in range(cx-2,cx+3):
            for j in range(cy-2,cy+3):
                for record in self.cells.get((i,j),()):
                    if id(record) in seen: continue
                    seen.add(id(record))
                    ob,a,b,sa,sb,edge,nm,excluded=record
                    # Cheap 2D radius rejection before any ray/normal math.
                    if (segment_point(xy,sa,sb)-xy).length_squared > self.radius**2: continue
                    point,sp=screen_edge_point(self.region,self.rv,xy,a,b,sa,sb,mode=='EDGE_MIDPOINT')
                    if point is None or sp is None or (sp-xy).length_squared > self.radius**2: continue
                    n=Vector((0,0,0)); t=(b-a).normalized()
                    if self.frames:
                        normals = [(nm@face.normal).normalized() for face in edge.link_faces if LocalEditSurface.stationary(face,excluded)]
                        if normals and context.scene.normal_align_v178_mode == 'FACE':
                            n = min(normals,key=lambda normal:normal.dot(direction))
                        else:
                            for normal in normals: n += normal
                        if n.length_squared>1e-12: n.normalize()
                    add((ob,point,n,t),sp)
        ts=context.scene.tool_settings
        if getattr(ts,'use_snap_nonedit',True):
            for dx,dy in ((0,0),(.65,0),(-.65,0),(0,.65),(0,-.65)):
                sample=xy+Vector((dx,dy))*self.radius
                frame=pick(context,event,mode,exclude=self.edited,region=self.region,rv=self.rv,
                           window_xy=(sample.x+self.region.x,sample.y+self.region.y),fallback_on_miss=fallback_on_miss,edge_screen=True,edge_query_xy=xy,normal_mode=context.scene.normal_align_v178_mode if self.frames else None)
                if frame is None: continue
                ob,point=frame[:2]
                if ob in self.edited or ob.original in self.edited or not ob.visible_get(): continue
                if getattr(ts,'use_snap_selectable',False) and ob.hide_select: continue
                if add(frame,view3d_utils.location_3d_to_region_2d(self.region,self.rv,point)) and dx==dy==0: break
        results.sort(key=lambda item:item[:2])
        return [frame if self.frames else frame[1] for _,_,frame in results]


def geometry_snap_candidates(owner,context,event,xy,modes,frames=False,fallback_on_miss=False):
    """Merge enabled target types by projected distance, using lazy drag caches."""
    if context.scene.normal_align_edit_local_search:
        return local_edit_surface(owner,context).candidates(context,event,owner.region,owner.rv,xy,modes,frames,fallback_on_miss)
    candidates=[]
    for mode in modes:
        if mode=='FACE_CENTER':
            hits=[hit for _,hit in local_edit_surface(owner,context).candidates(context,event,owner.region,owner.rv,xy,(mode,),frames,fallback_on_miss)]
        elif mode=='VERTEX':
            if owner.vertex_targets is None:
                owner.vertex_targets=CageVertexTargets(context,owner.region,owner.rv,owner.meshes,frames=frames)
            hits=owner.vertex_targets.candidates(context,event,xy,fallback_on_miss=fallback_on_miss)
        else:
            if getattr(owner,'edge_targets',None) is None:
                owner.edge_targets=EdgeSnapTargets(context,owner.region,owner.rv,owner.meshes,frames=frames)
            hits=owner.edge_targets.candidates(context,event,xy,mode,fallback_on_miss=fallback_on_miss)
        for hit in hits:
            point=hit[1] if frames else hit
            screen=view3d_utils.location_3d_to_region_2d(owner.region,owner.rv,point)
            if screen is not None: candidates.append(((screen-xy).length_squared,GEOMETRY_SNAP_MODES.index(mode),mode,hit))
    candidates.sort(key=lambda row:row[:2])
    return [(mode,hit) for _,_,mode,hit in candidates]


class MESH_OT_normal_align_duplicate_connected(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_duplicate_connected'
    bl_label = 'Duplicate Connected Mesh'
    bl_description = 'Duplicate all visible connected islands touched by the selection; select the copies for placement (default shortcut: Ctrl+D with Normal Align active)'
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH' and context.active_object is not None

    def execute(self, context):
        plans = []
        for ob in context.objects_in_mode_unique_data:
            if ob.type != 'MESH': continue
            bm = bmesh.from_edit_mesh(ob.data)
            seeds = [v for v in bm.verts if v.select and not v.hide]
            if not seeds: continue
            verts = linked_visible_vertices(seeds)
            edges = {e for v in verts for e in v.link_edges if not e.hide and all(w in verts for w in e.verts)}
            faces = {f for v in verts for f in v.link_faces if not f.hide and all(w in verts for w in f.verts) and all(e in edges for e in f.edges)}
            plans.append((ob, bm, list(verts)+list(edges)+list(faces)))
        if not plans:
            self.report({'WARNING'}, 'Select a vertex, edge or face first')
            return {'CANCELLED'}
        copies = []
        try:
            for ob, bm, geom in plans:
                result = bmesh.ops.duplicate(bm, geom=geom)
                original = set(geom)
                new = [el for el in result['geom'] if el not in original]
                if not new: raise RuntimeError('No duplicate geometry returned')
                copies.append((ob,bm,new))
        except Exception as exc:
            # Roll back copies already created, before changing selection.
            for ob,bm,new in copies:
                verts = [v for v in new if isinstance(v,bmesh.types.BMVert) and v.is_valid]
                bmesh.ops.delete(bm,geom=verts,context='VERTS')
                bmesh.update_edit_mesh(ob.data,loop_triangles=True,destructive=True)
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        for ob,bm,new in copies:
            bm.select_history.clear()
            for seq in (bm.faces,bm.edges,bm.verts):
                for el in seq:
                    if el.select: el.select = False
            for el in new:
                el.select = True
            bm.select_flush_mode()
            faces = [f for f in new if isinstance(f,bmesh.types.BMFace) and f.select]
            bm.faces.active = faces[0] if faces else None
            mode = context.scene.tool_settings.mesh_select_mode
            for enabled, typ in ((mode[2],bmesh.types.BMFace),(mode[1],bmesh.types.BMEdge),(mode[0],bmesh.types.BMVert)):
                if enabled:
                    active = next((el for el in new if isinstance(el,typ) and el.select),None)
                    if active is not None:
                        bm.select_history.add(active)
                        break
            bm.normal_update()
            bmesh.update_edit_mesh(ob.data,loop_triangles=True,destructive=True)
        self.report({'INFO'}, 'Connected mesh duplicated in place; drag the copy to position it')
        if context.area: context.area.tag_redraw()
        return {'FINISHED'}


def shape_scale_factors(axis, factor, factor_v=1.0, factor_w=1.0):
    if axis == 'UNIFORM':
        return (factor, factor, factor)
    if axis == 'XYZ':
        return (factor, factor_v, factor_w)
    factors = [1.0]*3
    factors['XYZ'.index(axis[0])] = factor
    if axis in {'XY','YZ','XZ'}:
        factors['XYZ'.index(axis[1])] = factor_v
    return tuple(factors)


class EditCageDrag:
    """Freeze the opposite bounding feature and the grip frame for a drag."""

    def __init__(self, context, basis, bounds, signs, region, rv, start):
        self.region, self.rv = region, rv
        self.grip = cage_grip_position(bounds, basis, signs)
        self.pivot = object_cage_grip_pivot(bounds, basis, signs)
        self.offset = basis.transposed() @ (self.grip - self.pivot)
        self.axis = cage_grip_axes(signs, self.offset, bounds['half'])
        if self.axis is None:
            raise ValueError('Cage grip has a degenerate bounding extent')
        if self.axis == 'UNIFORM' and not context.scene.normal_align_edit_lock_corners:
            self.axis = 'XYZ'
        self.link = self.axis == 'XY' and context.scene.normal_align_cage_link_xy
        self.view_normal = (rv.view_rotation @ Vector((0,0,1))).normalized()
        if self.axis == 'UNIFORM':
            self.levers = [self.grip - self.pivot]
        elif self.link:
            self.levers = [basis @ Vector((self.offset.x, self.offset.y, 0))]
        else:
            self.levers = [basis.col['XYZ'.index(a)] * self.offset['XYZ'.index(a)] for a in self.axis]
        screen = view3d_utils.location_3d_to_region_2d(region, rv, self.grip)
        if screen is None:
            raise ValueError('Cage grip is outside the view')
        self.columns = []
        for lever in self.levers:
            tip = view3d_utils.location_3d_to_region_2d(region, rv, self.grip + lever)
            self.columns.append(tip-screen if tip is not None else Vector((0,0)))
        if len(self.columns) == 1 and self.columns[0].length < 2.0:
            self.columns[0] = Vector((0,64))
        self.start = start.copy()
        self.ray_start = self.parameters(start)
        self.last = (0.,) * len(self.columns)
        self.rebase = None

    def parameters(self, xy):
        origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv, xy)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv, xy)
        return cage_ray_parameters(self.grip, self.levers, origin, direction, self.view_normal)

    def raw(self, xy):
        if self.ray_start is not None:
            params = self.parameters(xy)
            if params is not None:
                self.last = tuple(a-b for a,b in zip(params, self.ray_start))
                return self.last
            self.rebase = (xy.copy(), self.last)
            self.ray_start = None
            return self.last
        start, base = self.rebase if self.rebase is not None else (self.start, (0.,)*len(self.columns))
        self.last = tuple(a+b for a,b in zip(base, cage_screen_factors(xy-start, self.columns)))
        return self.last

    def linked_values(self, values):
        return (values[0], values[0]) if self.link else tuple(values)


class MESH_OT_normal_align_shape_transform(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_shape_transform'
    bl_label = 'Normal Align Rotate / Scale'
    bl_description = 'Rotate or scale the connected mesh around the selection pivot'
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    operation: EnumProperty(name='Transform', items=[('ROTATE','Rotate','Rotate around axis'),('SCALE','Scale','Scale along axis')], default='ROTATE', options={'SKIP_SAVE'})
    axis: EnumProperty(name='Axis', items=[(a,a,'Gizmo '+a+' axis') for a in 'XYZ']+[('VIEW','View','View axis'),('UNIFORM','XYZ','Uniform scale')]+[(a,a,'Scale in the '+a+' plane') for a in ('XY','XZ','YZ')]+[('XYZ','XYZ Free','Independent three-axis cage scale')], default='X', options={'SKIP_SAVE'})
    angle: FloatProperty(name='Angle', subtype='ANGLE', default=0.0, options={'SKIP_SAVE'})
    factor: FloatProperty(name='Scale', default=1.0, min=0.001, max=1000.0, options={'SKIP_SAVE'})
    factor_v: FloatProperty(name='Second Axis Scale', default=1.0, min=0.001, max=1000.0, options={'SKIP_SAVE'})
    factor_w: FloatProperty(name='Third Axis Scale', default=1.0, min=0.001, max=1000.0, options={'SKIP_SAVE'})
    redo_ready: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_linked: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    redo_signature: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    redo_center: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_view_axis: FloatVectorProperty(size=3, default=(0,0,1), options={'HIDDEN','SKIP_SAVE'})
    cage_grab: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    cage_signs: FloatVectorProperty(size=3, default=(0,0,0), options={'HIDDEN','SKIP_SAVE'})

    @classmethod
    def poll(cls,c):
        return c.mode == 'EDIT_MESH' and c.active_object is not None and c.area is not None and c.area.type == 'VIEW_3D'

    def direction(self):
        if self.axis in {'VIEW','UNIFORM'}: return Vector(self.redo_view_axis).normalized()
        return Quaternion(self.redo_basis).normalized().to_matrix().col['XYZ'.index(self.axis[0])].copy()

    def world_transform(self, identity=False):
        pivot = Vector(self.redo_center)
        if identity:
            transform = Matrix.Identity(4)
        elif self.operation == 'ROTATE':
            transform = Quaternion(self.direction(), self.angle).to_matrix().to_4x4()
        else:
            basis = Quaternion(self.redo_basis).normalized().to_matrix()
            factors = shape_scale_factors(self.axis,self.factor,self.factor_v,self.factor_w)
            transform = (basis @ Matrix.Diagonal(Vector(factors)) @ basis.transposed()).to_4x4()
        return Matrix.Translation(pivot) @ transform @ Matrix.Translation(-pivot)

    def apply(self, meshes, identity=False, regions=None):
        MESH_OT_normal_align_edit.transform_meshes(meshes,self.world_transform(identity))
        for ob,bm,_,_,originals in meshes:
            if bm.is_valid:
                region = regions.get(ob.as_pointer()) if regions is not None else None
                whole = refresh_affected_normals(bm,originals,region)
                bmesh.update_edit_mesh(ob.data,loop_triangles=not whole or regions is None,destructive=False)

    def mouse(self,e):
        return Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))

    def ray(self,xy):
        return (view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy),view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy))

    def rotation_vector(self,xy):
        o,d = self.ray(xy)
        if abs(d.dot(self.normal)) < 0.12: return None
        hit = ray_plane_hit(self.pivot,self.normal,o,d)
        if hit is None: return None
        v = hit-self.pivot
        return v.normalized() if v.length > 1e-8 else None

    def invoke(self,c,e):
        self.redo_ready = False
        self.angle,self.factor,self.factor_v,self.factor_w = 0.0,1.0,1.0,1.0
        self.area,self.region,self.rv = c.area,c.region,c.region_data
        if self.region is None or self.region.type != 'WINDOW' or self.rv is None: return {'CANCELLED'}
        try:
            setup_started = perf_counter()
            selection_cache = {}
            selected = axis_move_meshes(c, selection_cache=selection_cache)
            if not selected: return {'CANCELLED'}
            drag_timing('transform selection', setup_started)
            signature_started = perf_counter()
            self.redo_signature = MESH_OT_normal_align_edit.selection_signature(selected)
            drag_timing('redo signature', signature_started)
            self.redo_linked = linked_grab_scope(c.scene)
            self.redo_basis = edit_gizmo_rotation(c, selection_cache).to_quaternion().normalized()
            self.orientation_label = edit_gizmo_orientation_label(c)
            self.redo_view_axis = self.rv.view_rotation @ Vector((0,0,1))
            self.pivot = connected_transform_pivot(c,selected,selection_cache)
            if self.pivot is None: return {'CANCELLED'}
            self.meshes = expand_linked_snapshots(selected) if self.redo_linked else selected
            self.is_cage_drag = self.operation == 'SCALE' and self.cage_grab
            self.start = self.mouse(e)
            self.cage_drag = None
            if self.is_cage_drag:
                basis = Quaternion(self.redo_basis).to_matrix()
                bounds = scale_cage_bounds(c, basis, selected, self.pivot, expanded=self.meshes)
                if bounds is None: return {'CANCELLED'}
                self.cage_drag = EditCageDrag(c, basis, bounds, self.cage_signs, self.region, self.rv, self.start)
                self.pivot = self.cage_drag.pivot
                self.grip = self.cage_drag.grip
                self.grip_offset = self.cage_drag.offset
                self.axis = self.cage_drag.axis
            self.planar_scale = self.operation == 'SCALE' and self.axis in {'XY','YZ','XZ'}
            self.link_xy = self.is_cage_drag and self.cage_drag.link
            if self.planar_scale and not self.is_cage_drag:
                bounds = scale_cage_bounds(c, Quaternion(self.redo_basis).to_matrix(), selected, self.pivot, expanded=self.meshes)
                if bounds is None: return {'CANCELLED'}
                self.half = bounds['anchor_half']
            self.redo_center = self.pivot
            self.normal = self.direction()
            self.update_regions = transform_update_regions(self.meshes)
            self.start = self.mouse(e)
            self.last_xy = self.start.copy()
            self.screen = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot)
            if self.screen is None: return {'CANCELLED'}
            self.unit = (view3d_utils.region_2d_to_location_3d(self.region,self.rv,self.screen+Vector((64,0)),self.pivot)-self.pivot).length
            if self.unit < 1e-12: return {'CANCELLED'}
            tip = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot+self.normal*self.unit)
            projected = tip-self.screen if tip is not None else Vector((0,0))
            self.screen_dir = projected.normalized() if projected.length > 2 else Vector((0,1))
            if self.operation == 'SCALE' and self.axis == 'UNIFORM':
                radial = self.start-self.screen
                self.screen_dir = radial.normalized() if radial.length > 2 else Vector((1,0))
            self.scale_denominator = max(abs((self.start-self.screen).dot(self.screen_dir)),20.0)
            if self.planar_scale and not self.is_cage_drag:
                basis = Quaternion(self.redo_basis).to_matrix()
                i,j = ('XYZ'.index(a) for a in self.axis)
                if min(self.half[i], self.half[j]) < 1e-8: return {'CANCELLED'}
                self.scale_u = basis.col[i].copy()
                self.scale_v = basis.col[j].copy()
                self.scale_n = self.scale_u.cross(self.scale_v).normalized()
                o,d = self.ray(self.start)
                if abs(d.dot(self.scale_n)) < .10: return {'CANCELLED'}
                self.scale_start_hit = ray_plane_hit(self.pivot,self.scale_n,o,d)
                if self.scale_start_hit is None: return {'CANCELLED'}
            self.last_vector = self.rotation_vector(self.start) if self.operation == 'ROTATE' else None
            self.rotate_fallback = self.last_vector is None
            self.raw_angle = 0.0
            self.precision = TransformPrecision((0.,)*len(self.cage_drag.levers) if self.is_cage_drag else ((0.,0.) if self.planar_scale else (0.,)))
            self.applied = False
            init_edit_preview(self,c)
            drag_timing('constrained transform startup', setup_started)
            self.vertex_targets = None
            self.edge_targets = self.local_surface = None
            self.vertex_snap_active = False
            c.window_manager.modal_handler_add(self)
            self.area.header_text_set('Normal Align | '+self.operation.title()+' '+(self.orientation_label+' ' if self.axis != 'VIEW' else '')+self.axis+' | Release: confirm | Esc: cancel')
            return {'RUNNING_MODAL'}
        except Exception as exc:
            self.report({'WARNING'},str(exc))
            return {'CANCELLED'}

    def vertex_snap(self,c,e,xy):
        if c.scene.normal_align_transform_only or linked_step_mode(c.scene): return None
        ts = c.scene.tool_settings
        modes = active_geometry_snap_modes(ts,e.ctrl,move=False)
        if not modes: return None
        basis = Quaternion(self.redo_basis).normalized().to_matrix()
        for mode,target in geometry_snap_candidates(self,c,e,xy,modes):
            values = cage_vertex_factors(self.axis,self.grip_offset,basis.transposed() @ (target-self.pivot),self.link_xy)
            if values is not None:
                self.cage_snap_mode = mode
                return values
        return None

    def drag(self,c,e):
        xy = self.mouse(e)
        if xy == self.last_xy and e.type not in _TRANSFORM_MODIFIER_EVENTS and e.type != 'LEFTMOUSE': return
        prev = self.last_xy.copy()
        self.last_xy = xy
        if self.operation == 'SCALE':
            if self.is_cage_drag:
                raw = self.cage_drag.raw(xy)
            elif self.planar_scale:
                o,d = self.ray(xy)
                if abs(d.dot(self.scale_n)) < .10: return
                hit = ray_plane_hit(self.pivot,self.scale_n,o,d)
                if hit is None: return
                delta = hit-self.scale_start_hit
                i,j = ('XYZ'.index(a) for a in self.axis)
                raw = (delta.dot(self.scale_u)/self.half[i], delta.dot(self.scale_v)/self.half[j])
            else:
                raw = ((xy-self.start).dot(self.screen_dir)/self.scale_denominator,)
            result = self.precision.update(raw, linked_increment(c.scene,e.ctrl), e.shift, 0.1, 0.01)
            if result is None: return
            values = tuple(max(.001,min(1000.,1.+v)) for v in result)
            if self.is_cage_drag: values = self.cage_drag.linked_values(values)
            snapped = self.vertex_snap(c,e,xy) if self.is_cage_drag else None
            was_snapped = self.vertex_snap_active
            self.vertex_snap_active = snapped is not None
            if snapped is not None: values = snapped
            factors = tuple(values) + (1.,)*(3-len(values))
            if all(abs(x-y)<1e-9 for x,y in zip(factors,(self.factor,self.factor_v,self.factor_w))) and was_snapped == self.vertex_snap_active: return
            self.factor,self.factor_v,self.factor_w = factors
        else:
            v = None if self.rotate_fallback else self.rotation_vector(xy)
            if v is not None and self.last_vector is not None:
                self.raw_angle += math.atan2(self.normal.dot(self.last_vector.cross(v)),self.last_vector.dot(v))
                self.last_vector = v
            else:
                self.rotate_fallback = True
                tangent = Vector((-self.screen_dir.y,self.screen_dir.x))
                self.raw_angle += (xy-prev).dot(tangent)/64.0
            result = self.precision.update((self.raw_angle,), linked_increment(c.scene,e.ctrl), e.shift, math.radians(5.0), math.radians(1.0))
            if result is None: return
            if abs(result[0]-self.angle)<1e-9: return
            self.angle = result[0]
        self.applied = True
        if not update_edit_preview(self, self.world_transform()):
            self.apply(self.meshes,regions=self.update_regions)
        amount = ('%.2f°' % math.degrees(self.angle)) if self.operation == 'ROTATE' else (' / '.join('%.4f'%v for v in (self.factor,self.factor_v,self.factor_w)[:3 if self.axis=='XYZ' else 2 if self.planar_scale else 1]))
        self.area.header_text_set('Normal Align | '+self.operation.title()+' '+(self.orientation_label+' ' if self.axis != 'VIEW' else '')+self.axis+' | '+amount+' | Release: confirm | Esc: cancel'+(' | '+{'VERTEX':'Vertex','EDGE':'Edge','EDGE_MIDPOINT':'Edge Center','FACE_CENTER':'Face Center'}[self.cage_snap_mode]+' snap' if self.vertex_snap_active else transform_modifier_hint(e)) + preview_hint(self))
        self.area.tag_redraw()

    def cleanup(self):
        clear_edit_preview(self)
        self.cage_drag = None
        self.vertex_targets = self.edge_targets = self.local_surface = None
        try:
            self.area.header_text_set(None)
            self.area.tag_redraw()
        except (ReferenceError,RuntimeError): pass

    def cancel(self,c):
        try:
            if getattr(self,'applied',False) and not preview_uncommitted(self): self.apply(self.meshes,True)
        finally:
            self.cleanup()

    def modal(self,c,e):
        if getattr(getattr(self, '_preview', None), 'invalidated', False):
            self.cleanup()
            return {'CANCELLED'}
        try:
            if c.mode != 'EDIT_MESH' or e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE','TAB'} and e.value == 'PRESS'):
                self.cancel(c); return {'CANCELLED'}
            if e.type == 'MOUSEMOVE' or e.type in _TRANSFORM_MODIFIER_EVENTS: self.drag(c,e)
            elif (e.type == 'LEFTMOUSE' and e.value in {'RELEASE','CLICK'}) or (e.type in {'RET','NUMPAD_ENTER'} and e.value == 'PRESS'):
                if e.type == 'LEFTMOUSE': self.drag(c,e)
                if not self.applied or (abs(self.angle)<1e-9 and abs(self.factor-1)<1e-9 and abs(self.factor_v-1)<1e-9 and abs(self.factor_w-1)<1e-9):
                    self.cancel(c); return {'CANCELLED'}
                if not commit_edit_preview(self): finalize_live_shape(self.meshes, self.world_transform(), self.update_regions)
                self.redo_ready = True
                self.cleanup(); release_transform_snapshots(self); mark_post_commit(c); return {'FINISHED'}
            return {'RUNNING_MODAL'}
        except Exception as exc:
            try: self.cancel(c)
            except Exception: pass
            self.report({'ERROR'},'Normal Align: '+str(exc)); return {'CANCELLED'}

    def execute(self,c):
        if not self.redo_ready or c.mode != 'EDIT_MESH': return {'CANCELLED'}
        meshes = []
        try:
            selected = axis_move_meshes(c)
            if not selected or MESH_OT_normal_align_edit.selection_signature(selected) != self.redo_signature:
                self.report({'WARNING'},'The original mesh selection has changed; start a new drag'); return {'CANCELLED'}
            meshes = expand_linked_snapshots(selected) if self.redo_linked else selected
            self.apply(meshes)
        except Exception as exc:
            if meshes:
                try: self.apply(meshes,True)
                except Exception: pass
            self.report({'ERROR'},str(exc)); return {'CANCELLED'}
        if c.area: c.area.tag_redraw()
        return {'FINISHED'}

    def draw(self,c):
        self.layout.label(text='Move Scope: '+('Connected Mesh' if self.redo_linked else 'Selection'))
        self.layout.label(text=self.operation.title()+' / '+self.axis)
        if self.operation == 'ROTATE':
            self.layout.prop(self,'angle')
        elif self.axis in {'XY','XZ','YZ','XYZ'}:
            self.layout.prop(self,'factor',text=self.axis[0]+' Scale')
            self.layout.prop(self,'factor_v',text=self.axis[1]+' Scale')
            if self.axis=='XYZ': self.layout.prop(self,'factor_w',text='Z Scale')
        else:
            self.layout.prop(self,'factor')


_OBJECT_FACE_ANCHOR = '_normal_align_grabbed_face_v1'
_OBJECT_ANCHOR_GRAB = '_normal_align_anchor_grab'
_OBJECT_PIVOT_FLIPPED = '_normal_align_opposite_pivot_v1'


_OBJECT_GRAB_MODES = ('SURFACE', 'VERTEX', 'ORIGIN', 'FACE', 'BOUNDS')
_OBJECT_ORIGIN_FLIP_AXIS = '_normal_align_origin_flip_axis_v1'


def pivot_key(base, grab):
    return base + '_' + grab.lower()


def object_pivot_keys():
    return (_OBJECT_FACE_ANCHOR, _OBJECT_ANCHOR_GRAB, _OBJECT_PIVOT_FLIPPED, _OBJECT_ORIGIN_FLIP_AXIS) + tuple(
        pivot_key(base, mode) for mode in _OBJECT_GRAB_MODES
        for base in (_OBJECT_FACE_ANCHOR, _OBJECT_PIVOT_FLIPPED))


def snapshot_object_pivots(obj):
    result = {}
    for key in object_pivot_keys():
        if key in obj:
            value = obj[key]
            result[key] = value if isinstance(value, (str, bool, int)) else list(value)
    return result


def restore_object_pivots(obj, snapshot):
    for key in object_pivot_keys():
        if key in snapshot:
            obj[key] = snapshot[key]
        elif key in obj:
            del obj[key]


def stored_object_anchor(obj, grab):
    key = pivot_key(_OBJECT_FACE_ANCHOR, grab)
    if key in obj:
        return obj[key]
    if obj.get(_OBJECT_ANCHOR_GRAB, 'FACE') == grab:
        return obj.get(_OBJECT_FACE_ANCHOR)
    return None


def copy_opposite_pivot(obj, grab, up_axis=None):
    if grab == 'ORIGIN' and up_axis is not None and obj.get(_OBJECT_ORIGIN_FLIP_AXIS, up_axis) != up_axis:
        return False
    key = pivot_key(_OBJECT_PIVOT_FLIPPED, grab)
    if key in obj:
        value = obj[key]
    elif (pivot_key(_OBJECT_FACE_ANCHOR, grab) not in obj and
          obj.get(_OBJECT_ANCHOR_GRAB, 'FACE') == grab):
        value = obj.get(_OBJECT_PIVOT_FLIPPED, False)
    else:
        value = False
    if isinstance(value, (bool, int)):
        return bool(value)
    try:
        point = list(value)
        return point if len(point) == 3 and all(math.isfinite(x) for x in point) else False
    except (TypeError, ValueError):
        return False


def restore_opposite_pivot(obj, grab, value, up_axis=None):
    # Explicit False shadows any legacy flip without deleting other modes.
    obj[pivot_key(_OBJECT_PIVOT_FLIPPED, grab)] = value if value else False
    if grab == 'ORIGIN':
        if value and up_axis is not None:
            obj[_OBJECT_ORIGIN_FLIP_AXIS] = up_axis
        elif not value and _OBJECT_ORIGIN_FLIP_AXIS in obj:
            del obj[_OBJECT_ORIGIN_FLIP_AXIS]


def invertible_object_matrix(matrix):
    # An absolute determinant rejects perfectly valid small-scale objects.
    # Test the normalized axes instead, retaining rejection of singular TRS.
    linear = matrix.to_3x3()
    lengths = [linear.col[i].length for i in range(3)]
    if any(not math.isfinite(n) or n < 1e-12 for n in lengths):
        return False
    a, b, c = (linear.col[i] / lengths[i] for i in range(3))
    return abs(a.dot(b.cross(c))) > 1e-7


def remember_object_face(obj, original, point, normal, tangent, grab='FACE'):
    """Store the grabbed surface in mesh-local space as part of the undoable operation."""
    linear = original.to_3x3()
    if not invertible_object_matrix(original) or not obj.is_editable:
        return False
    local_point = original.inverted() @ Vector(point)
    local_normal = (linear.transposed() @ Vector(normal)).normalized()
    local_tangent = (linear.inverted() @ Vector(tangent)).normalized()
    if local_normal.length < 1e-8 or local_tangent.length < 1e-8:
        return False
    stored = list(local_point) + list(local_normal) + list(local_tangent)
    if not all(math.isfinite(v) for v in stored):
        return False
    if grab not in _OBJECT_GRAB_MODES:
        return False
    # Object Origin derives its frame from the configured signed up axis.
    # A direct grab starts unflipped, without affecting other grab modes.
    if grab != 'ORIGIN':
        obj[pivot_key(_OBJECT_FACE_ANCHOR, grab)] = stored
    restore_opposite_pivot(obj, grab, False)
    return True


def stable_local_face_axis(values):
    """Remove tiny ray/transform round-off from genuinely axial face directions.

    Never quantize an intentionally oblique face or edge heading.
    """
    v = Vector(values).normalized()
    i = max(range(3), key=lambda j: abs(v[j]))
    if v.length_squared > 0.0 and sum(v[j]**2 for j in range(3) if j != i) <= 1e-10:
        axial = Vector((0.0, 0.0, 0.0))
        axial[i] = 1.0 if v[i] >= 0.0 else -1.0
        return axial
    return v


def object_origin_frame(obj, up_axis):
    world = obj.matrix_world
    if not invertible_object_matrix(world):
        return None
    axis = Vector({'+X': (1,0,0), '-X': (-1,0,0), '+Y': (0,1,0), '-Y': (0,-1,0), '+Z': (0,0,1), '-Z': (0,0,-1)}.get(up_axis, (0,0,1)))
    basis = world.to_quaternion().normalized().to_matrix()
    tangent = Vector((0,1,0)) if abs(axis[0]) > .5 else Vector((1,0,0))
    return world.translation.copy(), edge_frame(basis @ axis, basis @ tangent)


def object_grabbed_face_frame(context):
    """Return the selected grab mode's remembered local contact and world frame."""
    obj = context.active_object
    scene = context.scene
    if obj is None or obj.type != 'MESH' or not scene.normal_align_object_combined:
        return None
    grab = scene.normal_align_v178_grab
    if grab == 'ORIGIN':
        return object_origin_frame(obj, scene.normal_align_v180_up_axis)
    stored = stored_object_anchor(obj, grab)
    if stored is None or len(stored) != 9 or not all(math.isfinite(v) for v in stored):
        return None
    world = obj.matrix_world
    linear = world.to_3x3()
    if not invertible_object_matrix(world):
        return None
    local_normal = stable_local_face_axis(stored[3:6])
    local_tangent = stable_local_face_axis(stored[6:9])
    normal = linear.inverted().transposed() @ local_normal
    tangent = linear @ local_tangent
    if normal.length < 1e-8 or tangent.length < 1e-8:
        return None
    return world @ Vector(stored[:3]), edge_frame(normal, tangent)


def opposite_face_pivot(frame, bounds):
    """Center of the negative-Z bounding face; preserve X heading, reverse Y/Z."""
    point, basis = frame
    center = bounds['center'] - basis.col[2] * bounds['half'].z
    return center, edge_frame(-basis.col[2], basis.col[0])


def object_transform_face_frame(context):
    """Effective face frame, independent of the original grabbed contact."""
    face = object_grabbed_face_frame(context)
    if face is None:
        return None
    obj = context.active_object
    flipped = copy_opposite_pivot(obj, context.scene.normal_align_v178_grab, context.scene.normal_align_v180_up_axis)
    if not flipped:
        return face
    if isinstance(flipped, list):
        return obj.matrix_world @ Vector(flipped), edge_frame(-face[1].col[2], face[1].col[0])
    # Compatibility with 2.0.51 scenes that stored only a boolean.
    try:
        bounds = object_cage_bounds(context, face[1], face[0], objects=(obj,))
    except (ValueError, RuntimeError, ReferenceError):
        return face
    return opposite_face_pivot(face, bounds) if bounds is not None else face


def object_gizmo_frame(context):
    """Resolve one coherent pivot and orientation for display and transforms."""
    face = object_transform_face_frame(context)
    obj = context.active_object
    origin = face[0] if face is not None else obj.matrix_world.translation.copy()
    if context.scene.normal_align_object_combined:
        orientation = context.scene.normal_align_object_orientation
        if orientation == 'GLOBAL':
            return origin, Matrix.Identity(3)
        if orientation == 'LOCAL' and face is not None:
            grab = context.scene.normal_align_v178_grab
            if grab != 'ORIGIN' or copy_opposite_pivot(obj, grab, context.scene.normal_align_v180_up_axis):
                return origin, face[1]
    return origin, obj.matrix_world.to_quaternion().normalized().to_matrix()


def object_gizmo_pivot(context):
    return object_gizmo_frame(context)[0]


def object_gizmo_rotation(context):
    return object_gizmo_frame(context)[1]


def object_face_scale_active(context):
    grab = context.scene.normal_align_v178_grab
    return (context.scene.normal_align_object_orientation == 'LOCAL'
            and object_grabbed_face_frame(context) is not None
            and (grab != 'ORIGIN' or bool(copy_opposite_pivot(context.active_object, grab, context.scene.normal_align_v180_up_axis))))


def object_scale_targets(context):
    """Auto/Face is a single grabbed-object transform, like face placement."""
    if object_face_scale_active(context):
        ob = context.active_object
        return [ob] if ob.is_editable and ob.select_get() else []
    return [ob for ob in context.selected_editable_objects if ob.type == 'MESH']


def mesh_projection_extents(mesh, directions):
    """Exact local support bounds in three unit directions, without Python per-vertex work on the fast path."""
    if not len(mesh.vertices):
        return None
    if np is not None:
        coords = np.empty(len(mesh.vertices)*3, dtype=np.float32)
        mesh.vertices.foreach_get('co', coords)
        coords = coords.reshape((-1, 3))
        axes = np.array([tuple(d) for d in directions], dtype=np.float64)
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        for start in range(0, len(coords), 65536):
            proj = coords[start:start+65536] @ axes.T
            lo = np.minimum(lo, proj.min(axis=0))
            hi = np.maximum(hi, proj.max(axis=0))
        return tuple(lo), tuple(hi)
    lo, hi = [float('inf')]*3, [float('-inf')]*3
    for v in mesh.vertices:
        for i, d in enumerate(directions):
            x = d.dot(v.co)
            lo[i] = min(lo[i], x); hi[i] = max(hi[i], x)
    return tuple(lo), tuple(hi)


def object_cage_bounds(context, rotation, origin, objects=None):
    """Tight evaluated mesh bounds in the same frame used by the scale operator.

    An existing local AABB is exact only for axis-aligned projections. Cache
    support intervals for oblique axes; object translation and scale magnitude
    alone do not require traversing vertices again.
    """
    inv = rotation.transposed()
    lo, hi = [float('inf')]*3, [float('-inf')]*3
    deps = context.evaluated_depsgraph_get()
    for ob in (object_scale_targets(context) if objects is None else objects):
        ev = ob.evaluated_get(deps)
        mesh = ev.data
        if mesh is None or not len(mesh.vertices):
            continue
        linear = inv @ ev.matrix_world.to_3x3()
        shift = inv @ (ev.matrix_world.translation-origin)
        rows = [Vector(row) for row in linear]
        # A signed permutation/scale maps the local bounding box exactly.
        if all(sum(abs(x) > 1e-7 * max(row.length, 1e-20) for x in row) <= 1 for row in rows):
            for corner in ev.bound_box:
                v = linear @ Vector(corner) + shift
                for i in range(3):
                    lo[i] = min(lo[i], v[i]); hi[i] = max(hi[i], v[i])
            continue
        lengths = [row.length for row in rows]
        directions = [row / n if n > 1e-20 else Vector((0,0,0)) for row,n in zip(rows,lengths)]
        key = (deps.as_pointer(), ob.as_pointer(), mesh.as_pointer(), len(mesh.vertices),
               tuple(round(x, 10) for d in directions for x in d))
        intervals = _object_cage_projection_cache.get(key)
        if intervals is None:
            intervals = mesh_projection_extents(mesh, directions)
            if intervals is None: continue
            if len(_object_cage_projection_cache) >= 32:
                _object_cage_projection_cache.clear()
            _object_cage_projection_cache[key] = intervals
        low, high = intervals
        for i in range(3):
            lo[i] = min(lo[i], low[i]*lengths[i]+shift[i])
            hi[i] = max(hi[i], high[i]*lengths[i]+shift[i])
    if not all(math.isfinite(x) for x in lo+hi):
        return None
    low, high = Vector(lo), Vector(hi)
    return {'pivot': origin.copy(), 'center': origin + rotation @ ((low+high)*.5), 'half': (high-low)*.5}


def cage_ray_parameters(grip, levers, ray_origin, ray_direction, view_normal=None):
    """Solve the actual 3D grip constraint rather than a projected 2D derivative."""
    d = ray_direction.normalized()
    if len(levers) == 1:
        v = levers[0]
        denom = v.dot(v) - v.dot(d)**2
        if denom < max(v.dot(v)*.01, 1e-20): return None
        delta = ray_origin-grip
        return ((delta.dot(v)-delta.dot(d)*v.dot(d))/denom,)
    if len(levers) == 3:
        # Free corners follow the cursor in a fixed view-facing plane.
        # Resolve that displacement into the three signed cage lever arms.
        if view_normal is None or abs(view_normal.dot(d)) < .12:
            return None
        hit = ray_plane_hit(grip, view_normal, ray_origin, d)
        if hit is None or any(v.dot(v) < 1e-20 for v in levers):
            return None
        delta = hit-grip
        return tuple(delta.dot(v)/v.dot(v) for v in levers)
    a,b = levers
    n = a.cross(b)
    if n.length < 1e-16: return None
    n.normalize()
    if abs(n.dot(d)) < .12: return None
    hit = ray_plane_hit(grip,n,ray_origin,d)
    if hit is None: return None
    delta = hit-grip
    return (delta.dot(a)/a.dot(a), delta.dot(b)/b.dot(b))


class OBJECT_OT_normal_align_face_anchor(bpy.types.Operator):
    bl_idname = 'object.normal_align_face_anchor'
    bl_label = 'Pick Normal Align Grab Pivot'
    bl_description = 'Set the selected grab-mode gizmo pivot without moving the object or changing its origin'
    bl_options = {'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, c):
        return (c.mode == 'OBJECT' and c.active_object is not None
                and c.active_object.type == 'MESH' and c.active_object.select_get()
                and c.scene.normal_align_object_combined
                and c.scene.normal_align_v178_grab != 'ORIGIN'
                and normal_align_tool_active(c, 'OBJECT'))

    def invoke(self, c, e):
        obj = c.active_object
        # First confirm the visible hit belongs to the active object. Do not
        # intercept clicks on other objects or through an occluding surface.
        hit = pick(c, e, 'FACE')
        if hit is None or (hit[0] != obj and hit[0].original != obj):
            return {'PASS_THROUGH'}
        grab = c.scene.normal_align_v178_grab
        face, _ = pick_object_grab(c, e, obj, grab, c.scene.normal_align_v178_mode, c.region, c.region_data)
        if face is None:
            return {'PASS_THROUGH'}
        if not remember_object_face(obj, obj.matrix_world.copy(), *face[1:4], grab=grab):
            return {'PASS_THROUGH'}
        c.area.tag_redraw()
        return {'FINISHED'}


class OBJECT_OT_normal_align_flip_pivot(bpy.types.Operator):
    bl_idname = 'object.normal_align_flip_pivot'
    bl_label = 'Flip Pivot'
    bl_description = ('Move the combined gizmo to the opposite bounding-box face along the grabbed normal or configured origin axis; '
                      'click again to restore the original contact. Does not move the object or edit its origin')
    bl_options = {'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, c):
        obj = c.active_object
        return (c.mode == 'OBJECT' and obj is not None and obj.type == 'MESH'
                and obj.is_editable and obj.select_get() and object_grabbed_face_frame(c) is not None)

    def execute(self, c):
        obj = c.active_object
        grab = c.scene.normal_align_v178_grab
        if copy_opposite_pivot(obj, grab, c.scene.normal_align_v180_up_axis):
            restore_opposite_pivot(obj, grab, False)
        else:
            face = object_grabbed_face_frame(c)
            if face is None:
                return {'CANCELLED'}
            try:
                bounds = object_cage_bounds(c, face[1], face[0], objects=(obj,))
            except (ValueError, RuntimeError, ReferenceError):
                bounds = None
            if bounds is None or bounds['half'].z < 1e-10:
                self.report({'WARNING'}, 'No usable opposite bounding face')
                return {'CANCELLED'}
            point, _ = opposite_face_pivot(face, bounds)
            restore_opposite_pivot(obj, grab, list(obj.matrix_world.inverted() @ point), c.scene.normal_align_v180_up_axis)
        redraw_gizmo_viewports(None, c)
        return {'FINISHED'}


def draw_flip_pivot(layout, context):
    if context.scene.normal_align_object_combined:
        ob = context.active_object
        layout.operator('object.normal_align_flip_pivot', text='Flip Pivot',
                        depress=bool(ob is not None and copy_opposite_pivot(ob, context.scene.normal_align_v178_grab, context.scene.normal_align_v180_up_axis)))


def object_rotation_axis(context, axis):
    """Use exactly the frame used by the visible Object Mode gizmo."""
    if axis == 'VIEW':
        return (context.region_data.view_rotation @ Vector((0,0,1))).normalized()
    return object_gizmo_rotation(context).col['XYZ'.index(axis)].normalized()


def object_rotation_basis(original_world, original_basis, pivot, axis, angle):
    """Rigid world rotation around a fixed pivot, expressed in parent space."""
    rotation = Quaternion(axis, angle).to_matrix().to_4x4()
    transform = Matrix.Translation(pivot) @ rotation @ Matrix.Translation(-pivot)
    parent_inverse = original_basis @ original_world.inverted()
    return parent_inverse @ transform @ original_world


class OBJECT_OT_normal_align_rotate(bpy.types.Operator):
    bl_idname = 'object.normal_align_rotate'
    bl_label = 'Normal Align Object Rotation'
    bl_description = 'Rotate around the displayed ring axis and grabbed-face pivot'
    bl_options = {'UNDO', 'BLOCKING'}
    axis: EnumProperty(items=[(a,a,'Rotate around displayed '+a+' axis') for a in ('X','Y','Z','VIEW')], default='Z', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls,c):
        return (c.mode == 'OBJECT' and c.active_object is not None and c.active_object.select_get()
                and c.area is not None and c.area.type == 'VIEW_3D' and c.region_data is not None)

    def mouse(self,e):
        return Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))

    def radial(self,xy):
        o = view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy)
        d = view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
        if abs(d.dot(self.normal)) < .12:
            return None
        hit = ray_plane_hit(self.pivot,self.normal,o,d)
        if hit is None or (hit-self.pivot).length < 1e-8:
            return None
        return (hit-self.pivot).normalized()

    def invoke(self,c,e):
        self.area,self.region,self.rv = c.area,c.region,c.region_data
        if self.region is None or self.region.type != 'WINDOW':
            return {'CANCELLED'}
        self.pivot = object_gizmo_pivot(c)
        self.normal = object_rotation_axis(c,self.axis)
        # Freeze the displayed axis and anchor at press; never resolve them
        # from Blender's native Local orientation during a drag.
        selected = set(object_scale_targets(c) if object_face_scale_active(c) else c.selected_editable_objects)
        if not selected:
            return {'CANCELLED'}
        for ob in selected:
            if (any(ob.lock_location) or any(ob.lock_rotation) or getattr(ob,'lock_rotation_w',False)
                    or any(not co.mute and co.influence > 0 for co in ob.constraints)):
                self.report({'WARNING'},'Anchored rotation requires unlocked location/rotation and no active constraints: '+ob.name)
                return {'CANCELLED'}
        self.originals = []
        for ob in selected:
            parent = ob.parent
            while parent is not None and parent not in selected:
                parent = parent.parent
            if parent is not None:
                continue
            world,basis = ob.matrix_world.copy(),ob.matrix_basis.copy()
            if abs(world.to_3x3().determinant()) < 1e-12 or abs(basis.to_3x3().determinant()) < 1e-12:
                self.report({'WARNING'},'Cannot rotate an object with a singular transform: '+ob.name)
                return {'CANCELLED'}
            self.originals.append((ob,world,basis))
        if not self.originals:
            return {'CANCELLED'}
        self.screen = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot)
        if self.screen is None:
            return {'CANCELLED'}
        self.last_mouse = self.mouse(e)
        self.last_vector = self.radial(self.last_mouse)
        self.raw_angle = self.angle = 0.0
        self.precision = TransformPrecision((0.0,))
        self.changed = self.blocked = False
        # For edge-on rings, use a stable screen tangent rather than an
        # unrelated rotation axis. A projected front radial supplies its sign.
        toward = self.rv.view_rotation @ Vector((0,0,1))
        front = toward-self.normal*toward.dot(self.normal)
        if front.length < 1e-8:
            front = self.normal.orthogonal()
        front.normalize()
        tangent = self.normal.cross(front).normalized()
        unit = (view3d_utils.region_2d_to_location_3d(self.region,self.rv,self.screen+Vector((64,0)),self.pivot)-self.pivot).length
        tip = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot+tangent*unit)
        projected = tip-self.screen if tip is not None else Vector((0,0))
        self.screen_tangent = projected.normalized() if projected.length > 1e-5 else Vector((1,0))
        self.screen_radius = max(24.0,(self.last_mouse-self.screen).length)
        self.area.header_text_set('Normal Align | Rotate '+self.axis+' | Shift: precision | Ctrl: increment | Esc: cancel')
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def cleanup(self):
        try:
            self.area.header_text_set(None)
            self.area.tag_redraw()
        except (ReferenceError,RuntimeError):
            pass

    def cancel(self,c):
        try:
            if self.changed:
                for ob,_,basis in self.originals:
                    ob.matrix_basis = basis
        finally:
            self.cleanup()

    def drag(self,c,e):
        xy = self.mouse(e)
        if xy != self.last_mouse:
            radial = self.radial(xy)
            if radial is not None and self.last_vector is not None:
                self.raw_angle += math.atan2(self.normal.dot(self.last_vector.cross(radial)),self.last_vector.dot(radial))
            else:
                self.raw_angle += (xy-self.last_mouse).dot(self.screen_tangent)/self.screen_radius
            self.last_vector = radial
            self.last_mouse = xy
        ts = c.scene.tool_settings
        increment = ('INCREMENT' in (set(getattr(ts,'snap_elements',()))|set(getattr(ts,'snap_elements_base',())))
                     and getattr(ts,'use_snap_rotate',True) and ts.use_snap)
        value = self.precision.update((self.raw_angle,),bool(increment) != bool(e.ctrl),e.shift,math.radians(5),math.radians(1))
        if value is None:
            return
        angle = value[0]
        if abs(angle-self.angle)<1e-9 and not self.blocked:
            return
        pending = []
        self.blocked = False
        for ob,world,basis in self.originals:
            result = object_rotation_basis(world,basis,self.pivot,self.normal,angle)
            # A nonuniformly scaled parent may require shear to encode an
            # exact world rotation. Do not silently rotate about another axis.
            cols = [result.to_3x3().col[i].normalized() for i in range(3)]
            if any(abs(cols[i].dot(cols[j])) > 2e-5 for i in range(3) for j in range(i+1,3)):
                self.blocked = True
                self.area.header_text_set('Normal Align | Exact rotation would require parent-space shear | Apply parent scale or cancel')
                return
            pending.append((ob,result))
        self.changed = True
        for ob,result in pending:
            ob.matrix_basis = result
        self.angle = angle
        self.area.header_text_set('Normal Align | Rotate '+self.axis+' | %.2f°' % math.degrees(angle)+transform_modifier_hint(e)+' | Release: confirm | Esc: cancel')
        self.area.tag_redraw()

    def modal(self,c,e):
        try:
            if c.mode != 'OBJECT' or e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE'} and e.value=='PRESS'):
                self.cancel(c); return {'CANCELLED'}
            if e.type == 'MOUSEMOVE' or e.type in _TRANSFORM_MODIFIER_EVENTS:
                self.drag(c,e)
            elif (e.type=='LEFTMOUSE' and e.value in {'RELEASE','CLICK'}) or (e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS'):
                if e.type=='LEFTMOUSE': self.drag(c,e)
                if self.blocked or not self.changed or abs(self.angle)<1e-9:
                    self.cancel(c); return {'CANCELLED'}
                self.cleanup(); return {'FINISHED'}
            return {'RUNNING_MODAL'}
        except Exception as exc:
            try: self.cancel(c)
            except Exception: pass
            self.report({'ERROR'},'Object Rotation: '+str(exc)); return {'CANCELLED'}


def object_move_basis(original_world, original_basis, delta):
    """Translate in world coordinates without decomposing rotation or scale."""
    result = original_basis.copy()
    parent_inverse = original_basis.to_3x3() @ original_world.to_3x3().inverted()
    result.translation = original_basis.translation + parent_inverse @ delta
    return result


class OBJECT_OT_normal_align_handle_transform(bpy.types.Operator):
    bl_idname = 'object.normal_align_handle_transform'
    bl_label = 'Normal Align Handle Transform'
    bl_description = 'Move along the displayed gizmo axes without changing object rotation or scale'
    bl_options = {'UNDO', 'BLOCKING'}
    operation: EnumProperty(items=[('MOVE','Move',''),('ROTATE','Rotate',''),('SCALE','Scale','')], default='MOVE', options={'SKIP_SAVE'})
    axis: StringProperty(default='X', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, c):
        return (c.mode == 'OBJECT' and c.active_object is not None and c.active_object.select_get()
                and c.area is not None and c.area.type == 'VIEW_3D' and c.region_data is not None)

    def mouse(self, e):
        return Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))

    def parameters(self, xy):
        origin = view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy)
        direction = view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
        return cage_ray_parameters(self.pivot,self.axes,origin,direction)

    def invoke(self, c, e):
        if self.operation == 'ROTATE':
            result = bpy.ops.object.normal_align_rotate('INVOKE_DEFAULT', axis=self.axis)
            return {'FINISHED'} if 'RUNNING_MODAL' in result or 'FINISHED' in result else {'CANCELLED'}
        if self.operation == 'SCALE':
            result = bpy.ops.object.normal_align_cage_scale('INVOKE_DEFAULT', handle_axis=self.axis)
            return {'FINISHED'} if 'RUNNING_MODAL' in result or 'FINISHED' in result else {'CANCELLED'}
        if self.axis not in {'X','Y','Z','XY','XZ','YZ'}:
            return {'CANCELLED'}
        if not c.scene.normal_align_object_combined:
            # Native Move-only mode does not need a center override.
            result = bpy.ops.transform.translate('INVOKE_DEFAULT', release_confirm=True,
                orient_type='LOCAL', constraint_axis=tuple(a in self.axis for a in 'XYZ'))
            return {'FINISHED'} if 'RUNNING_MODAL' in result or 'FINISHED' in result else {'CANCELLED'}
        self.area,self.region,self.rv = c.area,c.region,c.region_data
        if self.region is None or self.region.type != 'WINDOW':
            return {'CANCELLED'}
        self.pivot = object_gizmo_pivot(c)
        frame = object_gizmo_rotation(c)
        self.axes = [frame.col['XYZ'.index(a)].normalized() for a in self.axis]
        selected = set(object_scale_targets(c) if object_face_scale_active(c) else c.selected_editable_objects)
        if not selected:
            return {'CANCELLED'}
        self.originals = []
        for ob in selected:
            parent = ob.parent
            while parent is not None and parent not in selected:
                parent = parent.parent
            if parent is not None:
                continue
            if any(ob.lock_location) or any(not co.mute and co.influence > 0 for co in ob.constraints):
                self.report({'WARNING'},'Move requires unlocked location and no active constraints: '+ob.name)
                return {'CANCELLED'}
            world,basis = ob.matrix_world.copy(),ob.matrix_basis.copy()
            if abs(world.to_3x3().determinant()) < 1e-12 or abs(basis.to_3x3().determinant()) < 1e-12:
                self.report({'WARNING'},'Cannot move an object with a singular transform: '+ob.name)
                return {'CANCELLED'}
            self.originals.append((ob,world,basis))
        if not self.originals:
            return {'CANCELLED'}
        self.excluded = set(selected)
        for ob,_,_ in self.originals:
            self.excluded.update(ob.children_recursive)
        screen = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot)
        if screen is None:
            return {'CANCELLED'}
        self.unit = (view3d_utils.region_2d_to_location_3d(self.region,self.rv,screen+Vector((64,0)),self.pivot)-self.pivot).length
        if self.unit < 1e-12:
            return {'CANCELLED'}
        self.columns = []
        for axis in self.axes:
            tip = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot+axis*self.unit)
            column = tip-screen if tip is not None else Vector((0,0))
            if len(self.axes)==1 and column.length < 2:
                column = Vector((0,64))
            self.columns.append(column)
        self.start = self.mouse(e)
        self.ray_start = self.parameters(self.start)
        self.fallback_origin = self.start.copy()
        self.fallback_values = self.last_raw = (0.,)*len(self.axes)
        self.precision = TransformPrecision(self.last_raw)
        self.last = Vector((0,0,0))
        self.changed = False
        self.area.header_text_set('Normal Align | Move '+self.axis+' | Shift: precision | Ctrl: snap | Esc: cancel')
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def cleanup(self):
        try:
            self.area.header_text_set(None)
            self.area.tag_redraw()
        except (ReferenceError,RuntimeError):
            pass

    def cancel(self,c):
        try:
            if self.changed:
                for ob,_,basis in self.originals:
                    ob.matrix_basis = basis
        finally:
            self.cleanup()

    def drag(self,c,e):
        xy = self.mouse(e)
        if self.ray_start is not None:
            values = self.parameters(xy)
            if values is not None:
                raw = tuple(a-b for a,b in zip(values,self.ray_start))
            else:
                self.ray_start = None
                self.fallback_origin = xy.copy()
                self.fallback_values = self.last_raw
                raw = self.last_raw
        else:
            projected = cage_screen_factors(xy-self.fallback_origin,self.columns)
            raw = tuple(a+b*self.unit for a,b in zip(self.fallback_values,projected))
        self.last_raw = raw
        ts = c.scene.tool_settings
        snap = bool(ts.use_snap) != bool(e.ctrl) and getattr(ts,'use_snap_translate',True)
        modes = set(getattr(ts,'snap_elements',()))|set(getattr(ts,'snap_elements_base',()))
        geometry_modes = configured_geometry_snap_modes(ts)
        increment = snap and ('INCREMENT' in modes or not (geometry_modes or modes & {'FACE','FACE_PROJECT','FACE_NEAREST'}))
        values = self.precision.update(raw,increment,e.shift,1.0,0.1)
        if values is None:
            return
        # Geometry snaps constrain the contact delta to the same frozen axes.
        if snap:
            candidates = []
            for mode in geometry_modes:
                hit = (pick_object_vertex(c,e,self.excluded,self.region,self.rv,'FACE') if mode=='VERTEX'
                       else pick(c,e,mode,exclude=self.excluded,region=self.region,rv=self.rv,edge_screen=True))
                if hit is None: continue
                screen = view3d_utils.location_3d_to_region_2d(self.region,self.rv,hit[1])
                if screen is not None and (screen-xy).length <= 14.0*max(1.0,c.preferences.system.ui_scale):
                    candidates.append(((screen-xy).length_squared,hit[1]))
            if candidates:
                point = min(candidates,key=lambda item:item[0])[1]
                values = tuple((point-self.pivot).dot(a) for a in self.axes)
            elif modes & {'FACE','FACE_PROJECT','FACE_NEAREST'}:
                hit = pick(c,e,'FACE',exclude=self.excluded,region=self.region,rv=self.rv)
                if hit is not None:
                    values = tuple((hit[1]-self.pivot).dot(a) for a in self.axes)
        delta = sum((a*v for a,v in zip(self.axes,values)),Vector((0,0,0)))
        if (delta-self.last).length < 1e-9:
            return
        pending = [(ob,object_move_basis(world,basis,delta)) for ob,world,basis in self.originals]
        self.changed = True
        for ob,result in pending:
            ob.matrix_basis = result
        self.last = delta
        self.area.header_text_set('Normal Align | Move '+self.axis+' | %.4g' % delta.length+' | Release: confirm | Esc: cancel')
        self.area.tag_redraw()

    def modal(self,c,e):
        try:
            if c.mode != 'OBJECT' or e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE'} and e.value=='PRESS'):
                self.cancel(c); return {'CANCELLED'}
            if e.type == 'MOUSEMOVE' or e.type in _TRANSFORM_MODIFIER_EVENTS:
                self.drag(c,e)
            elif (e.type=='LEFTMOUSE' and e.value in {'RELEASE','CLICK'}) or (e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS'):
                if e.type=='LEFTMOUSE': self.drag(c,e)
                if not self.changed or self.last.length<1e-9:
                    self.cancel(c); return {'CANCELLED'}
                self.cleanup(); return {'FINISHED'}
            return {'RUNNING_MODAL'}
        except Exception as exc:
            try: self.cancel(c)
            except Exception: pass
            self.report({'ERROR'},'Object Move: '+str(exc)); return {'CANCELLED'}


def anchored_object_scale_basis(original, original_basis, pivot, world_scale):
    """Return a representable object-local TRS matrix with an invariant anchor.

    Exact for representable affine scales. For skewed axes, retain the original
    local rotation and scale each local axis by its transformed world length.
    Recalculate translation *after* choosing the representable linear part;
    otherwise decomposition of a sheared world matrix can move the anchor.
    """
    parent_space = original @ original_basis.inverted()
    parent_inverse = parent_space.inverted()
    local_anchor = original.inverted() @ pivot
    wanted = parent_inverse.to_3x3() @ world_scale @ original.to_3x3()
    # Blender matrices use single precision. Prefer the original local axes
    # when the requested transform only changes their lengths. This avoids
    # decomposing a nearly axial matrix into a slightly different rotation.
    old_linear = original_basis.to_3x3()
    directions = [wanted.col[i].normalized() for i in range(3)]
    tolerance = 2e-5
    skewed = any(abs(directions[i].dot(directions[j])) > tolerance
                 for i in range(3) for j in range(i+1,3))
    collinear = all(directions[i].dot(old_linear.col[i].normalized()) > 0.0
                    and directions[i].cross(old_linear.col[i].normalized()).length <= tolerance
                    for i in range(3))
    if collinear and not skewed:
        linear = old_linear.copy()
        for i in range(3):
            v = old_linear.col[i]
            linear.col[i] = v * (wanted.col[i].dot(v) / v.length_squared)
    elif skewed:
        # True oblique scaling cannot be encoded exactly as object TRS.
        # Keep the existing local rotation and apply the requested stretch
        # to each local axis; do not reject the drag or deform mesh data.
        linear = old_linear.copy()
        for i in range(3):
            v = original.to_3x3().col[i]
            stretch = (world_scale @ v).length / v.length
            linear.col[i] = linear.col[i] * stretch
    else:
        linear = wanted
    result = linear.to_4x4()
    result.translation = (parent_inverse @ pivot) - linear @ local_anchor
    return result, skewed


def post_stack_face_scale(original, pivot, world_scale):
    """Full world-space anchored affine map expressed in existing mesh space.

    Keep object TRS unchanged so upstream modifiers see the original object
    transform (important for world-space modifiers such as Boolean and Mirror).
    """
    world_affine = (Matrix.Translation(pivot) @ world_scale.to_4x4()
                    @ Matrix.Translation(-pivot))
    return original.inverted() @ world_affine @ original


def transform_face_anchor(stored, affine):
    """Transform saved evaluated-local contact and its frame."""
    if stored is None:
        return None
    linear = affine.to_3x3()
    point = affine @ Vector(stored[:3])
    normal = (linear.inverted().transposed() @ Vector(stored[3:6])).normalized()
    tangent = (linear @ Vector(stored[6:9])).normalized()
    return list(point) + list(normal) + list(tangent)


def transform_object_pivots(snapshot, affine):
    result = dict(snapshot)
    for key, value in snapshot.items():
        if key.startswith(_OBJECT_FACE_ANCHOR) and isinstance(value, list) and len(value) == 9:
            result[key] = transform_face_anchor(value, affine)
        elif key.startswith(_OBJECT_PIVOT_FLIPPED) and isinstance(value, list) and len(value) == 3:
            result[key] = list(affine @ Vector(value))
    return result


class OBJECT_OT_normal_align_cage_scale(bpy.types.Operator):
    bl_idname = 'object.normal_align_cage_scale'
    bl_label = 'Normal Align Object Scale'
    bl_description = 'All cage grips scale from the opposite bounding feature; regular scale handles use the displayed pivot'
    bl_options = {'UNDO', 'BLOCKING'}
    cage_signs: FloatVectorProperty(size=3, default=(0,0,0), options={'HIDDEN','SKIP_SAVE'})
    handle_axis: EnumProperty(items=[('CAGE','Cage',''),('X','X',''),('Y','Y',''),('Z','Z',''),('UNIFORM','Uniform','')], default='CAGE', options={'HIDDEN','SKIP_SAVE'})

    @classmethod
    def poll(cls,c):
        return c.mode == 'OBJECT' and c.active_object is not None and c.active_object.select_get() and c.active_object.type == 'MESH' and c.area is not None and c.area.type == 'VIEW_3D'

    def invoke(self,c,e):
        self.area,self.region,self.rv = c.area,c.region,c.region_data
        if self.rv is None or self.region is None or self.region.type != 'WINDOW': return {'CANCELLED'}
        self.pivot, self.basis = object_gizmo_frame(c)
        gizmo_pivot = self.pivot.copy()
        self.is_cage = self.handle_axis == 'CAGE'
        self.ray_start = None
        self.last_raw = None
        self.screen_rebase = None
        self.link = False
        self.columns = []
        if self.is_cage:
            bounds = object_cage_bounds(c,self.basis,self.pivot)
            if bounds is None: return {'CANCELLED'}
            self.grip = cage_grip_position(bounds,self.basis,self.cage_signs)
            self.pivot = object_cage_grip_pivot(bounds,self.basis,self.cage_signs)
            self.offset = self.basis.transposed() @ (self.grip-self.pivot)
            self.axis = cage_grip_axes(self.cage_signs,self.offset,bounds['half'])
            if self.axis is None:
                self.report({'WARNING'}, 'Cage grip has a degenerate bounding extent')
                return {'CANCELLED'}
            if self.axis == 'UNIFORM' and not c.scene.normal_align_object_lock_corners:
                self.axis = 'XYZ'
            self.link = self.axis == 'XY' and c.scene.normal_align_object_link_xy
            self.corner_view_normal = (self.rv.view_rotation @ Vector((0,0,1))).normalized()
            screen = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.grip)
            if screen is None: return {'CANCELLED'}
            if self.axis == 'UNIFORM': levers = [self.grip-self.pivot]
            elif self.link: levers = [self.basis @ Vector((self.offset.x,self.offset.y,0))]
            else: levers = [self.basis.col['XYZ'.index(a)]*self.offset['XYZ'.index(a)] for a in self.axis]
            self.levers = levers
            for lever in levers:
                tip = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.grip+lever)
                self.columns.append(tip-screen if tip is not None else Vector((0,0)))
            self.ray_start = self.grip_parameters(e)
        else:
            self.axis = self.handle_axis
            screen = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot)
            if screen is None: return {'CANCELLED'}
            mouse = Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
            radial = mouse-screen
            if self.axis == 'UNIFORM':
                direction = radial.normalized() if radial.length > 2 else Vector((1,0))
            else:
                unit = (view3d_utils.region_2d_to_location_3d(self.region,self.rv,screen+Vector((64,0)),self.pivot)-self.pivot).length
                tip = view3d_utils.location_3d_to_region_2d(self.region,self.rv,self.pivot+self.basis.col['XYZ'.index(self.axis)]*unit)
                projected = tip-screen if tip is not None else Vector((0,0))
                direction = projected.normalized() if projected.length > 2 else Vector((0,1))
            self.columns = [direction * max(abs(radial.dot(direction)),20.0)]
        # A depth-aligned handle can have no visible projection. Keep the
        # 3D solve when available and give the screen fallback a usable lever.
        if len(self.columns) == 1 and self.columns[0].length < 2.0:
            self.columns[0] = Vector((0.0, 64.0))
        elif max(col.length for col in self.columns) < 2.0:
            self.report({'WARNING'}, 'Cage grip is edge-on; orbit the view to expose its plane')
            return {'CANCELLED'}
        self.start = Vector((e.mouse_x,e.mouse_y))
        self.precision = TransformPrecision((0.,)*len(self.columns))
        selected = set(object_scale_targets(c))
        roots = []
        for ob in selected:
            parent = ob.parent
            while parent is not None and parent not in selected: parent = parent.parent
            if parent is None: roots.append(ob)
        if not roots: return {'CANCELLED'}
        # Face anchoring requires the compensating translation as well as scale.
        # Never silently override locked channels or constrained transforms.
        for ob in selected:
            if any(ob.lock_location) or any(ob.lock_scale) or any(not co.mute and co.influence > 0 for co in ob.constraints):
                self.report({'WARNING'}, 'Anchored scale requires unlocked location/scale and no active constraints: '+ob.name)
                return {'CANCELLED'}
        self.originals = [(ob,ob.matrix_world.copy(),ob.matrix_basis.copy()) for ob in roots]
        if any(not invertible_object_matrix(w) or not invertible_object_matrix(b) for _,w,b in self.originals):
            self.report({'WARNING'}, 'Cannot scale an object with a singular transform')
            return {'CANCELLED'}
        self.single = c.active_object if len(selected)==1 else None
        self.exact_face = object_face_scale_active(c)
        self.always_modifier = c.scene.normal_align_object_always_modifier
        self.commit_mode = c.scene.normal_align_object_scale_commit
        self.affine_states = {}
        self.flip_before = [(ob, snapshot_object_pivots(ob)) for ob,_,_ in self.originals]
        grab = c.scene.normal_align_v178_grab
        if self.single is not None and object_grabbed_face_frame(c) is not None and copy_opposite_pivot(self.single, grab, c.scene.normal_align_v180_up_axis) is True:
            restore_opposite_pivot(self.single, grab, list(self.single.matrix_world.inverted() @ gizmo_pivot), c.scene.normal_align_v180_up_axis)
        self.blocked = False
        self.last = (1.,)*3
        self.changed = False
        self.area.header_text_set('Normal Align | Anchored Scale | Shift: precision | Ctrl: increment | Esc: cancel')
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def cleanup(self):
        self.area.header_text_set(None)
        self.area.tag_redraw()

    def apply_scale_modifier(self, ob, affine):
        state = self.affine_states.get(ob.name)
        if state is None:
            state = {'pivots': snapshot_object_pivots(ob), 'drag': AffineDrag(ob)}
            self.affine_states[ob.name] = state
        state['drag'].update(affine)
        restore_object_pivots(ob, transform_object_pivots(state['pivots'], affine))
        _object_cage_projection_cache.clear()

    def finish_scale_modifiers(self, cancel=False):
        retained = []
        try:
            for ob, _, _ in self.originals:
                state = self.affine_states.get(ob.name)
                if state is None:
                    continue
                if cancel:
                    try:
                        state['drag'].finish(cancel=True)
                    finally:
                        restore_object_pivots(ob, state['pivots'])
                else:
                    reason = state['drag'].finish(commit_mode=self.commit_mode)
                    if reason:
                        retained.append(ob.name + ': ' + reason)
        finally:
            _object_cage_projection_cache.clear()
            self.affine_states.clear()
        if retained:
            self.report({'INFO'}, 'Normal Align Transform kept to preserve result: ' + '; '.join(retained))

    def cancel(self,c):
        try:
            self.finish_scale_modifiers(cancel=True)
        finally:
            try:
                for ob,value in self.flip_before:
                    restore_object_pivots(ob, value)
                for ob,_,basis in self.originals:
                    ob.matrix_basis = basis
            finally:
                self.cleanup()

    def grip_parameters(self,e):
        xy = Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
        o = view3d_utils.region_2d_to_origin_3d(self.region,self.rv,xy)
        d = view3d_utils.region_2d_to_vector_3d(self.region,self.rv,xy)
        return cage_ray_parameters(self.grip,self.levers,o,d,self.corner_view_normal)

    def drag(self,c,e):
        mouse = Vector((e.mouse_x,e.mouse_y))
        if self.ray_start is not None:
            params = self.grip_parameters(e)
            if params is not None:
                raw = tuple(a-b for a,b in zip(params,self.ray_start))
            else:
                # Rebase once when the ray constraint becomes unstable.
                self.screen_rebase = (mouse.copy(), self.last_raw or (0.,)*len(self.columns))
                self.ray_start = None
                raw = self.screen_rebase[1]
        elif self.screen_rebase is not None:
            start, base = self.screen_rebase
            raw = tuple(a+b for a,b in zip(base,cage_screen_factors(mouse-start,self.columns)))
        else:
            raw = cage_screen_factors(mouse-self.start,self.columns)
        self.last_raw = raw
        ts = c.scene.tool_settings
        values = self.precision.update(raw,bool(ts.use_snap) != bool(e.ctrl) if 'INCREMENT' in (set(getattr(ts,'snap_elements',()))|set(getattr(ts,'snap_elements_base',()))) else bool(e.ctrl),e.shift,.1,.01)
        if values is None: return
        values = tuple(max(.001,min(1000.,1.+v)) for v in values)
        if self.link: values = (values[0],values[0])
        if self.is_cage and self.single is not None and bool(ts.use_snap) != bool(e.ctrl) and getattr(ts,'use_snap_scale',False):
            modes = configured_geometry_snap_modes(ts)
            for mode in modes:
                hit = (pick_object_vertex(c,e,self.single,self.region,self.rv,'FACE') if mode=='VERTEX' else pick(c,e,mode,exclude=self.single,region=self.region,rv=self.rv,fallback_on_miss=True))
                if hit is None: continue
                projected = view3d_utils.location_3d_to_region_2d(self.region,self.rv,hit[1])
                mouse = Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
                if projected is None or (projected-mouse).length > 14.0*max(1.0,c.preferences.system.ui_scale): continue
                snapped = cage_vertex_factors(self.axis,self.offset,self.basis.transposed()@(hit[1]-self.pivot),self.link)
                if snapped is not None:
                    values = snapped; break
        factors = tuple(values) + (1.,)*(3-len(values))
        self.blocked = False
        if all(abs(a-b)<1e-9 for a,b in zip(factors,self.last)): return
        scale = Matrix.Diagonal(Vector(shape_scale_factors(self.axis,*factors)))
        world_scale = self.basis @ scale @ self.basis.transposed()
        approximate = False
        modifier_scaled = False
        pending = []
        for ob,original,original_basis in self.originals:
            affine = None
            result, skewed = anchored_object_scale_basis(original,original_basis,self.pivot,world_scale)
            if self.always_modifier or ob.name in self.affine_states or (self.exact_face and skewed):
                # Once the drag has entered the post-stack path, keep it there
                # until release to avoid changing upstream modifier evaluation.
                if ob.children:
                    self.blocked = True
                    self.block_reason = ('Post-stack scaling leaves children stationary: '
                                         + ob.name + '; disable Always Add Modifier or use Edit Mode')
                    self.area.header_text_set('Normal Align | '+self.block_reason)
                    return
                result = original_basis
                affine = post_stack_face_scale(original,self.pivot,world_scale)
                modifier_scaled = True
            elif not self.exact_face:
                approximate |= skewed
            pending.append((ob,result,affine))
        for ob,result,affine in pending:
            if affine is not None:
                # Restore the original object basis first if this drag began
                # with a representable object-scale operation.
                ob.matrix_basis = result
                self.apply_scale_modifier(ob,affine)
            else:
                ob.matrix_basis = result
        self.last = factors
        self.changed = True
        suffix = ' | Exact axes (post-stack modifier)' if modifier_scaled else (' | Oblique scale approximation (no shear)' if approximate else ' | Exact axes')
        mode = 'XYZ Free Corner' if self.axis == 'XYZ' else self.axis
        self.area.header_text_set('Normal Align | Anchored Scale '+mode+' | '+' / '.join('%.3f' % v for v in values) + suffix + ' | Release: confirm | Esc: cancel')
        self.area.tag_redraw()

    def modal(self,c,e):
        try:
            if c.mode != 'OBJECT' or e.type == 'WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE'} and e.value=='PRESS'):
                self.cancel(c); return {'CANCELLED'}
            if e.type == 'MOUSEMOVE' or e.type in _TRANSFORM_MODIFIER_EVENTS:
                self.drag(c,e)
            elif (e.type=='LEFTMOUSE' and e.value=='RELEASE') or (e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS'):
                if e.type=='LEFTMOUSE': self.drag(c,e)
                if self.blocked or not self.changed or all(abs(v-1.)<1e-9 for v in self.last):
                    if self.blocked:
                        self.report({'WARNING'}, self.block_reason)
                    self.cancel(c); return {'CANCELLED'}
                self.finish_scale_modifiers(); self.cleanup(); return {'FINISHED'}
            return {'RUNNING_MODAL'}
        except Exception as exc:
            try: self.cancel(c)
            except Exception: pass
            self.report({'ERROR'},'Object Scale: '+str(exc)); return {'CANCELLED'}


def gizmo_quad(a,b,c,d):
    return (a,b,c,a,c,d)


def gizmo_box(center, half):
    x,y,z = center; h = half
    v = [(x+i*h,y+j*h,z+k*h) for i,j,k in ((-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1),(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1))]
    return [p for f in ((0,3,2,1),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7)) for p in gizmo_quad(*(v[i] for i in f))]


def gizmo_line_shape(primitive, vertices):
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    if primitive == 'LINE_STRIP':
        vertices = [p for a, b in zip(vertices, vertices[1:]) for p in (a, b)]
    return batch_for_shader(shader, 'LINES', {'pos': vertices}), shader


def draw_gizmo_line_shape(gizmo, matrix=None):
    batch, shader = gizmo.line_shape
    color = (*gizmo.color_highlight, gizmo.alpha_highlight) if gizmo.is_highlight else (*gizmo.color, gizmo.alpha)
    old_blend = gpu.state.blend_get()
    try:
        gpu.state.blend_set('ALPHA' if color[3] < 1.0 else 'NONE')
        shader.bind()
        shader.uniform_float('viewportSize', gpu.state.viewport_get()[2:])
        shader.uniform_float('lineWidth', gizmo.line_width)
        shader.uniform_float('color', color)
        with gpu.matrix.push_pop():
            gpu.matrix.multiply_matrix(gizmo.matrix_world if matrix is None else matrix)
            batch.draw(shader)
    finally:
        gpu.state.blend_set(old_blend)


class VIEW3D_GT_normal_align_handle(bpy.types.Gizmo):
    bl_idname = 'VIEW3D_GT_normal_align_handle'
    bl_label = 'Normal Align Transform Handle'
    bl_target_properties = ()
    __slots__ = ('shape','part','hit_shape','cage_matrix','line_shape')

    def build_shape(self, primitive, vertices):
        return self.new_custom_shape(primitive, vertices)

    def configure(self,kind,thickness=2.0):
        self.hit_shape = None
        self.line_shape = None
        if kind == 'CAGE_OUTLINE':
            corners = [(x,y,z) for x in (-1,1) for y in (-1,1) for z in (-1,1)]
            edges = [p for i,a in enumerate(corners) for b in corners[i+1:] if sum(x!=y for x,y in zip(a,b))==1 for p in (a,b)]
            self.shape = self.build_shape('LINES',edges)
            self.line_shape = gizmo_line_shape('LINES', edges)
            self.cage_matrix = Matrix.Identity(4)
        elif kind == 'CAGE_SCALE':
            h = .033
            self.shape = self.build_shape('TRIS',gizmo_quad((-h,-h,0),(h,-h,0),(h,h,0),(-h,h,0)))
            h = .055
            self.hit_shape = self.build_shape('TRIS',gizmo_quad((-h,-h,0),(h,-h,0),(h,h,0),(-h,h,0)))
        elif kind == 'UNIFORM':
            # View-facing proportional scale symbol, outside the colored rings.
            # Small filled square plus a larger outlined square and diagonal arrow.
            cx, cy = -1.25, -1.25
            size = 1.18
            pts = []
            def quad(x0,y0,x1,y1):
                pts.extend(gizmo_quad(*[(cx+x*size,cy+y*size,0) for x,y in ((x0,y0),(x1,y0),(x1,y1),(x0,y1))]))
            def tri(coords):
                pts.extend((cx+x*size,cy+y*size,0) for x,y in coords)
            quad(-.145,-.145,-.015,-.015)
            # Large square outline, matching Blender's scale-tool motif.
            quad(-.105,.125,.145,.145)
            quad(.125,-.105,.145,.125)
            quad(-.105,-.105,-.085,.125)
            quad(-.085,-.105,.125,-.085)
            tri(((-.025,-.002),(-.002,-.025),(.086,.063)))
            tri(((-.025,-.002),(.086,.063),(.063,.086)))
            tri(((.025,.105),(.105,.105),(.105,.025)))
            self.shape = self.build_shape('TRIS',pts)
            # Shared CPU and GPU pick rectangle, larger than the symbol.
            h = .205
            self.hit_shape = self.build_shape('TRIS',gizmo_quad((cx-h,cy-h,0),(cx+h,cy-h,0),(cx+h,cy+h,0),(cx-h,cy+h,0)))
        elif kind == 'PLANE':
            # Coordinates are in gizmo space, not scene units. Both drawing
            # and GPU selection use the same matrix_world and geometry.
            self.shape = self.build_shape('TRIS',gizmo_quad((.30,.30,0),(.46,.30,0),(.46,.46,0),(.30,.46,0)))
        elif kind == 'SCALE':
            self.shape = self.build_shape('TRIS',gizmo_box((0,0,.68),.065))
            self.hit_shape = self.build_shape('TRIS',gizmo_box((0,0,.68),.09))
        elif kind in {'ROTATE','VIEW'}:
            r = 1.25 if kind == 'ROTATE' else 1.43
            pts = [(r*math.cos(i*math.tau/80),r*math.sin(i*math.tau/80),0) for i in range(81)]
            self.shape = self.build_shape('LINE_STRIP',pts)
            self.line_shape = gizmo_line_shape('LINE_STRIP', pts)
            # Slightly wider pick band without thickening the visible ring.
            band = []
            for i in range(80):
                a,b = i*math.tau/80,(i+1)*math.tau/80
                def at(t,rad): return (rad*math.cos(t),rad*math.sin(t),0)
                band.extend(gizmo_quad(at(a,r-.035),at(a,r+.035),at(b,r+.035),at(b,r-.035)))
            self.hit_shape = self.build_shape('TRIS',band)
        else:
            # A solid arrow head plus two narrow crossed shafts. No native
            # arrow modal offset or old-position ghost can be drawn.
            # Make Move handles visibly longer so they are easier to grab and
            # read against dense meshes, while keeping Scale at the previous
            # compact length.
            if kind == 'MOVE':
                shaft_segments = ((.20, .62), (.82, 2.30))
                cone_base = 2.28
                cone_tip = 2.52
            else:
                shaft_segments = ((.23, 1.49),)
                cone_base = 1.48
                cone_tip = 1.66
            pts = []
            for i in range(12):
                a,b = i*math.tau/12,(i+1)*math.tau/12
                p,q = (.065*math.cos(a),.065*math.sin(a),cone_base),(.065*math.cos(b),.065*math.sin(b),cone_base)
                pts.extend((p,q,(0,0,cone_tip)))
            w = .012 * thickness / 2.0
            for lo,hi in shaft_segments:
                pts.extend(gizmo_quad((-w,0,lo),(w,0,lo),(w,0,hi),(-w,0,hi)))
                pts.extend(gizmo_quad((0,-w,lo),(0,w,lo),(0,w,hi),(0,-w,hi)))
            self.shape = self.build_shape('TRIS',pts)

    def draw(self,context):
        if not normal_align_tool_active(context, 'OBJECT') or not context.scene.normal_align_object_show_gizmo:
            return
        if self.line_shape is not None:
            draw_gizmo_line_shape(self, self.cage_matrix if self.part == 'CAGE_OUTLINE' else None)
        else:
            self.draw_custom_shape(self.shape)

    def draw_select(self,context,select_id):
        if not normal_align_tool_active(context, 'OBJECT') or not context.scene.normal_align_object_show_gizmo:
            return
        if self.part != 'CAGE_OUTLINE':
            self.draw_custom_shape(self.hit_shape if self.hit_shape is not None else self.shape,select_id=select_id)


def point_segment_distance_sq(p, a, b):
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx-ax, by-ay
    d = dx*dx+dy*dy
    t = max(0.0,min(1.0,((px-ax)*dx+(py-ay)*dy)/d)) if d > 1e-12 else 0.0
    return (px-ax-t*dx)**2+(py-ay-t*dy)**2


def screen_triangle_hit(p, a, b, c, tolerance):
    def cross(a,b,p):
        return (b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0])
    if abs(cross(a,b,c)) > 1e-8:
        d1,d2,d3 = cross(a,b,p),cross(b,c,p),cross(c,a,p)
        if (min(d1,d2,d3) >= 0 or max(d1,d2,d3) <= 0):
            return True
    return min(point_segment_distance_sq(p,a,b),point_segment_distance_sq(p,b,c),point_segment_distance_sq(p,c,a)) <= tolerance*tolerance


class VIEW3D_GT_normal_align_edit_handle(bpy.types.Gizmo):
    # Deliberately do not define draw_select: Blender chooses GPU picking
    # over test_select when both callbacks exist on a 3D gizmo.
    bl_idname = 'VIEW3D_GT_normal_align_edit_handle'
    bl_label = 'Normal Align Edit Transform Handle'
    bl_target_properties = ()
    __slots__ = ('shape','part','hit_shape','cage_matrix','line_shape','pick_geometry','pick_type',
                 'pick_kind','pick_key','pick_projected','pick_bounds','pick_center','pick_radius',
                 'pick_box','pick_coarse_key','pick_coarse_bounds')

    def build_shape(self, primitive, vertices):
        vertices = tuple(tuple(v) for v in vertices)
        # The ring line is cheaper to hit-test than its 480-vertex GPU band.
        if self.pick_kind not in {'ROTATE','VIEW'} or self.pick_geometry is None:
            self.pick_geometry = vertices
            self.pick_type = primitive
        return self.new_custom_shape(primitive, vertices)

    def configure(self, kind, thickness=2.0):
        self.line_shape = None
        self.pick_box = None
        self.pick_coarse_key = None
        self.pick_kind = kind
        self.pick_geometry = None
        self.pick_type = None
        self.pick_key = None
        self.pick_projected = None
        self.hit_shape = None
        if kind == 'CENTER':
            pts = [(math.cos(i*math.tau/64),math.sin(i*math.tau/64),0) for i in range(65)]
            self.shape = self.build_shape('LINE_STRIP',pts)
            self.line_shape = gizmo_line_shape('LINE_STRIP', pts)
        else:
            VIEW3D_GT_normal_align_handle.configure(self,kind,thickness)

    def draw(self, context):
        if not normal_align_tool_active(context, 'EDIT_MESH'):
            return
        if self.line_shape is not None:
            draw_gizmo_line_shape(self, self.cage_matrix if self.part == 'CAGE_OUTLINE' else None)
        else:
            self.draw_custom_shape(self.shape)

    def test_select(self, context, location):
        if not normal_align_tool_active(context, 'EDIT_MESH'):
            return -1
        return profile_idle_call("handle picking", self._profiled_test_select, context, location)

    def _profiled_test_select(self, context, location):
        if self.part == 'CAGE_OUTLINE' or self.hide or self.hide_select or not self.pick_geometry:
            return -1
        region, rv = context.region, context.region_data
        if region is None or rv is None:
            return -1
        mat = self.matrix_world.copy()
        key = (region.width,region.height,tuple(x for row in rv.perspective_matrix for x in row),tuple(x for row in mat for x in row))
        # Conservative projected bounding box: reject distant cursors before
        # projecting the actual rings, arrow triangles or scale grips.
        tol = max(4.0*max(1.0,context.preferences.system.ui_scale), self.line_width * .5 + 2.0)
        if getattr(self,'pick_coarse_key',None) != key:
            self.pick_coarse_key = key
            box = getattr(self,'pick_box',None)
            if box is None:
                from itertools import product
                box = tuple(product(*[(min(v[i] for v in self.pick_geometry),max(v[i] for v in self.pick_geometry)) for i in range(3)]))
                self.pick_box = box
            projected = [view3d_utils.location_3d_to_region_2d(region,rv,mat @ Vector(v)) for v in box]
            self.pick_coarse_bounds = (min(v.x for v in projected),min(v.y for v in projected),max(v.x for v in projected),max(v.y for v in projected)) if all(v is not None for v in projected) else None
        coarse = self.pick_coarse_bounds
        if coarse is not None:
            x,y = location
            if not (coarse[0]-tol <= x <= coarse[2]+tol and coarse[1]-tol <= y <= coarse[3]+tol):
                return -1
        if key != self.pick_key:
            self.pick_key = key
            self.pick_projected = None
            def project(v):
                co = view3d_utils.location_3d_to_region_2d(region,rv,mat @ Vector(v))
                return tuple(co) if co is not None else None
            # Cache projections for unique vertices; rebuild only when the
            # actual view, region or gizmo transform has changed.
            unique = {v: project(v) for v in set(self.pick_geometry)}
            points = tuple(unique[v] for v in self.pick_geometry)
            valid = [q for q in points if q is not None]
            if not valid:
                return -1
            self.pick_projected = points
            self.pick_bounds = (min(q[0] for q in valid),min(q[1] for q in valid),max(q[0] for q in valid),max(q[1] for q in valid))
            self.pick_center = project((0,0,0))
            if self.pick_kind == 'CENTER' and self.pick_center is not None:
                self.pick_radius = max(math.hypot(q[0]-self.pick_center[0],q[1]-self.pick_center[1]) for q in valid)
            elif self.pick_kind in {'ROTATE','VIEW'} and self.pick_center is not None:
                # Leave the central surface-alignment grip accessible even
                # when a rotation ring is nearly edge-on.
                r = [project(v) for v in ((.22,0,0),(0,.22,0),(0,0,.22))]
                self.pick_radius = max((math.hypot(q[0]-self.pick_center[0],q[1]-self.pick_center[1]) for q in r if q is not None),default=0)
        points = self.pick_projected
        if points is None:
            return -1
        x,y = location
        tol = max(4.0*max(1.0,context.preferences.system.ui_scale), self.line_width * .5 + 2.0)
        x0,y0,x1,y1 = self.pick_bounds
        if not (x0-tol <= x <= x1+tol and y0-tol <= y <= y1+tol):
            return -1
        if self.pick_kind == 'CENTER':
            q = self.pick_center
            return 0 if q is not None and math.hypot(x-q[0],y-q[1]) <= self.pick_radius+tol else -1
        if self.pick_kind in {'ROTATE','VIEW'} and self.pick_center is not None:
            q = self.pick_center
            if math.hypot(x-q[0],y-q[1]) <= self.pick_radius:
                return -1
        if self.pick_type == 'LINE_STRIP':
            return 0 if any(a is not None and b is not None and point_segment_distance_sq((x,y),a,b) <= tol*tol for a,b in zip(points,points[1:])) else -1
        if self.pick_type == 'TRIS':
            return 0 if any(a is not None and b is not None and c is not None and screen_triangle_hit((x,y),a,b,c,tol) for a,b,c in zip(points[::3],points[1::3],points[2::3])) else -1
        return -1


class _NormalAlignGizmoMixin:
    edit_mode = False
    bl_label = 'Normal Align Interactive Transform Handles'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D','SELECT','SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls,context):
        mode = 'EDIT_MESH' if cls.edit_mode else 'OBJECT'
        if not normal_align_tool_active(context, mode):
            return False
        if cls.edit_mode:
            if context.area is not None and context.region is not None and (preview_key(context.area,context.region) in _edit_previews or preview_key(context.area,context.region) in component._active):
                return True
            obj = context.active_object
            return obj is not None and obj.type == 'MESH' and any(ob.data.total_vert_sel > 0 for ob in context.objects_in_mode_unique_data if ob.type == 'MESH')
        return context.scene.normal_align_object_show_gizmo and context.mode == 'OBJECT' and context.active_object is not None and context.active_object.type == 'MESH' and context.active_object.select_get()

    def setup(self,context):
        colors = ((.9,.12,.15),(.35,.8,.15),(.15,.45,1.0))
        self.handles = []
        self.selection_cache = {}
        self._display_cache = DisplayCache()
        self._live_edit_meshes = {}
        self._edit_shape_cache = {}
        self._gizmo_thickness = gizmo_thickness(context)
        self._cage_created = False
        self._component_binding = None
        def handle(kind,part,color,alpha=0.85):
            g = self.gizmos.new('VIEW3D_GT_normal_align_edit_handle' if self.edit_mode else 'VIEW3D_GT_normal_align_handle')
            shape_kind = 'MOVE_FULL' if kind == 'MOVE_SIMPLE' else kind
            shared = self._edit_shape_cache.get(shape_kind) if self.edit_mode else None
            if shared is None:
                g.configure(shape_kind, self._gizmo_thickness)
                if self.edit_mode and kind != 'CAGE_OUTLINE':
                    self._edit_shape_cache[shape_kind] = (g.shape, g.hit_shape, g.pick_geometry, g.pick_type, g.line_shape)
            else:
                g.shape, g.hit_shape, g.pick_geometry, g.pick_type, g.line_shape = shared
                g.pick_kind, g.pick_key, g.pick_projected = shape_kind, None, None
            g.part = part
            g.color = color
            g.color_highlight = tuple(min(1.0,c+.22) for c in color)
            g.alpha,g.alpha_highlight = alpha,1.0
            g.scale_basis = 1.0
            g.line_width = self._gizmo_thickness
            g.use_draw_modal = True
            # Only consume matching gizmo events; let Blender keymaps run on hover.
            g.use_event_handle_all = False
            g.use_operator_tool_properties = False
            if not self.edit_mode:
                g.hide = True
            self.handles.append((kind,part,g))
            return g
        if self.edit_mode:
            for i,a in enumerate('XYZ'):
                g=handle('ROTATE',a,colors[i]); op=g.target_set_operator('mesh.normal_align_shape_transform'); op.operation='ROTATE'; op.axis=a
        else:
            for i,a in enumerate('XYZ'):
                g=handle('ROTATE',a,colors[i]); op=g.target_set_operator('object.normal_align_rotate'); op.axis=a
        for plane,color in (('XY',colors[2]),('YZ',colors[0]),('XZ',colors[1])):
            g=handle('PLANE',plane,color,.48)
            if self.edit_mode:
                op=g.target_set_operator('mesh.normal_align_plane_move'); op.plane=plane
            else:
                op=g.target_set_operator('object.normal_align_handle_transform'); op.operation='MOVE'; op.axis=plane
        for i,a in enumerate('XYZ'):
            g=handle('MOVE',a,colors[i])
            if self.edit_mode:
                op=g.target_set_operator('mesh.normal_align_axis_move'); op.axis=a
            else:
                op=g.target_set_operator('object.normal_align_handle_transform'); op.operation='MOVE'; op.axis=a
                simple=handle('MOVE_SIMPLE',a,colors[i]); op=simple.target_set_operator('transform.translate'); op.orient_type='LOCAL'; op.constraint_axis=tuple(j==i for j in range(3)); op.release_confirm=True
        if self.edit_mode:
            for i,a in enumerate('XYZ'):
                g=handle('SCALE',a,colors[i]); op=g.target_set_operator('mesh.normal_align_shape_transform'); op.operation='SCALE'; op.axis=a
            g=handle('UNIFORM','UNIFORM',(.95,.95,.95)); op=g.target_set_operator('mesh.normal_align_shape_transform'); op.operation='SCALE'; op.axis='UNIFORM'
            # Disabled cages need neither 27 gizmos nor GPU batches at activation.
            self._create_handle = handle
            if context.scene.normal_align_edit_scale_cage:
                self.ensure_cage_handles()
        else:
            for i,a in enumerate('XYZ'):
                g=handle('SCALE',a,colors[i]); op=g.target_set_operator('object.normal_align_cage_scale'); op.handle_axis=a
            g=handle('UNIFORM','UNIFORM',(.95,.95,.95)); op=g.target_set_operator('object.normal_align_cage_scale'); op.handle_axis='UNIFORM'
            self._create_handle = handle
        if self.edit_mode:
            g=self.gizmos.new('VIEW3D_GT_normal_align_edit_handle')
            g.configure('CENTER'); g.part='CENTER'
        else:
            g=self.gizmos.new('GIZMO_GT_move_3d')
            g.draw_style='RING_2D'; g.draw_options={'ALIGN_VIEW','FILL_SELECT'}
        g.color=(.95,.95,.95); g.color_highlight=(1,1,1)
        g.alpha=.9; g.alpha_highlight=1; g.scale_basis=.22; g.line_width=self._gizmo_thickness
        g.use_draw_modal=True; g.use_event_handle_all=False; g.use_operator_tool_properties=False
        if self.edit_mode:
            op=g.target_set_operator('mesh.normal_align_pick'); op.pivot_drag=True; op.face_drag=False
        else:
            op=g.target_set_operator('object.normal_align_pick'); op.pivot_drag=True
        self.center=g
        if not self.edit_mode:
            self.center.hide = True
            self.refresh(context)

    def update_gizmo_thickness(self, context):
        width = gizmo_thickness(context)
        if abs(width - self._gizmo_thickness) < 1e-6:
            return
        self.center.line_width = width
        # All line batches are reused. Only arrow shafts are solid geometry
        # and need to be rebuilt; do this once per preference change.
        for kind, _, g in self.handles:
            g.line_width = width
            if kind in {'MOVE', 'MOVE_SIMPLE'}:
                shape_kind = 'MOVE_FULL' if kind == 'MOVE_SIMPLE' else kind
                g.configure(shape_kind, width)
                if self.edit_mode:
                    self._edit_shape_cache[shape_kind] = (g.shape, g.hit_shape, g.pick_geometry, g.pick_type, g.line_shape)
        self._gizmo_thickness = width

    def ensure_cage_handles(self):
        if self._cage_created:
            return
        handle = self._create_handle
        g=handle('CAGE_OUTLINE','CAGE_OUTLINE',(.8,.8,.8),.6)
        g.hide_select=True; g.hide=True
        for signs in cage_grip_specs():
            g=handle('CAGE_SCALE',signs,(.94,.94,.94))
            if self.edit_mode:
                op=g.target_set_operator('mesh.normal_align_shape_transform')
                op.operation='SCALE'; op.cage_grab=True; op.cage_signs=signs
            else:
                op=g.target_set_operator('object.normal_align_cage_scale'); op.handle_axis='CAGE'; op.cage_signs=signs
            g.hide=True
        self._cage_created = True

    def bind_edit_mode(self,context):
        fast = use_fast_components(context.scene)
        sliding = context.scene.normal_align_slide_mode != 'OFF'
        state = (fast, self._cage_created, sliding)
        if self._component_binding == state: return
        for kind,part,g in self.handles:
            if kind=='CAGE_OUTLINE': continue
            if sliding and kind in {'MOVE','PLANE'}:
                op=g.target_set_operator('mesh.normal_align_slide'); op.axis=part
            elif fast:
                op=g.target_set_operator('mesh.normal_align_component_transform')
                op.from_handle=True; op.direct_drag=False; op.cage_grab=(kind=='CAGE_SCALE')
                op.operation='MOVE' if kind in {'MOVE','PLANE'} else 'ROTATE' if kind in {'ROTATE','VIEW'} else 'SCALE'
                op.axes=part if kind not in {'VIEW','UNIFORM','CAGE_SCALE'} else 'FREE'
                if kind=='CAGE_SCALE': op.cage_grab=True; op.cage_signs=part
            elif kind=='MOVE':
                op=g.target_set_operator('mesh.normal_align_axis_move'); op.axis=part
            elif kind=='PLANE':
                op=g.target_set_operator('mesh.normal_align_plane_move'); op.plane=part
            else:
                op=g.target_set_operator('mesh.normal_align_shape_transform'); op.operation='ROTATE' if kind in {'ROTATE','VIEW'} else 'SCALE'
                op.cage_grab=(kind=='CAGE_SCALE')
                if kind=='CAGE_SCALE': op.cage_signs=part
                else: op.axis=part
        if sliding:
            op=self.center.target_set_operator('mesh.normal_align_slide'); op.axis='FREE'
        elif fast:
            op=self.center.target_set_operator('mesh.normal_align_component_transform'); op.operation='MOVE'; op.axes='FREE'; op.from_handle=True; op.direct_drag=False; op.cage_grab=False
        else:
            op=self.center.target_set_operator('mesh.normal_align_pick'); op.pivot_drag=True; op.face_drag=False
        # Mark binding complete only after every operator was assigned.
        self._component_binding = state

    def _retain_edit_meshes(self, context):
        # Keep Blender-owned wrappers alive across idle redraws. Reacquire
        # from the current edit mesh on every call, never dereference an old
        # wrapper after undo or a mode change, and never call free() on it.
        current = {}
        for ob in context.objects_in_mode_unique_data:
            if ob.type != 'MESH' or ob.mode != 'EDIT':
                continue
            key = ob.data.as_pointer()
            bm = bmesh.from_edit_mesh(ob.data)
            if self._live_edit_meshes.get(key) is not bm:
                self.selection_cache.pop(key, None)
                self._display_cache.clear()
            current[key] = bm
        self._live_edit_meshes = current
        return set(current)

    def _selection_probe_valid(self):
        # Cheap additional guard for selection-only edits. Never walk a large
        # cached selection on a redraw; the dependency-graph revision and
        # native counts remain the primary invalidation sources.
        try:
            for _, vertices in self.selection_cache.values():
                n = len(vertices)
                if n == 0:
                    continue
                indices = range(n) if n <= 16 else (i * (n - 1) // 15 for i in range(16))
                for i in indices:
                    v = vertices[i]
                    if not v.is_valid or not v.select or v.hide:
                        return False
        except (ReferenceError, RuntimeError):
            return False
        return True

    def refresh(self,context):
        self.draw_prepare(context)

    def draw_prepare(self, context):
        return profile_idle_call("gizmo preparation", self._profiled_draw_prepare, context)

    def _profiled_draw_prepare(self,context):
        mode = 'EDIT_MESH' if self.edit_mode else 'OBJECT'
        if (not normal_align_tool_active(context, mode) or context.active_object is None
                or (not self.edit_mode and not context.scene.normal_align_object_show_gizmo)):
            # Also guard refresh on a gizmo map surviving a tool switch or visibility toggle.
            set_gizmo_hidden(self.center, True)
            for _, _, g in self.handles:
                set_gizmo_hidden(g, True)
            return
        self.update_gizmo_thickness(context)
        obj = context.active_object
        sliding = self.edit_mode and context.scene.normal_align_slide_mode != 'OFF'
        if self.edit_mode:
            report_post_commit(context)
            report_history_draw(context)
            _repeat_snap.after_draw()
            if context.region is not None and (preview_key(context.area,context.region) in _edit_previews or preview_key(context.area,context.region) in component._active):
                self._display_cache.clear()
                return
            keys = profile_idle_call("edit mesh access", self._retain_edit_meshes, context)
            for key in tuple(self.selection_cache):
                if key not in keys: del self.selection_cache[key]
            if context.scene.normal_align_edit_scale_cage and not sliding:
                self.ensure_cage_handles()
            self.bind_edit_mode(context)
            if not sliding and not context.scene.normal_align_edit_show_gizmo and not context.scene.normal_align_edit_scale_cage:
                set_gizmo_hidden(self.center,True)
                for _,_,g in self.handles: set_gizmo_hidden(g,True)
                return
        combined = not self.edit_mode and context.scene.normal_align_object_combined
        if combined and context.scene.normal_align_object_cage:
            self.ensure_cage_handles()
        mat = obj.matrix_world
        bounds = None
        cache_key = None
        cached = None
        if self.edit_mode:
            # Large selections and cages can otherwise traverse hundreds of
            # thousands of vertices on every camera redraw. Cache exact display
            # results; transform invocation still collects a fresh selection.
            selected_count = sum(ob.data.total_vert_sel for ob in context.objects_in_mode_unique_data
                                 if ob.type == 'MESH' and ob.mode == 'EDIT')
            if selected_count >= DISPLAY_CACHE_THRESHOLD or context.scene.normal_align_edit_scale_cage:
                cache_key = display_cache_key(context, self._live_edit_meshes)
                cached = profile_idle_call("display cache lookup", lambda c: self._display_cache.get(cache_key), context)
                if cached is not None and not self._selection_probe_valid():
                    cached = None
                    self._display_cache.clear()
                if cached is None:
                    self.selection_cache.clear()
            else:
                self._display_cache.clear()
        if cached is not None:
            origin, rotation, bounds = cached
        else:
            if self.edit_mode and (sliding or use_fast_components(context.scene)):
                origin = profile_idle_call("component pivot", lambda c: component.pivot(c, component.selection(c, self.selection_cache)), context)
            elif self.edit_mode:
                origin = profile_idle_call("connected pivot", lambda c: connected_transform_pivot(c, selection_cache=self.selection_cache), context)
            else:
                origin, rotation = object_gizmo_frame(context)
            if origin is None:
                return
            if self.edit_mode:
                rotation = profile_idle_call("orientation", edit_gizmo_rotation, context, self.selection_cache)
            if self.edit_mode and context.scene.normal_align_edit_scale_cage and not sliding:
                try:
                    bounds = profile_idle_call("cage bounds", lambda c: scale_cage_bounds(c, rotation, pivot=origin, selection_cache=self.selection_cache), context)
                except (ValueError, RuntimeError, ReferenceError):
                    # Do not cache a transient failure during mesh replacement.
                    cache_key = None
            if combined and context.scene.normal_align_object_cage:
                try:
                    bounds = object_cage_bounds(context,rotation,origin)
                except (ValueError,RuntimeError,ReferenceError):
                    bounds = None
            if cache_key is not None:
                self._display_cache.store(cache_key, (origin, rotation, bounds))
        size = gizmo_size_factor(context)
        # Blender scales both custom drawing and GPU hit-testing through
        # Gizmo.matrix_world. Keep the pivot and transform math unscaled.
        if abs(self.center.scale_basis - .22 * size) > 1e-6:
            self.center.scale_basis = .22 * size
        center_basis = (context.region_data.view_rotation.to_matrix().to_4x4()
                        if self.edit_mode and context.region_data is not None else Matrix.Identity(4))
        center_basis.translation = origin
        if self.edit_mode: set_gizmo_basis(self.center,center_basis)
        else: self.center.matrix_basis = center_basis
        show_transform = not self.edit_mode or sliding or context.scene.normal_align_edit_show_gizmo
        set_gizmo_hidden(self.center,not show_transform)
        for kind,part,g in self.handles:
            if not self.edit_mode:
                if (combined and kind == 'MOVE_SIMPLE') or (not combined and kind not in {'MOVE_SIMPLE','PLANE'}):
                    set_gizmo_hidden(g,True)
                    continue
            if sliding and kind not in {'MOVE','PLANE'}:
                set_gizmo_hidden(g,True)
                continue
            if kind in {'CAGE_OUTLINE','CAGE_SCALE'}:
                if bounds is None:
                    set_gizmo_hidden(g,True)
                    continue
                cage_center, half = bounds['center'], bounds['half']
                if kind == 'CAGE_OUTLINE':
                    cage_matrix = (rotation @ Matrix.Diagonal(half)).to_4x4()
                    cage_matrix.translation = cage_center
                    set_gizmo_hidden(g,False)
                    g.cage_matrix = cage_matrix
                    set_gizmo_basis(g,Matrix.Translation(cage_center))
                    continue
                pos = cage_grip_position(bounds,rotation,part)
                grip_pivot = object_cage_grip_pivot(bounds,rotation,part)
                offset = rotation.transposed() @ (pos-grip_pivot)
                set_gizmo_hidden(g,cage_grip_axes(part,offset,half) is None)
                rv = context.region_data
                basis = rv.view_rotation.to_matrix().to_4x4() if rv is not None else Matrix.Identity(4)
                basis.translation = pos
                set_gizmo_basis(g,basis)
                if abs(g.scale_basis-size)>1e-6: g.scale_basis = size
                continue
            if not show_transform:
                set_gizmo_hidden(g,True)
                continue
            hidden = False
            if abs(g.scale_basis - size) > 1e-6:
                g.scale_basis = size
            if kind=='PLANE':
                u,v=(rotation.col['XYZ'.index(a)].copy() for a in part)
                basis=Matrix((u,v,u.cross(v).normalized())).transposed().to_4x4()
                # Hide planes only at very shallow angles, when their hit
                # area degenerates and dragging would be ill-conditioned.
                rv=context.region_data
                if rv is not None:
                    view=rv.view_rotation @ Vector((0,0,1))
                    hidden=abs(view.dot(basis.to_3x3().col[2]))<.10
            elif kind in {'VIEW','UNIFORM'}:
                rv=context.region_data
                basis=rv.view_rotation.to_matrix().to_4x4() if rv is not None else Matrix.Identity(4)
            else:
                basis=stable_axis_matrix(rotation.col['XYZ'.index(part)]).to_4x4()
            basis.translation=origin
            set_gizmo_hidden(g,hidden)
            if self.edit_mode: set_gizmo_basis(g,basis)
            else: g.matrix_basis=basis


class VIEW3D_GGT_normal_align_move(_NormalAlignGizmoMixin, bpy.types.GizmoGroup):
    bl_idname = 'VIEW3D_GGT_normal_align_move'


class VIEW3D_GGT_normal_align_edit(_NormalAlignGizmoMixin, bpy.types.GizmoGroup):
    edit_mode = True
    bl_idname = 'VIEW3D_GGT_normal_align_edit'
    bl_label = 'Normal Align Move Handles'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'SELECT', 'SHOW_MODAL_ALL'}


def draw_slide_tools(layout, scene):
    """Persistent mutually exclusive slide mode buttons."""
    row = layout.row(align=True)
    for mode, label in (('VERTEX', 'Vertex Slide'), ('EDGE', 'Edge Slide')):
        op = row.operator('mesh.normal_align_slide_mode', text=label,
                          depress=scene.normal_align_slide_mode == mode)
        op.mode = mode


def draw_edit_alignment_settings(layout, scene):
    layout.label(text='Normal Align v' + ADDON_VERSION)
    draw_slide_tools(layout, scene)
    layout.prop(scene, 'normal_align_slide_native_uv', text='Native Slide UV Correction')
    if scene.normal_align_slide_mode != 'OFF':
        layout.label(text='Drag Move handles; click the active Slide button to exit.')
        layout.label(text='Fast slide uses local rails; complex topology uses native slide.')
    layout.use_property_split = True
    layout.use_property_decorate = False
    ts = scene.tool_settings
    layout.prop(ts, 'snap_elements_base' if hasattr(ts,'snap_elements_base') else 'snap_elements', text='Snap Elements')
    layout.prop(scene, 'normal_align_snap_face_center', text='Face Center Snap')
    layout.prop(scene, 'normal_align_component_mode', text='Fast Transform', toggle=True)
    layout.prop(scene, 'normal_align_transform_only', text='Transform Only', toggle=True)
    if scene.normal_align_component_mode:
        layout.prop(scene, 'normal_align_fast_scope', text='Grab Scope')
        layout.label(text='Connected islands — deferred GPU transform' if linked_grab_scope(scene) else 'Components — fast component engine')
        layout.prop(scene, 'normal_align_edit_gizmo_orientation', text='Gizmo Orientation')
        if not scene.normal_align_transform_only:
            layout.prop(scene,'normal_align_v178_mode',text='Target')
            layout.prop(scene,'normal_align_edit_vertex_grab',text='Vertex Grab')
            layout.prop(scene,'normal_align_edit_grab',text='Grab Point')
            if scene.normal_align_edit_grab == 'BOUNDS':
                layout.prop(scene,'normal_align_edit_box_opposite',text='Opposite Face')
            layout.prop(scene.tool_settings,'use_snap_self',text='Snap to Same Mesh')
            draw_scene_alignment(layout, scene, edit=True)
            layout.label(text='Center / direct grab: surface align. Step overrides alignment.')
            layout.label(text='Discrete snap miss: use the Target dropdown.')
        layout.prop(scene, 'normal_align_edit_show_gizmo', text='Transform Gizmo')
        layout.prop(scene, 'normal_align_edit_scale_cage', text='Scale Cage')
        if scene.normal_align_edit_scale_cage:
            layout.prop(scene,'normal_align_cage_link_xy',text='Proportional XY')
            layout.prop(scene,'normal_align_edit_lock_corners',text='Lock Corners')
        layout.prop(scene, 'normal_align_edit_direct_grab', text='Direct Grab')
        layout.prop(scene, 'normal_align_edit_fast_preview', text='GPU Preview')
        layout.prop(scene, 'normal_align_edit_preview_style', text='Preview Style')
        if scene.normal_align_edit_preview_style == 'ADAPTIVE':
            layout.prop(scene, 'normal_align_hide_limit', text='Overlay Above Vertices')
        elif scene.normal_align_edit_preview_style == 'SHADED':
            layout.label(text='Hide source once per drag; dense meshes may pause at start.')
        layout.prop(scene, 'normal_align_edit_local_search', text='Cursor-Local Search')
        layout.prop(scene, 'normal_align_component_min_verts', text='Min Vertices (0 = always)')
        ts=scene.tool_settings
        layout.prop(ts, 'use_snap', text='Snapping')
        layout.prop(scene, 'normal_align_component_step', text='Step (Increment Snap)')
        if scene.normal_align_component_step:
            layout.label(text='Move: grid unit; Rotate: 5°; Scale: 0.1')
            layout.label(text='Shift: fine increments; Ctrl: temporarily off')
        soft_row=layout.row()
        soft_row.enabled=use_fast_components(scene)
        soft_row.prop(ts, 'use_proportional_edit', text='Soft Selection')
        if ts.use_proportional_edit and use_fast_components(scene):
            layout.prop(ts, 'proportional_edit_falloff', text='Falloff')
            layout.prop(ts, 'use_proportional_connected', text='Connected Only')
            layout.prop(ts, 'use_proportional_projected', text='Projected')
            if hasattr(ts,'proportional_size'): layout.prop(ts,'proportional_size',text='Radius')
            else: layout.prop(scene,'normal_align_component_radius',text='Radius')
        layout.operator('mesh.normal_align_duplicate_connected',icon='DUPLICATE')
        layout.label(text='Rigid islands; soft selection is for Components.' if linked_grab_scope(scene) else 'Selected components. Wheel adjusts soft radius.')
        return
    layout.prop(scene, 'normal_align_edit_gizmo_orientation', text='Gizmo Orientation')
    layout.prop(scene, 'normal_align_v178_mode', text='Target')
    layout.prop(scene, 'normal_align_edit_grab', text='Grab Point')
    if scene.normal_align_edit_grab == 'BOUNDS':
        layout.prop(scene,'normal_align_edit_box_opposite',text='Opposite Face')
    layout.prop(scene, 'normal_align_edit_vertex_grab', text='Vertex Grab')
    layout.prop(scene, 'normal_align_edit_scope', text='Move')
    layout.prop(scene, 'normal_align_edit_direct_grab', text='Direct Grab')
    layout.prop(scene, 'normal_align_edit_show_gizmo', text='Transform Gizmo')
    layout.prop(scene, 'normal_align_edit_scale_cage', text='Scale Cage')
    if scene.normal_align_edit_scale_cage:
        layout.prop(scene,'normal_align_cage_link_xy',text='Proportional XY')
        layout.prop(scene,'normal_align_edit_lock_corners',text='Lock Corners')
    layout.prop(scene, 'normal_align_edit_local_search', text='Cursor-Local Search')
    layout.prop(scene, 'normal_align_normal_preview', text='GPU Preview in Normal Mode')
    if scene.normal_align_normal_preview:
        layout.prop(scene, 'normal_align_edit_preview_style', text='Preview Style')
        if scene.normal_align_edit_preview_style == 'ADAPTIVE':
            layout.prop(scene, 'normal_align_hide_limit', text='Overlay Above Vertices')
        elif scene.normal_align_edit_preview_style == 'SHADED':
            layout.label(text='Hide source once per drag; dense meshes may pause at start.')
        layout.label(text='Dense meshes: GPU preview, commit on release.')
    layout.label(text='Vertex grab: magnet + Vertex; Ctrl toggles')
    layout.prop(scene.tool_settings, 'use_snap_self', text='Snap to Same Mesh')
    if scene.normal_align_edit_scale_cage:
        layout.label(text='Cage: magnet + Vertex snap; Ctrl toggles')
    layout.operator('mesh.normal_align_duplicate_connected', icon='DUPLICATE')
    layout.separator()
    draw_scene_alignment(layout, scene, edit=True)
    layout.label(text='Drag a vertex, edge, face or center ring.')
    layout.label(text='Release, then F9 to adjust the last alignment.')


def draw_object_alignment_settings(layout, scene):
    layout.use_property_split = True
    layout.use_property_decorate = False
    layout.prop(scene, 'normal_align_v178_grab', text='Source Grab')
    if scene.normal_align_v178_grab == 'BOUNDS':
        layout.prop(scene,'normal_align_object_box_opposite',text='Opposite Face')
    layout.prop(scene, 'normal_align_object_direct_grab', text='Direct Grab')
    if scene.normal_align_v178_grab == 'FACE':
        layout.prop(scene, 'normal_align_object_auto_vertex_grab', text='Auto Vertex Grab')
    layout.prop(scene, 'normal_align_v178_mode', text='Target')
    # Keep Pivot Up accessible even when the current alignment preset hides Up Axis.
    if scene.normal_align_v178_grab not in {'FACE', 'BOUNDS'}:
        mode = scene.normal_align_object_face_alignment
        fully_locked = (scene.normal_align_object_lock_rotation and
                        all(scene.normal_align_object_lock_rotation_axes))
        if mode not in {'UPRIGHT', 'WORLD'} or fully_locked:
            layout.prop(scene, 'normal_align_v180_up_axis', text='Pivot Up')
    draw_scene_alignment(layout, scene)
    if scene.normal_align_v178_grab == 'FACE':
        layout.label(text='Vertex near cursor; otherwise face center.' if scene.normal_align_object_auto_vertex_grab else 'Face center contact; origin unchanged.')
    if scene.normal_align_v178_grab == 'BOUNDS':
        layout.label(text='Bounding-box contact; origin unchanged.')
    layout.label(text='Z: rotate 90° around the snap normal.')
    layout.label(text='Release, then F9 to adjust the last alignment.')
    layout.separator()
    if scene.normal_align_object_combined and scene.normal_align_object_cage:
        layout.prop(scene, 'normal_align_object_lock_corners', text='Lock Corners')
    layout.prop(scene, 'normal_align_object_scale_commit', text='Scale Commit')
    layout.prop(scene, 'normal_align_object_always_modifier', text='Always Add Modifier')
    if scene.normal_align_object_scale_commit == 'AUTO':
        layout.label(text='Existing modifiers may reevaluate after scaling.')
    if scene.normal_align_object_scale_commit != 'KEEP':
        layout.label(text='Linked duplicates keep the scale modifier.')


class OBJECT_OT_normal_align_reset_all(bpy.types.Operator):
    bl_idname = 'object.normal_align_reset_all'
    bl_label = 'Reset All Transforms'
    bl_description = ('Clear location, rotation and scale of selected objects, respecting Blender transform locks; '
                      'keep delta transforms and use native Clear behavior, not Apply')
    bl_options = {'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return (context.mode == 'OBJECT' and bool(context.selected_editable_objects)
                and all(op.poll() for op in (bpy.ops.object.location_clear,
                                             bpy.ops.object.rotation_clear,
                                             bpy.ops.object.scale_clear)))

    def execute(self, context):
        # Snapshot all base rotation representations and delta channels; native
        # clear operations remain responsible for locks and rotation semantics.
        props = ('location', 'rotation_euler', 'rotation_quaternion', 'rotation_axis_angle', 'scale',
                 'delta_location', 'delta_rotation_euler', 'delta_rotation_quaternion', 'delta_scale')
        try:
            snapshots = [(ob, ob.rotation_mode, {p: tuple(getattr(ob, p)) for p in props})
                         for ob in context.selected_editable_objects]
        except Exception as exc:
            self.report({'WARNING'}, 'Could not snapshot transforms: ' + str(exc))
            return {'CANCELLED'}
        try:
            for op in (bpy.ops.object.location_clear, bpy.ops.object.rotation_clear, bpy.ops.object.scale_clear):
                if 'FINISHED' not in op('EXEC_DEFAULT', False, clear_delta=False):
                    raise RuntimeError('A transform reset did not finish')
        except Exception as exc:
            failed = []
            for ob, mode, values in snapshots:
                try:
                    if ob.rotation_mode != mode:
                        ob.rotation_mode = mode
                    # Restore only changed channels; do not write untouched linked/read-only values.
                    for p, value in values.items():
                        try:
                            if tuple(getattr(ob, p)) != value:
                                setattr(ob, p, value)
                        except Exception as restore_exc:
                            failed.append(str(restore_exc))
                except Exception as restore_exc:
                    failed.append(str(restore_exc))
            redraw_gizmo_viewports(None, context)
            if failed:
                # Preserve native undo as the last recovery route if rollback itself fails.
                self.report({'ERROR'}, 'Reset rollback incomplete; use Undo: ' + str(exc))
                return {'FINISHED'}
            self.report({'WARNING'}, 'Reset cancelled; original transforms restored: ' + str(exc))
            return {'CANCELLED'}
        redraw_gizmo_viewports(None, context)
        return {'FINISHED'}


def draw_object_transform_reset(layout, context):
    box = layout.box()
    box.label(text='Reset Transforms')
    col = box.column(align=True)
    col.enabled = context.mode == 'OBJECT' and bool(context.selected_editable_objects)
    col.operator_context = 'EXEC_DEFAULT'
    col.operator('object.location_clear', text='Reset Location').clear_delta = False
    col.operator('object.rotation_clear', text='Reset Rotation').clear_delta = False
    col.operator('object.scale_clear', text='Reset Scale').clear_delta = False
    col.separator()
    col.operator('object.normal_align_reset_all', text='Reset All')


class VIEW3D_PT_normal_align_object_settings(bpy.types.Panel):
    bl_label = 'Normal Align Settings'
    bl_idname = 'VIEW3D_PT_normal_align_object_settings'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'
    bl_ui_units_x = 18

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def draw(self, context):
        draw_object_alignment_settings(self.layout, context.scene)
        draw_flip_pivot(self.layout, context)
        if (context.scene.normal_align_object_combined and context.scene.normal_align_v178_grab != 'ORIGIN'
                and object_grabbed_face_frame(context) is None):
            self.layout.label(text='Pick geometry to set the grab pivot.', icon='INFO')
        self.layout.separator()
        draw_gizmo_size(self.layout, context)
        self.layout.separator()
        native_row = self.layout.row()
        native_row.operator_context = 'INVOKE_DEFAULT'
        native_row.operator('object.normal_align_native', text='Native', icon='ORIENTATION_LOCAL')
        self.layout.separator()
        draw_object_transform_reset(self.layout, context)


class VIEW3D_PT_normal_align_edit_settings(bpy.types.Panel):
    bl_label = 'Normal Align Settings'
    bl_idname = 'VIEW3D_PT_normal_align_edit_settings'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'
    bl_ui_units_x = 18

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def draw(self, context):
        draw_edit_alignment_settings(self.layout, context.scene)
        self.layout.separator()
        draw_gizmo_size(self.layout, context)


class VIEW3D_PT_normal_align(bpy.types.Panel):
    bl_label='Normal Align'; bl_idname='VIEW3D_PT_normal_align'; bl_space_type='VIEW_3D'; bl_region_type='UI'; bl_category='Normal Align'
    def draw(self,c):
        l=self.layout
        draw_gizmo_size(l, c)
        if c.mode == 'EDIT_MESH':
            draw_edit_alignment_settings(l, c.scene)
            return
        native_row = l.row()
        native_row.operator_context = 'INVOKE_DEFAULT'
        native_row.operator('object.normal_align_native', text='Normal Align - Native Move', icon='ORIENTATION_LOCAL')
        l.prop(c.scene, 'normal_align_object_show_gizmo', text='Transform Gizmo')
        l.prop(c.scene, 'normal_align_object_combined', text='Combined Gizmo')
        if c.scene.normal_align_object_combined:
            l.prop(c.scene, 'normal_align_object_transform_only', text='Transform Only')
            l.prop(c.scene, 'normal_align_object_orientation', text='Orientation')
            draw_flip_pivot(l, c)
            l.prop(c.scene, 'normal_align_object_cage', text='Scale Cage')
            if c.scene.normal_align_object_cage:
                l.prop(c.scene, 'normal_align_object_link_xy', text='Proportional XY')
        l.label(text='Native Move preset has no default shortcut.')
        l.separator()
        draw_object_alignment_settings(l, c.scene)
        if c.mode == 'OBJECT':
            draw_object_transform_reset(l, c)
        l.label(text='Settings remembered in this scene.')
        l.label(text='R: reset rotations.')
        l.label(text='Arrows: rotate 90 degrees; X: opposite contact.')
        l.label(text='Edit Mode: drag a selected vertex, edge, face or center ring.')
        l.label(text='F3 > Normal Align also works.')
        l.label(text='Use Advanced toolbar tool for custom picking.')
        l.label(text='Drag white pivot ring: live normal alignment.')
        l.label(text='Drag mesh: advanced custom alignment.')
        l.label(text='Release to confirm. F9: adjust.')

# Sidebar visibility is an add-on preference, not a scene setting.
_panel_registered = False


def set_sidebar_visible(visible):
    global _panel_registered
    if visible and not _panel_registered:
        bpy.utils.register_class(VIEW3D_PT_normal_align)
        _panel_registered = True
    elif not visible and _panel_registered:
        bpy.utils.unregister_class(VIEW3D_PT_normal_align)
        _panel_registered = False


def redraw_gizmo_viewports(self, context):
    clear_box_hover()
    wm = context.window_manager
    if wm:
        for window in wm.windows:
            if window.screen:
                for area in window.screen.areas:
                    if area.type == 'VIEW_3D':
                        area.tag_redraw()


def update_sidebar_visibility(self, context):
    set_sidebar_visible(self.show_sidebar_panel)
    redraw_gizmo_viewports(self, context)


class NORMALALIGN_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__ or __name__

    show_sidebar_panel: BoolProperty(
        name='Show Sidebar Panel',
        description='Show the Normal Align tab in the 3D View sidebar',
        default=False,
        update=update_sidebar_visibility,
    )

    gizmo_size: IntProperty(
        name='Gizmo Size',
        description='Resize Normal Align Edit Mode transform handles, relative to their default size',
        default=100,
        min=25,
        max=250,
        subtype='PERCENTAGE',
        update=redraw_gizmo_viewports,
    )

    object_gizmo_size: IntProperty(
        name='Object Mode Gizmo Size',
        description='Resize Normal Align Object Mode transform handles independently of Edit Mode',
        default=100,
        min=25,
        max=250,
        subtype='PERCENTAGE',
        update=redraw_gizmo_viewports,
    )

    gizmo_thickness: FloatProperty(
        name='Edit Mode Gizmo Thickness',
        description='Line thickness of Normal Align Edit Mode rings, cage and move shafts',
        default=1.0, min=1.0, max=6.0, precision=1,
        update=redraw_gizmo_viewports,
    )

    object_gizmo_thickness: FloatProperty(
        name='Object Mode Gizmo Thickness',
        description='Line thickness of Normal Align Object Mode rings, cage and move shafts',
        default=1.0, min=1.0, max=6.0, precision=1,
        update=redraw_gizmo_viewports,
    )

    repeat_snap_cache: BoolProperty(
        name='Experimental: Reuse Stationary BVH',
        description='Reuse target BVH between consecutive GPU surface drags of the same linked island. Disable if snapping is inaccurate. Not for external scripted mesh edits',
        default=False,
        update=lambda self, context: _repeat_snap.clear(),
    )

    def draw(self, context):
        self.layout.label(text='Normal Align v' + ADDON_VERSION)
        self.layout.prop(self, 'show_sidebar_panel')
        self.layout.prop(self, 'object_gizmo_size', slider=True)
        self.layout.prop(self, 'object_gizmo_thickness', slider=True)
        self.layout.prop(self, 'gizmo_size', text='Edit Mode Gizmo Size', slider=True)
        self.layout.prop(self, 'gizmo_thickness', slider=True)
        self.layout.prop(self, 'repeat_snap_cache')


class VIEW3D_WST_normal_align(bpy.types.WorkSpaceTool):
    bl_space_type = 'VIEW_3D'
    bl_context_mode = 'OBJECT'
    bl_idname = 'normal_align.drag_tool'
    bl_label = 'Normal Align'
    bl_description = 'Drag the white pivot ring for live surface alignment, or drag mesh for advanced alignment'
    bl_icon = (Path(__file__).parent / 'icons' / 'normal_align_mono_v172').as_posix()
    bl_widget = 'VIEW3D_GGT_normal_align_move'
    bl_operator = 'object.normal_align_pick'
    bl_keymap = (
        ('view3d.normal_align_box_hover', {'type':'MOUSEMOVE','value':'ANY','any':True}, None),
        ('object.normal_align_pick', {'type': 'LEFTMOUSE', 'value': 'CLICK_DRAG'}, None),
        ('object.normal_align_face_anchor', {'type': 'LEFTMOUSE', 'value': 'CLICK'}, None),
        ('view3d.select', {'type': 'LEFTMOUSE', 'value': 'CLICK'}, None),
        ('view3d.select', {'type': 'LEFTMOUSE', 'value': 'CLICK', 'shift': True}, {'properties': [('toggle', True)]}),
    )

    @staticmethod
    def draw_settings(context, layout, tool):
        scene = context.scene
        is_header = context.region is not None and context.region.type == 'TOOL_HEADER'
        if not is_header:
            draw_gizmo_size(layout, context)
        layout.label(text='v' + ADDON_VERSION)
        layout.prop(scene, 'normal_align_object_show_gizmo', text='Gizmo', toggle=True)
        layout.prop(scene, 'normal_align_object_combined', text='Combined', toggle=True)
        if scene.normal_align_object_combined:
            layout.prop(scene, 'normal_align_object_transform_only', text='Transform', toggle=True)
            layout.prop(scene, 'normal_align_object_orientation', text='')
            draw_flip_pivot(layout, context)
            layout.prop(scene, 'normal_align_object_cage', text='Cage', toggle=True)
            if scene.normal_align_object_cage:
                layout.prop(scene, 'normal_align_object_link_xy', text='Link XY', toggle=True)
                if not is_header:
                    layout.prop(scene, 'normal_align_object_lock_corners', text='Lock Corners', toggle=True)
        layout.prop(scene.tool_settings,'use_snap',text='Snap',toggle=True)
        # Face grab derives its normal from geometry rather than a pivot axis.
        if not is_header and scene.normal_align_v178_grab not in {'FACE','BOUNDS'}:
            layout.prop(scene, 'normal_align_v180_up_axis', text='Pivot Up')
        # Compact only the tool header; keep the Settings popover full width.
        if is_header:
            for prop, label in (('normal_align_v178_grab', 'Grab:'),
                                ('normal_align_v178_mode', 'Target:')):
                group = layout.row(align=True)
                group.label(text=label)
                field = group.row(align=True)
                field.ui_units_x = 3.5
                field.prop(scene, prop, text='')
                if prop == 'normal_align_v178_grab' and scene.normal_align_v178_grab == 'BOUNDS':
                    layout.prop(scene,'normal_align_object_box_opposite',text='Opposite',toggle=True)
        else:
            layout.prop(scene, 'normal_align_v178_grab', text='Grab')
            if scene.normal_align_v178_grab == 'BOUNDS':
                layout.prop(scene,'normal_align_object_box_opposite',text='Opposite Face',toggle=True)
            layout.prop(scene, 'normal_align_v178_mode', text='Target')
        alignment_prop = 'normal_align_object_face_alignment'
        layout.prop(scene, alignment_prop, text='Alignment')
        draw_rotation_lock(layout, scene, 'normal_align_object_lock_rotation', 'normal_align_object_lock_rotation_axes')
        layout.popover(panel='VIEW3D_PT_normal_align_object_settings', text='Settings')


class VIEW3D_WST_normal_align_edit(bpy.types.WorkSpaceTool):
    bl_space_type = 'VIEW_3D'
    bl_context_mode = 'EDIT_MESH'
    bl_idname = 'normal_align.edit_tool'
    bl_label = 'Normal Align'
    bl_description = 'Drag a vertex, edge, face or white center ring to align connected geometry; no selection needed in Smart mode'
    bl_icon = VIEW3D_WST_normal_align.bl_icon
    bl_widget = 'VIEW3D_GGT_normal_align_edit'
    bl_operator = 'mesh.normal_align_pick'
    bl_keymap = (
        ('view3d.normal_align_box_hover', {'type':'MOUSEMOVE','value':'ANY','any':True}, None),
        # Tool-local shortcut: never change Blender's native duplicate keymaps.
        ('mesh.normal_align_duplicate_connected', {'type': 'D', 'value': 'PRESS', 'ctrl': True, 'shift': False, 'alt': False, 'oskey': False, 'repeat': False}, None),
        ('mesh.normal_align_component_transform', {'type': 'LEFTMOUSE', 'value': 'CLICK_DRAG', 'shift': False, 'ctrl': False, 'alt': False}, {'properties': [('operation','MOVE'),('axes','FREE'),('direct_drag',True),('from_handle',False)]}),
        ('mesh.normal_align_pick', {'type': 'LEFTMOUSE', 'value': 'CLICK_DRAG', 'shift': False, 'ctrl': False, 'alt': False}, {'properties': [('face_drag', True), ('pivot_drag', False)]}),
        ('view3d.select', {'type': 'LEFTMOUSE', 'value': 'CLICK'}, {'properties': [('deselect_all', True)]}),
        ('view3d.select', {'type': 'LEFTMOUSE', 'value': 'CLICK', 'shift': True}, {'properties': [('toggle', True)]}),
    )

    @staticmethod
    def draw_settings(context, layout, tool):
        scene = context.scene
        if context.region is not None and context.region.type == 'TOOL_HEADER':
            row = layout.row(align=True)
            row.prop(scene, 'normal_align_component_mode', text='Fast Transform', toggle=True)
            row.prop(scene, 'normal_align_transform_only', text='Transform Only', toggle=True)
            row.prop(scene, 'normal_align_fast_scope' if scene.normal_align_component_mode else 'normal_align_edit_scope', text='Move')
            row.prop(scene.tool_settings, 'use_snap', text='', icon='SNAP_ON' if scene.tool_settings.use_snap else 'SNAP_OFF', toggle=True)
            if scene.normal_align_component_mode:
                row.prop(scene,'normal_align_component_step',text='Step',toggle=True)
                soft = row.row(align=True)
                soft.enabled = use_fast_components(scene)
                soft.prop(scene.tool_settings,'use_proportional_edit',text='Soft',toggle=True)
            row.prop(scene,'normal_align_edit_show_gizmo',text='Gizmo',toggle=True)
            row.prop(scene,'normal_align_edit_scale_cage',text='Cage',toggle=True)
            if scene.normal_align_edit_scale_cage:
                row.prop(scene,'normal_align_cage_link_xy',text='Link XY',toggle=True)
                row.prop(scene,'normal_align_edit_lock_corners',text='Lock Corners',toggle=True)
            row.operator('mesh.normal_align_duplicate_connected',text='',icon='DUPLICATE')
            draw_slide_tools(layout, scene)
            if not scene.normal_align_transform_only:
                if scene.normal_align_edit_grab == 'BOUNDS':
                    layout.prop(scene,'normal_align_edit_box_opposite',text='Opposite',toggle=True)
                layout.prop(scene, 'normal_align_edit_alignment', text='Alignment')
                draw_rotation_lock(layout, scene, 'normal_align_edit_lock_rotation', 'normal_align_edit_lock_rotation_axes')
            layout.popover(panel='VIEW3D_PT_normal_align_edit_settings',text='Settings')
        else:
            draw_edit_alignment_settings(layout, scene)
            draw_gizmo_size(layout, context)


classes=(VIEW3D_OT_normal_align_box_hover,slide.MESH_OT_normal_align_slide_mode,slide.MESH_OT_normal_align_slide,OBJECT_OT_normal_align,OBJECT_OT_normal_align_native,OBJECT_OT_normal_align_face_anchor,OBJECT_OT_normal_align_flip_pivot,OBJECT_OT_normal_align_reset_all,OBJECT_OT_normal_align_handle_transform,OBJECT_OT_normal_align_rotate,OBJECT_OT_normal_align_cage_scale,MESH_OT_normal_align_edit,MESH_OT_normal_align_axis_move,MESH_OT_normal_align_plane_move,MESH_OT_normal_align_shape_transform,MESH_OT_normal_align_duplicate_connected,VIEW3D_GT_normal_align_handle,VIEW3D_GT_normal_align_edit_handle,VIEW3D_GGT_normal_align_move,VIEW3D_GGT_normal_align_edit,VIEW3D_PT_normal_align_edit_settings,VIEW3D_PT_normal_align_object_settings,NORMALALIGN_Preferences)
_registration_cleanup = []

# Distinguish an unavailable private lookup from a successful lookup with no match.
_TOOL_LOOKUP_UNAVAILABLE = object()


def registered_workspace_tool(tool_cls):
    """Best-effort stale tool lookup; public registration is the fallback."""
    try:
        from bl_ui.space_toolsystem_common import ToolSelectPanelHelper
        panel = ToolSelectPanelHelper._tool_class_from_space_type(tool_cls.bl_space_type)
        if panel is None:
            return _TOOL_LOOKUP_UNAVAILABLE
        tools = panel._tools.get(tool_cls.bl_context_mode, ())
        return next((item for item in panel._tools_flatten(tools)
                     if getattr(item, 'idname', None) == tool_cls.bl_idname), None)
    except (ImportError, AttributeError, TypeError, KeyError, RuntimeError, ValueError):
        # Private Blender UI internals are not a requirement for a fresh install.
        return _TOOL_LOOKUP_UNAVAILABLE


def workspace_tool_matches(tool_cls, definition):
    """Recognize our actual tool, including copied definitions on newer APIs."""
    if definition is None or definition is _TOOL_LOOKUP_UNAVAILABLE:
        return False
    if definition is getattr(tool_cls, '_bl_tool', None):
        return True
    callback = getattr(tool_cls, 'draw_settings', None)
    return (callback is not None
            and getattr(definition, 'idname', None) == tool_cls.bl_idname
            and getattr(definition, 'draw_settings', None) is callback)


def register_workspace_tool(tool_cls):
    # Reloads can leave a ToolDef referring to an older Python class. Blender's
    # unregister_tool expects that exact definition, not the replacement class.
    stale = registered_workspace_tool(tool_cls)
    if stale is not None and stale is not _TOOL_LOOKUP_UNAVAILABLE:
        owner = getattr(getattr(stale, 'draw_settings', None), '__module__', '')
        if owner != __name__:
            # Never steal a toolbar entry from a separately enabled add-on.
            raise RuntimeError('Normal Align toolbar already registered by another module: '
                               + (owner or 'unknown') + '. Disable duplicate installations and restart Blender.')
        from types import SimpleNamespace
        old_tool = SimpleNamespace(bl_space_type=tool_cls.bl_space_type,
                                   bl_context_mode=tool_cls.bl_context_mode,
                                   _bl_tool=stale)
        bpy.utils.unregister_tool(old_tool)
        remaining = registered_workspace_tool(tool_cls)
        if remaining is not None and remaining is not _TOOL_LOOKUP_UNAVAILABLE:
            raise RuntimeError('Normal Align could not remove a stale toolbar entry; restart Blender.')
    previous_definition = getattr(tool_cls, '_bl_tool', None)
    try:
        bpy.utils.register_tool(tool_cls, after={'builtin.transform'}, separator=False, group=False)
        current = registered_workspace_tool(tool_cls)
        if current is _TOOL_LOOKUP_UNAVAILABLE:
            return  # Trust the public API when introspection is unavailable.
        if workspace_tool_matches(tool_cls, current):
            # Keep the actual toolbar definition for the public unregister API.
            if current is not getattr(tool_cls, '_bl_tool', None):
                tool_cls._bl_tool = current
            return
        if current is None:
            raise RuntimeError('Normal Align toolbar registration did not acquire its tool ID; restart Blender.')
        # Never delete a foreign or replacement tool on an ambiguous result.
        raise RuntimeError('Normal Align toolbar registration found an unrelated tool definition; restart Blender.')
    except Exception:
        # _register_impl has not yet recorded this tool's cleanup callback.
        # Roll back a partially inserted tool here, without touching foreign IDs.
        try:
            current = registered_workspace_tool(tool_cls)
            if workspace_tool_matches(tool_cls, current):
                tool_cls._bl_tool = current
                bpy.utils.unregister_tool(tool_cls)
            elif (current is _TOOL_LOOKUP_UNAVAILABLE
                  and getattr(tool_cls, '_bl_tool', None) is not previous_definition
                  and getattr(tool_cls, '_bl_tool', None) is not None):
                bpy.utils.unregister_tool(tool_cls)
        except Exception as exc:
            print('Normal Align toolbar rollback:', exc)
        raise


def unregister_workspace_tool(tool_cls):
    # Use the actual registered definition; never remove a known replacement.
    current = registered_workspace_tool(tool_cls)
    if current is _TOOL_LOOKUP_UNAVAILABLE:
        bpy.utils.unregister_tool(tool_cls)
    elif workspace_tool_matches(tool_cls, current):
        tool_cls._bl_tool = current
        bpy.utils.unregister_tool(tool_cls)


def rollback_registration():
    global _preview_overlay
    while _registration_cleanup:
        cleanup = _registration_cleanup.pop()
        try:
            cleanup()
        except Exception as exc:
            print('Normal Align cleanup:', exc)
    _preview_overlay = None


def check_legacy_component_conflict():
    for name in bpy.context.preferences.addons.keys():
        leaf = name.rsplit('.', 1)[-1].lower().replace('-', '_')
        if leaf in {'fast_component_transform', 'fastcomponenttransform'}:
            raise RuntimeError('Normal Align includes Fast Component Transform. Disable the standalone add-on before enabling Normal Align.')
    if (getattr(bpy.types.Scene, 'normal_align_component_step', None) is not None
            or getattr(bpy.types, 'MESH_OT_normal_align_component_transform', None) is not None):
        raise RuntimeError('Normal Align component registration already exists. Disable the conflicting add-on or restart Blender before enabling Normal Align.')


def register():
    if _registration_cleanup:
        return
    check_legacy_component_conflict()
    try:
        _register_impl()
    except Exception:
        rollback_registration()
        raise


def _register_impl():
    global _preview_overlay
    component.register()
    _registration_cleanup.append(component.unregister)
    for cls in classes:
        bpy.utils.register_class(cls)
        _registration_cleanup.append(lambda cls=cls: bpy.utils.unregister_class(cls))
    bpy.types.Scene.normal_align_slide_mode=EnumProperty(name='Slide Mode',items=slide.MODES,default='OFF',update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_slide_mode'))
    bpy.types.Scene.normal_align_slide_native_uv=BoolProperty(name='Native Slide UV Correction',description='Use the native slide for UV and face attribute correction instead of the fast geometry-only GPU slide',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_slide_native_uv'))
    bpy.types.Scene.normal_align_transform_only=BoolProperty(name='Transform Only',description='Disable all target snapping and automatic surface alignment in Edit Mode; Ctrl and Step increments remain available',default=False,update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_transform_only'))
    bpy.types.Scene.normal_align_component_mode=BoolProperty(name='Fast Transform',description='Enable deferred GPU transforms; choose Connected or Components for movement scope',default=False,update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_component_mode'))
    # Keep enum order/identifiers stable for settings saved in earlier versions.
    bpy.types.Scene.normal_align_fast_scope=EnumProperty(name='Fast Grab Scope',items=[('AUTO','Auto (Components)','Legacy Auto setting; always use the component engine'),('LINKED','Smart Element Grab','Explicitly transform whole visible connected islands with the linked GPU preview'),('COMPONENTS','Selected Only','Fast transform of only selected vertices, edges or faces')],default='LINKED',update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_fast_scope'))
    bpy.types.Scene.normal_align_edit_fast_preview=BoolProperty(name='Fast Transform Preview',description='On dense Edit Mode meshes, use a GPU preview for supported selections up to 50k affected vertices and commit on release',default=True)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_fast_preview'))
    bpy.types.Scene.normal_align_normal_preview=BoolProperty(name='GPU Preview in Normal Mode',description='Optional deferred preview in original Normal Align mode on dense meshes; off uses live mesh updates',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_normal_preview'))
    bpy.types.Scene.normal_align_edit_preview_style=EnumProperty(name='Preview Style', items=[('SHADED','Shaded + Hide Original','Use viewport material colors and Studio Light or approximate MatCap shading; temporarily hide the source island'),('WIRE','Wireframe','Keep original geometry visible and draw a wire preview'),('SHADED_OVERLAY','Shaded Overlay (Fast)','Draw shaded moving geometry without changing source visibility; original stays visible until release'),('ADAPTIVE','Adaptive Dense Preview','Hide original on smaller meshes; use shaded overlay above the vertex threshold')], default='SHADED')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_preview_style'))
    bpy.types.Scene.normal_align_adaptive_preview=BoolProperty(name='Adaptive Dense Preview',description='Legacy scene setting; choose Adaptive Dense Preview in Preview Style instead',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_adaptive_preview'))
    bpy.types.Scene.normal_align_hide_limit=IntProperty(name='Overlay Above Vertices',description='At or above this total Edit Mode vertex count, use shaded overlay instead of hiding source geometry',default=500000,min=1,max=100000000)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_hide_limit'))
    bpy.types.Scene.normal_align_edit_local_search=BoolProperty(name='Cursor-Local Search',description='Evaluate only faces and neighboring snap elements near the cursor; disable for exhaustive search or loose geometry',default=True)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_local_search'))
    bpy.types.Scene.normal_align_object_show_gizmo=BoolProperty(name='Object Mode Transform Gizmo', description='Show Normal Align arrows, plane handles and center ring in Object Mode; mesh dragging remains available', default=True, update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_show_gizmo'))
    bpy.types.Scene.normal_align_object_combined=BoolProperty(name='Combined Object Gizmo',description='Show the Edit Mode style move, rotate and scale handles in Object Mode',default=True,update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_combined'))
    bpy.types.Scene.normal_align_object_transform_only=BoolProperty(name='Object Transform Only',description='Direct mesh and center drags translate without surface alignment in Combined mode',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_transform_only'))
    bpy.types.Scene.normal_align_object_orientation=EnumProperty(name='Object Gizmo Orientation',items=[('LOCAL','Auto / Face','Follow the remembered grab normal and heading; otherwise object axes'),('OBJECT','Local','Active object axes'),('GLOBAL','Global','World axes')],default='LOCAL',update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_orientation'))
    bpy.types.Scene.normal_align_object_cage=BoolProperty(name='Object Scale Cage',description='Show the oriented bounding box and scaling grips in Combined mode',default=False,update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_cage'))
    bpy.types.Scene.normal_align_object_link_xy=BoolProperty(name='Object Proportional XY',description='Scale cage XY grips proportionally around the active gizmo pivot without changing the Z factor',default=False,update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_link_xy'))
    bpy.types.Scene.normal_align_object_lock_corners=BoolProperty(name='Lock Corners',description='Lock corner grips to uniform XYZ scaling; otherwise drag freely in the view plane with independent XYZ factors. The opposite corner stays fixed',default=False,update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_lock_corners'))
    bpy.types.Scene.normal_align_object_scale_commit = EnumProperty(
        name='Scale Commit', items=[
            ('AUTO', 'Auto Apply', 'Bake only the Normal Align transform on release for single-user meshes, even with other modifiers; linked duplicates keep the modifier and upstream geometry may change'),
            ('SAFE', 'Safe Apply', 'Bake only single-user meshes when no other modifiers or shape keys require the final deformation'),
            ('KEEP', 'Keep Modifier', 'Keep the final Normal Align Transform live and editable')],
        default='AUTO')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_scale_commit'))
    bpy.types.Scene.normal_align_object_always_modifier = BoolProperty(
        name='Always Add Modifier', description='Use Normal Align Transform for every Combined or Cage scale, even when ordinary object scaling is exact; reuse the last unpinned stage', default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_always_modifier'))
    bpy.types.Scene.normal_align_edit_show_gizmo=BoolProperty(name='Transform Gizmo', description='Show move, rotate, scale and center alignment handles independently of the scale cage', default=True, update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_show_gizmo'))
    bpy.types.Scene.normal_align_edit_scale_cage=BoolProperty(name='Scale Cage', description='Show oriented bounds and two-axis scale grips around the affected mesh', default=False, update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_scale_cage'))
    bpy.types.Scene.normal_align_cage_link_xy=BoolProperty(name='Proportional XY',description='XY cage edge grips scale X and Y together around the opposite cage edge, keeping Z unchanged',default=False,update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_cage_link_xy'))
    bpy.types.Scene.normal_align_edit_lock_corners=BoolProperty(name='Lock Corners',description='Lock corner grips to uniform XYZ scaling; otherwise free-scale in the view plane with the opposite corner fixed',default=False,update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_lock_corners'))
    bpy.types.Scene.normal_align_edit_gizmo_orientation=EnumProperty(name='Gizmo Orientation', items=EDIT_GIZMO_ORIENTATION_ITEMS, default='NORMAL', update=redraw_edit_orientation)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_gizmo_orientation'))
    bpy.types.Scene.normal_align_edit_alignment=EnumProperty(name='Edit Alignment', items=EDIT_ALIGNMENT_ITEMS, default='SURFACE')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_alignment'))
    for mode in ('object', 'edit'):
        prop_name = 'normal_align_' + mode + '_lock_rotation'
        setattr(bpy.types.Scene, prop_name, BoolProperty(name='Lock Rotation', default=False, description='Preserve rotation during surface snapping; manual gizmo rotation remains available'))
        _registration_cleanup.append(lambda n=prop_name: delattr(bpy.types.Scene, n))
        axes_name = prop_name + '_axes'
        setattr(bpy.types.Scene, axes_name, BoolVectorProperty(name='Rotation Lock Axes', size=3, default=(True,True,True), description='Lock relative rotation on selected axes. Z alone aligns the surface normal and preserves heading'))
        _registration_cleanup.append(lambda n=axes_name: delattr(bpy.types.Scene, n))
    bpy.types.Scene.normal_align_snap_face_center=BoolProperty(name='Face Center Snap',description='Include face centers in Normal Align geometry snapping when the magnet is active',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_snap_face_center'))
    bpy.types.Scene.normal_align_edit_grab=EnumProperty(name='Grab Point',items=[('FACE_CENTER','Element Center','Use the vertex, edge midpoint or face center'),('SURFACE_POINT','Surface Point','Use the vertex or exact clicked point on an edge or face'),('BOUNDS','Bounding Box','Use the bounding box of the selected components or connected islands')],default='FACE_CENTER',update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_grab'))
    bpy.types.Scene.normal_align_edit_box_opposite = BoolProperty(
        name='Opposite Face', default=False,
        description='Use the opposite side of the hovered bounding box as the snap contact; blue indicates hover and orange indicates the opposite contact',
        update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_box_opposite'))
    bpy.types.Scene.normal_align_edit_vertex_grab=EnumProperty(name='Vertex Grab', items=[('POSITION','Vertex Snap + Align','Use Blender Vertex snapping when enabled; otherwise align to the selected surface target'),('ALIGNMENT','Use Target / Align','Use the selected target type and normal alignment settings'),('TRANSLATE','Vertex Snap Only','Snap to vertices without rotation when enabled; otherwise use normal surface alignment')], default='POSITION')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_vertex_grab'))
    bpy.types.Scene.normal_align_edit_scope=EnumProperty(name='Move Scope',items=[('SMART','Smart Element Grab','Move all visible connected islands touched by the selected vertices, edges or faces'),('SELECTED','Selected Only','Move only selected vertices, even if this deforms connected unselected geometry')],default='SMART')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_scope'))
    bpy.types.Scene.normal_align_edit_direct_grab=BoolProperty(name='Direct Grab',description='Drag any visible vertex, edge or face without preselection; dragging an already selected element retains the selection',default=True)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_direct_grab'))
    bpy.types.Scene.normal_align_edit_twist=FloatProperty(name='Twist',subtype='ANGLE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_twist'))
    bpy.types.Scene.normal_align_edit_offset=FloatProperty(name='Surface Offset',subtype='DISTANCE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_offset'))
    bpy.types.Scene.normal_align_edit_pitch=FloatProperty(name='Up / Down',subtype='ANGLE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_pitch'))
    bpy.types.Scene.normal_align_edit_yaw=FloatProperty(name='Left / Right',subtype='ANGLE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_yaw'))
    bpy.types.Scene.normal_align_edit_axis_flip=BoolProperty(name='Opposite Contact (X)',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_axis_flip'))
    bpy.types.Scene.normal_align_edit_flip=BoolProperty(name='Oppose Grabbed Normal',default=True,description='Align the grabbed element normal toward the target surface')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_edit_flip'))
    bpy.types.Scene.normal_align_v178_grab=EnumProperty(name='Source Grab',items=GRAB_ITEMS,default='ORIGIN',update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_grab'))
    bpy.types.Scene.normal_align_object_box_opposite = BoolProperty(
        name='Opposite Face', default=False,
        description='Use the opposite side of the hovered bounding box as the snap contact; blue indicates hover and orange indicates the opposite contact',
        update=redraw_gizmo_viewports)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_box_opposite'))
    bpy.types.Scene.normal_align_object_direct_grab = BoolProperty(
        name='Direct Grab', default=True,
        description='Drag a visible unselected mesh directly from its face or nearby vertex; select the source automatically and restore the old selection on cancel')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_direct_grab'))
    bpy.types.Scene.normal_align_object_auto_vertex_grab = BoolProperty(
        name='Auto Vertex Grab', default=True,
        description='In Face grab mode, use a nearby vertex as the contact pivot while retaining its supporting face normal; otherwise use the face center')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_object_auto_vertex_grab'))
    bpy.types.Scene.normal_align_v178_mode=EnumProperty(name='Normal Mode',items=TARGET_ITEMS,default='FACE')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_mode'))
    bpy.types.Scene.normal_align_v112_alignment=EnumProperty(name='Alignment',items=[('PIVOT','Pivot + Grabbed Face','Snap the selected grab point and align the grabbed normal to the target normal'),('SURFACE','Surface + Face Edges','Align normals and actual face edges'),('AXIS','Local Axis to Surface','Align an original local axis to the surface normal and use target axes for heading'),('UPRIGHT','Local Up to Surface','Rotate the original local up axis outward along the target normal, independent of the grabbed face'),('WORLD','World Axis to Surface','Align a chosen local axis to the surface normal and use projected world axes for heading'),('LOCAL','Match Target XYZ','Match existing target axes by rotating the whole object'),('POSITION','Position Only','Snap to the target without changing rotation') ],default='SURFACE')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v112_alignment'))
    bpy.types.Scene.normal_align_v180_up_axis=EnumProperty(name='Up Axis',items=UP_AXIS_ITEMS,default='+Z')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v180_up_axis'))
    bpy.types.Scene.normal_align_v181_world_axis=EnumProperty(name='World Heading Axis',items=WORLD_AXIS_ITEMS,default='+X')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v181_world_axis'))
    bpy.types.Scene.normal_align_v178_axis=EnumProperty(name='Source Normal Axis',items=AXIS_ITEMS,default='AUTO')
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_axis'))
    bpy.types.Scene.normal_align_v178_heading=BoolProperty(name='Align Surface Heading',default=True)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_heading'))
    bpy.types.Scene.normal_align_v178_flip=BoolProperty(name='Oppose Normals',default=True)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_flip'))
    bpy.types.Scene.normal_align_v178_pitch=FloatProperty(name='Up / Down',subtype='ANGLE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_pitch'))
    bpy.types.Scene.normal_align_v178_yaw=FloatProperty(name='Left / Right',subtype='ANGLE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_yaw'))
    bpy.types.Scene.normal_align_v178_axis_flip=BoolProperty(name='Opposite Contact (X)',default=False)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_axis_flip'))
    bpy.types.Scene.normal_align_v178_twist=FloatProperty(name='Twist',subtype='ANGLE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_twist'))
    bpy.types.Scene.normal_align_v178_offset=FloatProperty(name='Surface Offset',subtype='DISTANCE',default=0)
    _registration_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_v178_offset'))
    for name, prop in (
        ('alignment', EnumProperty(name='Alignment', items=EDIT_ALIGNMENT_ITEMS, default='PIVOT')),
        ('flip', BoolProperty(name='Oppose Normals', default=True)),
        ('twist', FloatProperty(name='Twist', subtype='ANGLE', default=0)),
        ('offset', FloatProperty(name='Surface Offset', subtype='DISTANCE', default=0)),
        ('pitch', FloatProperty(name='Up / Down', subtype='ANGLE', default=0)),
        ('yaw', FloatProperty(name='Left / Right', subtype='ANGLE', default=0)),
        ('axis_flip', BoolProperty(name='Opposite Contact (X)', default=True)),
    ):
        prop_name = 'normal_align_object_face_' + name
        setattr(bpy.types.Scene, prop_name, prop)
        _registration_cleanup.append(lambda n=prop_name: delattr(bpy.types.Scene, n))
    addon = bpy.context.preferences.addons.get(NORMALALIGN_Preferences.bl_idname)
    set_sidebar_visible(bool(addon and addon.preferences.show_sidebar_panel))
    _registration_cleanup.append(lambda: set_sidebar_visible(False))
    tool = VIEW3D_WST_normal_align
    try:
        icon_id = bpy.app.icons.new_triangles_from_file(tool.bl_icon + '.dat')
        if not icon_id:
            raise ValueError('Invalid icon')
        bpy.app.icons.release(icon_id)
    except (RuntimeError, ValueError, OSError):
        tool.bl_icon = 'ops.transform.transform'
        print('Normal Align: custom icon failed to load; using fallback')
    VIEW3D_WST_normal_align_edit.bl_icon = tool.bl_icon
    for tool_cls in (tool, VIEW3D_WST_normal_align_edit):
        register_workspace_tool(tool_cls)
        _registration_cleanup.append(lambda cls=tool_cls: unregister_workspace_tool(cls))
    hover_overlay = bpy.types.SpaceView3D.draw_handler_add(draw_box_hover, (), 'WINDOW', 'POST_VIEW')
    _registration_cleanup.append(lambda handle=hover_overlay: bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW'))
    _registration_cleanup.append(clear_box_hover)
    _preview_overlay = bpy.types.SpaceView3D.draw_handler_add(draw_edit_preview, (), 'WINDOW', 'POST_VIEW')
    _registration_cleanup.append(lambda handle=_preview_overlay: bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW'))
    for handlers, callback in (
        (bpy.app.handlers.depsgraph_update_post, invalidate_display_on_edit),
        (bpy.app.handlers.undo_pre, profile_history_pre),
        (bpy.app.handlers.undo_post, profile_history_post),
        (bpy.app.handlers.redo_pre, profile_history_pre),
        (bpy.app.handlers.redo_post, profile_history_post),
        (bpy.app.handlers.load_pre, invalidate_display_on_history),
        (bpy.app.handlers.load_pre, invalidate_repeat_on_load),
        (bpy.app.handlers.load_post, migrate_object_settings_on_load),
    ):
        handlers.append(callback)
        _registration_cleanup.append(lambda handlers=handlers, callback=callback: handlers.remove(callback) if callback in handlers else None)
    # Do not touch bpy.data.scenes or context.scene in register().
    schedule_object_settings_migration()


def cleanup_active_previews():
    for preview in tuple(_edit_previews.values()):
        preview.invalidated = True
        try:
            preview.restore_source(update=True)
        except Exception as exc:
            print('Normal Align preview cleanup:', exc)
    _edit_previews.clear()
    component.cancel_active_previews()
    clear_matcaps()


def unregister():
    global _history_started, _history_draw_pending
    _history_started = _history_draw_pending = None
    try:
        cleanup_active_previews()
        _preview_surface_shaders.clear()
        _idle_profile.clear()
        _post_commit_timing.clear()
        _repeat_snap.clear()
        _object_cage_projection_cache.clear()
        set_sidebar_visible(False)
    finally:
        rollback_registration()
if __name__=='__main__': register()
