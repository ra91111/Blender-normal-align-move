# SPDX-License-Identifier: GPL-3.0-or-later
"""Gizmo-driven, topology-constrained slide with a deferred GPU preview."""
from collections import defaultdict
from statistics import median
from time import perf_counter

import bpy
import bmesh
from bpy.props import EnumProperty
from bpy_extras import view3d_utils as vu
from mathutils import Vector

from . import component

MODES = [('OFF', 'Off', 'Normal Move gizmo'),
         ('VERTEX', 'Vertex Slide', 'Slide selected vertices along existing edges'),
         ('EDGE', 'Edge Slide', 'Slide selected edge paths across adjacent quad strips')]
AXES = [(a, a, 'Choose slide direction with the '+a+' handle')
        for a in ('X', 'Y', 'Z', 'XY', 'XZ', 'YZ', 'FREE')]


class UnsupportedSlide(ValueError):
    pass


def edge_strips(verts):
    """Return coherent sides of each selected, unbranched quad edge path.

    Winding of the adjacent faces labels the two sides. At a shared vertex
    each incident path edge must identify the same rail on a given side.
    Ambiguous, non-quad and non-manifold strips use the native slide instead.
    """
    chosen = set(verts)
    graph = {v: [e for e in v.link_edges if e.select and not e.hide
                 and e.other_vert(v) in chosen] for v in verts}
    if any(not 1 <= len(edges) <= 2 for edges in graph.values()):
        raise UnsupportedSlide('Select unbranched edge paths')
    unseen = set(verts)
    groups = []
    while unseen:
        seed = next(iter(unseen))
        # Find this connected selection, then start at an endpoint or any
        # vertex of a closed loop. Never scan the stationary mesh.
        group = {seed}
        stack = [seed]
        while stack:
            v = stack.pop()
            for e in graph[v]:
                other = e.other_vert(v)
                if other not in group:
                    group.add(other)
                    stack.append(other)
        unseen.difference_update(group)
        start = next((v for v in group if len(graph[v]) == 1), seed)
        current = start
        previous = None
        sides = (defaultdict(set), defaultdict(set))
        seen_edges = set()
        while True:
            edge = next((e for e in graph[current] if e != previous and e not in seen_edges), None)
            if edge is None:
                break
            seen_edges.add(edge)
            other = edge.other_vert(current)
            faces = [f for f in edge.link_faces if not f.hide]
            if not 1 <= len(faces) <= 2 or any(len(f.verts) != 4 for f in faces):
                raise UnsupportedSlide('Edge Slide requires a regular quad strip')
            used_sides = set()
            for face in faces:
                cycle = list(face.verts)
                i = cycle.index(current)
                if cycle[(i+1)%4] == other:
                    side = 0
                    a, b = cycle[(i-1)%4], cycle[(i+2)%4]
                elif cycle[(i-1)%4] == other:
                    side = 1
                    a, b = cycle[(i+1)%4], cycle[(i-2)%4]
                else:
                    raise UnsupportedSlide('Inconsistent face winding')
                if side in used_sides or a in chosen or b in chosen or a.hide or b.hide:
                    raise UnsupportedSlide('Ambiguous adjacent slide rails')
                used_sides.add(side)
                sides[side][current].add(a)
                sides[side][other].add(b)
            previous, current = edge, other
            if current == start:
                break
        if len(seen_edges) != sum(len(graph[v]) for v in group)//2:
            raise UnsupportedSlide('Ambiguous selected edge path')
        valid = []
        for side in sides:
            if not side:
                continue
            if set(side) != group or any(len(values) != 1 for values in side.values()):
                raise UnsupportedSlide('Irregular edge strip or partial boundary')
            valid.append({v: next(iter(targets)) for v, targets in side.items()})
        if not valid:
            raise UnsupportedSlide('No adjacent faces to slide across')
        groups.append((group, valid))
    return groups


def choose_vertex_rails(candidates, direction):
    """Choose an actual linked edge on each side of the screen direction."""
    positive = []
    negative = []
    for delta, screen in candidates:
        if screen.length <= 1e-5:
            continue
        score = screen.normalized().dot(direction)
        if score > .10:
            positive.append((score, delta, screen.dot(direction)))
        elif score < -.10:
            negative.append((-score, delta, -screen.dot(direction)))
    return (max(positive, key=lambda x:x[0], default=None),
            max(negative, key=lambda x:x[0], default=None))


def build_rails(snapshots, mode, project, direction):
    rails = {}
    lengths = ([], [])
    zero = (0., 0., 0.)
    for ob, bm, mat, inv, items in snapshots:
        selected = {v for v, _ in items}
        world = {}
        screens = {}
        def point(v):
            if v not in world:
                world[v] = mat @ v.co
                screens[v] = project(world[v])
            return world[v], screens[v]
        def candidate(v, target):
            a, sa = point(v)
            b, sb = point(target)
            return b-a, sb-sa if sa is not None and sb is not None else Vector((0.,0.))
        out = {}
        if mode == 'VERTEX':
            for v, _ in items:
                candidates = [candidate(v, e.other_vert(v)) for e in v.link_edges
                              if not e.hide and e.other_vert(v) not in selected
                              and not e.other_vert(v).hide]
                choices = choose_vertex_rails(candidates, direction)
                if not any(choice is not None for choice in choices):
                    raise UnsupportedSlide('No visible stationary edge in the drag direction')
                result = []
                for i, choice in enumerate(choices):
                    result.append(tuple(choice[1]) if choice else zero)
                    if choice:
                        lengths[i].append(choice[2])
                out[v] = tuple(result)
        else:
            for group, sides in edge_strips(selected):
                candidates = []
                for side in sides:
                    values = {v: candidate(v, side[v]) for v in group}
                    projected = [screen.dot(direction) for _, screen in values.values()]
                    avg = sum(projected)/len(projected)
                    if abs(avg) > 1e-4:
                        candidates.append((avg, values))
                positive = max((x for x in candidates if x[0]>0), key=lambda x:x[0], default=None)
                negative = min((x for x in candidates if x[0]<0), key=lambda x:x[0], default=None)
                if positive is None and negative is None:
                    raise UnsupportedSlide('Edge strip is perpendicular to the drag direction')
                # Coherent side selection for an entire connected path, not
                # independently for each vertex (which can twist an edge loop).
                for v in group:
                    out[v] = (tuple(positive[1][v][0]) if positive else zero,
                              tuple(negative[1][v][0]) if negative else zero)
                for i, choice in enumerate((positive, negative)):
                    if choice:
                        lengths[i].append(abs(choice[0]))
        rails[ob.data.as_pointer()] = out
    # Move every selected vertex coherently in each available direction.
    # Reject a partial slide instead of silently leaving part of a path behind.
    available = [all(any(abs(x)>1e-12 for x in pair[i])
                     for obj in rails.values() for pair in obj.values())
                 for i in range(2)]
    if not any(available):
        raise UnsupportedSlide('Selected elements have no common slide direction')
    # No operation is allowed to jump or divide by an almost end-on projection.
    return rails, tuple(max(8., median(x)) if x and available[i] else None
                        for i,x in enumerate(lengths))


def unsupported_reason(context, selected):
    ts = context.scene.tool_settings
    if getattr(ts, 'use_mesh_automerge', False):
        return 'Auto Merge is enabled'
    if context.scene.normal_align_slide_native_uv or getattr(ts, 'use_transform_correct_face_attributes', False):
        return 'Native UV / face attribute correction requested'
    if sum(len(vs) for _, _, vs in selected) > 50000:
        return 'More than 50,000 selected vertices'
    for ob, bm, vs in selected:
        if ob.data.shape_keys:
            return 'Shape keys'
        if any(getattr(ob.data, 'use_mirror_'+a, False) for a in 'xyz') or getattr(ob.data, 'use_mirror_topology', False):
            return 'Edit mesh symmetry'
        if any(m.show_viewport and m.show_in_editmode and m.show_on_cage for m in ob.modifiers):
            return 'Deformed edit cage'
        if abs(ob.matrix_world.to_3x3().determinant()) < 1e-12:
            return 'Zero object scale'
    return None


class MESH_OT_normal_align_slide_mode(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_slide_mode'
    bl_label = 'Toggle Topology Slide Mode'
    bl_description = 'Click to enable a slide mode; click again to restore normal Move'
    mode: EnumProperty(items=MODES, default='VERTEX', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def execute(self, context):
        scene = context.scene
        scene.normal_align_slide_mode = 'OFF' if scene.normal_align_slide_mode == self.mode else self.mode
        return {'FINISHED'}


class MESH_OT_normal_align_slide(bpy.types.Operator):
    bl_idname = 'mesh.normal_align_slide'
    bl_label = 'Gizmo Topology Slide'
    bl_description = 'Drag along existing topology, with deferred preview when Fast Transform is on'
    # Native edit-mode undo is retained. No REGISTER: a new slide needs a new
    # topology snapshot; never keep live BMesh pointers in redo properties.
    bl_options = {'UNDO', 'BLOCKING'}
    axis: EnumProperty(items=AXES, default='FREE', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return (context.mode == 'EDIT_MESH' and context.area is not None and
                context.area.type == 'VIEW_3D' and context.region is not None and
                context.region.type == 'WINDOW' and context.region_data is not None and
                context.scene.normal_align_slide_mode != 'OFF')

    def native(self, context, reason=None):
        if reason:
            self.report({'INFO'}, 'Native slide: '+reason)
        op = bpy.ops.transform.vert_slide if self.mode == 'VERTEX' else bpy.ops.transform.edge_slide
        if op.poll():
            op('INVOKE_DEFAULT', release_confirm=True)
        else:
            self.report({'WARNING'}, 'Select eligible vertices or edges before sliding')
        return {'CANCELLED'}

    def invoke(self, context, event):
        self.mode = context.scene.normal_align_slide_mode
        self.preview = None
        self.snapshots = []
        self.key = component.key(context)
        self.area, self.region, self.rv = context.area, context.region, context.region_data
        if self.key in component._active:
            return {'CANCELLED'}
        started = perf_counter()
        selected = component.selection(context, {})
        if not selected:
            return {'CANCELLED'}
        from . import _repeat_snap
        _repeat_snap.clear('topology slide started')
        if not context.scene.normal_align_component_mode or not context.scene.normal_align_edit_fast_preview:
            return self.native(context)
        reason = unsupported_reason(context, selected)
        if reason:
            return self.native(context, reason)
        try:
            for ob, bm, vs in selected:
                mat = ob.matrix_world.copy()
                self.snapshots.append((ob, bm, mat, mat.inverted(), [(v,v.co.copy()) for v in vs]))
            self.start = self.mouse(event)
            self.direction = None
            self.factor = 0.
            self.previous_pixels = 0.
            self.pixels = 0.
            self.rails = None
            self.lengths = (None, None)
            self.step = context.scene.normal_align_component_step
            if self.axis in {'X','Y','Z'}:
                center = component.pivot(context, selected)
                basis = component.orientation(context, {})
                screen = self.project(center)
                if screen is not None:
                    unit = (vu.region_2d_to_location_3d(self.region,self.rv,screen+Vector((64,0)),center)-center).length
                    tip = self.project(center+basis.col['XYZ'.index(self.axis)]*unit)
                    if tip is not None and (tip-screen).length > 2.:
                        self.direction = (tip-screen).normalized()
            if self.direction is not None:
                self.prepare(context)
            from . import drag_timing
            drag_timing('slide startup',started)
            self.area.header_text_set(('Vertex Slide' if self.mode=='VERTEX' else 'Edge Slide')+' | Drag to slide | Shift precision | Ctrl step | Esc cancel')
            component._active[self.key] = self
            context.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except UnsupportedSlide as exc:
            self.cleanup()
            return self.native(context, str(exc))
        except Exception as exc:
            self.cleanup()
            self.report({'WARNING'}, 'Slide preview unavailable: '+str(exc))
            return self.native(context)

    def mouse(self, event):
        return Vector((event.mouse_x-self.region.x,event.mouse_y-self.region.y))

    def project(self, world):
        return vu.location_3d_to_region_2d(self.region,self.rv,world)

    def prepare(self, context):
        started = perf_counter()
        self.rails, self.lengths = build_rails(self.snapshots,self.mode,self.project,self.direction)
        shaded = component.preview_shaded(context)
        try:
            self.preview = component.PatchPreview(context,self.snapshots,shaded_override=shaded,slide_rails=self.rails)
        except Exception:
            if not shaded:
                raise
            self.preview = component.PatchPreview(context,self.snapshots,shaded_override=False,slide_rails=self.rails)
        self.preview._first_draw_started = started
        self.preview._ready_draw_started = perf_counter()
        component._active[self.key] = self
        from . import drag_timing
        drag_timing('slide rails + GPU preview',started)

    def draw_radius(self, context):
        pass

    def update(self, context, event):
        movement = self.mouse(event)-self.start
        if self.direction is None:
            if movement.length < 3.:
                return
            self.direction = movement.normalized()
            self.prepare(context)
        raw = movement.dot(self.direction)
        self.pixels += (raw-self.previous_pixels)*(.1 if event.shift else 1.)
        self.previous_pixels = raw
        length = self.lengths[0 if self.pixels>=0 else 1]
        factor = max(-1.,min(1., self.pixels/length)) if length else 0.
        if bool(event.ctrl) != bool(self.step):
            step = .01 if event.shift else .1
            factor = component.quantize(factor,step)
        self.factor = max(-1.,min(1.,factor))
        self.preview.rotation_data = (0.,0.,0.,self.factor,0.,0.,1.,0.)
        self.area.header_text_set(('Vertex Slide' if self.mode=='VERTEX' else 'Edge Slide')+' | %.3f | Fast GPU | Shift precision | Ctrl step | Esc cancel'%self.factor)
        self.area.tag_redraw()

    def cleanup(self, update=True):
        preview = self.preview
        self.preview = None
        try:
            if preview is not None:
                preview.restore(update)
        finally:
            if component._active.get(self.key) is self:
                component._active.pop(self.key,None)
            try:
                self.area.header_text_set(None)
                self.area.tag_redraw()
            except (ReferenceError,RuntimeError):
                pass

    def cancel(self, context):
        self.cleanup()
        self.snapshots = []
        self.rails = None

    def commit(self, context):
        from . import refresh_affected_normals, drag_timing, mark_post_commit
        started = perf_counter()
        regions = self.preview.regions
        self.cleanup(update=False)
        try:
            if not all(bm.is_valid and all(v.is_valid for v,_ in items) for _,bm,_,_,items in self.snapshots):
                raise RuntimeError('Edit mesh changed during slide')
            for ob,bm,mat,inv,items in self.snapshots:
                rails = self.rails[ob.data.as_pointer()]
                linear = inv.to_3x3()
                for v,co in items:
                    displacement = rails[v][0 if self.factor>=0 else 1]
                    v.co = co + (linear @ Vector(displacement))*abs(self.factor)
                region = regions[ob.as_pointer()]
                refresh_affected_normals(bm,items,region)
                bmesh.update_edit_mesh(ob.data,loop_triangles=any(len(f.verts)>3 for f in region[0]),destructive=False)
        except Exception:
            for ob,bm,mat,inv,items in self.snapshots:
                if bm.is_valid:
                    for v,co in items:
                        if v.is_valid:
                            v.co = co
                    bm.normal_update()
                    bmesh.update_edit_mesh(ob.data,loop_triangles=True,destructive=False)
            raise
        finally:
            self.snapshots = []
            self.rails = None
        drag_timing('slide restore + commit',started)
        mark_post_commit(context)
        return {'FINISHED'}

    def modal(self, context, event):
        try:
            if (context.mode!='EDIT_MESH' or context.area!=self.area or event.type=='WINDOW_DEACTIVATE' or
                    (event.type in {'ESC','RIGHTMOUSE'} and event.value=='PRESS') or
                    (self.preview is not None and self.preview.failed)):
                self.cancel(context)
                return {'CANCELLED'}
            if event.type in {'MOUSEMOVE','INBETWEEN_MOUSEMOVE','LEFT_SHIFT','RIGHT_SHIFT','LEFT_CTRL','RIGHT_CTRL'}:
                self.update(context,event)
            elif (event.type=='LEFTMOUSE' and event.value=='RELEASE') or (event.type in {'RET','NUMPAD_ENTER'} and event.value=='PRESS'):
                self.update(context,event)
                if self.preview is None or abs(self.factor)<1e-9:
                    self.cancel(context)
                    return {'CANCELLED'}
                return self.commit(context)
            return {'RUNNING_MODAL'}
        except UnsupportedSlide as exc:
            # A free-handle direction is only known on the first mouse move.
            # If it has no coherent rails, restore everything before handing
            # the drag to the native operator.
            self.cancel(context)
            if event.type in {'MOUSEMOVE','INBETWEEN_MOUSEMOVE'}:
                return self.native(context,str(exc))
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        except Exception as exc:
            self.cancel(context)
            self.report({'WARNING'}, 'Slide: '+str(exc))
            return {'CANCELLED'}
