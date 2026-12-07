# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
import math
import gpu
from gpu_extras.batch import batch_for_shader
from pathlib import Path
from mathutils import Vector, Quaternion, Matrix
from bpy_extras import view3d_utils
from bpy.props import EnumProperty, FloatProperty, BoolProperty, FloatVectorProperty, StringProperty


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


UP_AXIS_ITEMS = [(sign + axis, sign + axis, 'Existing signed local axis pointing away from the target surface') for axis in 'XYZ' for sign in ('+', '-')]
WORLD_AXIS_ITEMS = [(sign + axis, sign + axis, 'Preferred signed world axis projected onto the target surface') for axis in 'XYZ' for sign in ('+', '-')]

GRAB_ITEMS = [('SURFACE', 'Surface Point', 'Grab the exact clicked point using the selected normal mode'), ('VERTEX', 'Vertex', 'Grab the nearest vertex of the clicked face and use its averaged normal'), ('ORIGIN', 'Object Origin', 'Use the existing object origin as the contact point without changing it')]

AXIS_ITEMS = [('AUTO', 'Auto (Exact Picked Normal)', 'Align the exact picked normal and face heading; no axis approximation')] + [(sign + axis, sign + axis, 'Align this signed original local axis') for axis in 'XYZ' for sign in ('+', '-')]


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
    mesh = ev.to_mesh()
    try:
        basis = mat.to_quaternion().to_matrix()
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
        ev.to_mesh_clear()


def pick(context, event, mode, exclude=None, source=None, region=None, rv=None):
    region = region or context.region
    rv = rv or context.region_data
    xy = (event.mouse_x-region.x,event.mouse_y-region.y)
    origin = view3d_utils.region_2d_to_origin_3d(region,rv,xy)
    direction = view3d_utils.region_2d_to_vector_3d(region,rv,xy)
    deps = context.evaluated_depsgraph_get()
    hit, p, normal, index, obj, mat = context.scene.ray_cast(deps,origin,direction)
    if exclude is not None or source is not None:
        # Cast against other evaluated meshes directly, so the moving source
        # cannot occlude the target during the drag.
        nearest = float('inf')
        hit = False
        for candidate in ([source] if source is not None else context.visible_objects):
            if candidate == exclude or candidate.type != 'MESH': continue
            ev = candidate.evaluated_get(deps)
            cm = ev.matrix_world.copy()
            inv = cm.inverted_safe()
            ok, lp, ln, idx = ev.ray_cast(inv @ origin, (inv.to_3x3() @ direction).normalized(), )
            if not ok: continue
            wp = cm @ lp
            dist = (wp-origin).dot(direction)
            if 0 <= dist < nearest:
                nearest = dist
                hit, p, normal, index, obj, mat = True, wp, (inv.to_3x3().transposed() @ ln).normalized(), idx, candidate, cm
    if not hit or obj.type != 'MESH': return None
    if mode != 'FACE':
        evaluated = obj.evaluated_get(deps)
        mesh = evaluated.to_mesh()
        try:
            if 0 <= index < len(mesh.polygons):
                poly = mesh.polygons[index]
                local = mat.inverted_safe() @ p
                if mode == 'VERTEX':
                    def screen_distance(v):
                        projected = view3d_utils.location_3d_to_region_2d(region, rv, mat @ v.co)
                        return (projected - Vector(xy)).length_squared if projected is not None else float('inf')
                    v = min((mesh.vertices[i] for i in poly.vertices), key=screen_distance)
                    p = mat @ v.co
                    n = v.normal.copy()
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
        finally: evaluated.to_mesh_clear()
    normal = normal.normalized()
    return obj, p.copy(), normal, face_heading(obj, deps, mat, index, normal)


_active_drags = {}
_tool_overlay = None


def draw_tool_gizmo():
    # Draw only in the viewport where Normal Align is the selected tool.
    # During keyboard-invoked drags, use the same overlay even if another tool is active.
    context = bpy.context
    if context.area is None or context.region is None or context.mode != 'OBJECT':
        return
    tool = context.workspace.tools.from_space_view3d_mode('OBJECT', create=False) if context.workspace else None
    if tool is not None and tool.idname == 'normal_align.drag_tool':
        return
    key = (context.area.as_pointer(), context.region.as_pointer())
    operator = _active_drags.get(key)
    if operator is not None:
        obj = bpy.data.objects.get(operator.object_name)
    else:
        if context.workspace is None:
            return
        tool = context.workspace.tools.from_space_view3d_mode('OBJECT', create=False)
        if tool is None or tool.idname != 'normal_align.drag_tool':
            return
        obj = context.active_object
        if obj is None or not obj.select_get():
            return
    if obj is None or obj.type != 'MESH':
        return
    region, rv = context.region, context.region_data
    if rv is None:
        return
    center = obj.matrix_world.translation.copy()
    screen = view3d_utils.location_3d_to_region_2d(region, rv, center)
    if screen is None:
        return
    # Convert a fixed screen length to world units at the actual pivot depth.
    unit = (view3d_utils.region_2d_to_location_3d(region, rv, screen + Vector((64, 0)), center) - center).length
    if unit < 1e-12:
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    def draw(kind, vertices, color):
        shader.bind()
        shader.uniform_float('color', color)
        batch_for_shader(shader, kind, {'pos': vertices}).draw(shader)
    def line(a, b, width, color):
        d = b - a
        if d.length < 1e-5:
            return
        side = Vector((-d.y, d.x)).normalized() * (width * .5)
        draw('TRIS', [a-side, a+side, b+side, a-side, b+side, b-side], color)
    basis = obj.matrix_world.to_quaternion().normalized().to_matrix()
    colors = ((.95,.16,.17,1), (.35,.85,.12,1), (.16,.48,1,1))
    for i, color in enumerate(colors):
        tip = view3d_utils.location_3d_to_region_2d(region, rv, center + basis.col[i] * unit)
        if tip is None:
            continue
        delta = tip - screen
        if delta.length < 7:
            continue
        d = delta.normalized()
        side = Vector((-d.y, d.x))
        head = tip - d * min(13, delta.length * .4)
        line(screen, head, 5, (.08,.08,.08,1))
        line(screen, head, 3, color)
        draw('TRIS', [tip, head+side*6, head-side*6], color)
    # White pivot ring, with a dark outline for contrast on light meshes.
    ring = [screen + Vector((math.cos(i*math.tau/32), math.sin(i*math.tau/32))) * 9 for i in range(33)]
    for a,b in zip(ring, ring[1:]):
        line(a,b,4,(.08,.08,.08,1))
        line(a,b,2,(1,1,1,1))


class OBJECT_OT_normal_align(bpy.types.Operator):
    bl_idname='object.normal_align_pick'
    bl_label='Normal Align'
    bl_description='Click and drag from the active mesh to another surface'
    bl_options={'REGISTER','UNDO','BLOCKING'}
    pivot_drag: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})
    mode: EnumProperty(name='Normal Mode',items=[('FACE','Face','Geometric face normal'),('SMOOTH','Smooth','Interpolated corner normal'),('VERTEX','Vertex','Nearest vertex on clicked face')],default='FACE')
    grab: EnumProperty(name='Source Grab', items=GRAB_ITEMS, default='ORIGIN')
    flip: BoolProperty(name='Oppose Normals',default=True,description='Face the source surface toward the target surface')
    pitch: FloatProperty(name='Up / Down', subtype='ANGLE', default=0)
    yaw: FloatProperty(name='Left / Right', subtype='ANGLE', default=0)
    axis_flip: BoolProperty(name='Flip Axis 180°', default=False)
    alignment: EnumProperty(name='Alignment', items=[('PIVOT','Pivot + Grabbed Face','Snap the existing origin and align the grabbed face outward to the target normal'),('SURFACE','Surface + Face Edges','Align picked normals and actual face edges without editing pivots'),('AXIS','Local Axis to Surface','Align an original local axis to the surface normal and use target axes for heading'),('UPRIGHT','Local Up to Surface','Rotate the original local up axis outward along the target normal, independent of the grabbed face'),('WORLD','World Axis to Surface','Align a chosen local axis to the surface normal and use projected world axes for heading'),('LOCAL','Match Target XYZ','Rotate whole object to match target local axes; picked normals may not match') ], default='PIVOT')
    normal_axis: EnumProperty(name='Source Normal Axis', items=AXIS_ITEMS, default='AUTO')
    up_axis: EnumProperty(name='Up Axis', items=UP_AXIS_ITEMS, default='+Z')
    world_axis: EnumProperty(name='World Heading Axis', items=WORLD_AXIS_ITEMS, default='+X')
    target_rotation: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    target_frame: FloatVectorProperty(size=9, options={'HIDDEN','SKIP_SAVE'})
    target_tangent: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    align_heading: BoolProperty(name='Align Surface Heading', default=True, description='Match source and target tangent axes as well as normals')
    twist: FloatProperty(name='Twist',subtype='ANGLE',default=0)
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
    @classmethod
    def poll(cls,c): return c.mode=='OBJECT' and c.active_object is not None and c.active_object.type=='MESH' and c.area is not None and c.area.type=='VIEW_3D'
    def invoke(self,c,e):
        if c.region.type!='WINDOW':
            self.report({'INFO'},'Move mouse into the viewport and press Alt+N, or use F3 > Normal Align')
            return {'CANCELLED'}
        self.flip=c.scene.normal_align_v178_flip
        self.pitch=c.scene.normal_align_v178_pitch
        self.yaw=c.scene.normal_align_v178_yaw
        self.axis_flip=c.scene.normal_align_v178_axis_flip
        self.twist=c.scene.normal_align_v178_twist
        self.offset=c.scene.normal_align_v178_offset
        self.object_name=c.active_object.name
        self.original=[v for row in c.active_object.matrix_world for v in row]
        self.mode=c.scene.normal_align_v178_mode
        self.grab=c.scene.normal_align_v178_grab
        self.alignment=c.scene.normal_align_v112_alignment
        self.normal_axis=c.scene.normal_align_v178_axis
        self.up_axis=c.scene.normal_align_v180_up_axis
        self.world_axis=c.scene.normal_align_v181_world_axis
        self.align_heading=c.scene.normal_align_v178_heading
        if self.alignment == 'PIVOT':
            self.grab = 'ORIGIN'
        self._region=c.region
        self._area_pointer=c.area.as_pointer()
        self._region_pointer=c.region.as_pointer()
        self._rv=c.region_data
        self._source=False
        self._valid=False
        self.snapped=False
        c.area.header_text_set('Normal Align: hold LMB on source, drag to target, release | Esc: cancel')
        # Toolbar invocation starts with the actual mouse press, not a second click.
        if self.pivot_drag:
            # The gizmo can be in empty space: never ray-pick source geometry.
            m = c.active_object.matrix_world.copy()
            self.grab = 'ORIGIN'
            self.source_point = m.translation
            axis = {'+X': (1,0,0), '-X': (-1,0,0), '+Y': (0,1,0), '-Y': (0,-1,0), '+Z': (0,0,1), '-Z': (0,0,-1)}.get(self.up_axis, (0,0,1))
            self.source_normal = m.to_quaternion().normalized() @ Vector(axis)
            self.source_tangent = m.to_quaternion().normalized() @ Vector(axis).orthogonal().normalized()
            self._source = True
            self._drag_depth = m.translation.copy()
            self._drag_bias = Vector((0,0,0))
            self.free_point = m.translation
            c.area.header_text_set('Pivot drag: move onto surface to align | Release: confirm | Esc: cancel')
        elif e.type == 'LEFTMOUSE' and e.value == 'PRESS':
            if pick(c,e,'VERTEX' if self.grab == 'VERTEX' else 'FACE',source=c.active_object,region=self._region,rv=self._rv) is None:
                c.area.header_text_set(None)
                return {'PASS_THROUGH'}
            self.modal(c,e)
        _active_drags[(self._area_pointer, self._region_pointer)] = self
        c.area.tag_redraw()
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}
    def finish_overlay(self,c):
        key = (self._area_pointer, self._region_pointer)
        if _active_drags.get(key) is self:
            _active_drags.pop(key, None)
        if c.area:
            c.area.header_text_set(None)
            c.area.tag_redraw()
    def cancel(self,c):
        obj=bpy.data.objects.get(self.object_name)
        try:
            if obj is not None: self.restore(c,obj)
        finally:
            self.finish_overlay(c)
    def modal(self,c,e):
        try:
            result=self.modal_step(c,e)
        except Exception:
            self.cancel(c)
            raise
        if 'FINISHED' in result or 'CANCELLED' in result:
            self.finish_overlay(c)
        elif c.area:
            c.area.tag_redraw()
        return result
    def modal_step(self,c,e):
        obj=bpy.data.objects.get(self.object_name)
        if obj is None:
            c.area.header_text_set(None)
            return {'CANCELLED'}
        if e.type in {'ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'}:
            self.restore(c,obj)
            c.area.header_text_set(None)
            return {'CANCELLED'}
        if not self._source:
            if e.type in {'MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE','TRACKPADPAN','TRACKPADZOOM','NDOF_MOTION'}: return {'PASS_THROUGH'}
            if e.type=='LEFTMOUSE' and e.value=='PRESS':
                result=pick(c,e,'VERTEX' if self.grab == 'VERTEX' else 'FACE',source=obj,region=self._region,rv=self._rv)
                if result is None:
                    self.report({'WARNING'},'Click directly on the selected source mesh')
                if result is not None:
                    self.source_point=obj.matrix_world.translation.copy() if self.grab == 'ORIGIN' else result[1]
                    self.source_normal=result[2]; self.source_tangent=result[3]
                    self._source=True
                    self._drag_depth=Vector(self.source_point)
                    self._drag_bias=self._drag_depth-view3d_utils.region_2d_to_location_3d(self._region,self._rv,(e.mouse_x-self._region.x,e.mouse_y-self._region.y),self._drag_depth)
                    self.free_point=self.source_point
                    c.area.header_text_set('Free drag or snap onto target | Release: confirm | Arrows: 90° | X: 180° | F: normals | Wheel: twist | Shift+Wheel: offset | Esc: cancel')
            return {'RUNNING_MODAL'}
        if e.type == 'LEFTMOUSE' and e.value == 'RELEASE' and not self._valid:
            c.area.header_text_set(None)
            self.restore(c,obj)
            return {'CANCELLED'}
        if e.value=='PRESS':
            if e.type=='LEFT_ARROW': self.yaw -= math.pi/2
            if e.type=='RIGHT_ARROW': self.yaw += math.pi/2
            if e.type=='UP_ARROW': self.pitch += math.pi/2
            if e.type=='DOWN_ARROW': self.pitch -= math.pi/2
            if e.type=='X': self.axis_flip=not self.axis_flip
            if e.type=='R':
                self.pitch=0; self.yaw=0; self.axis_flip=False; self.twist=0
        if e.type=='F' and e.value=='PRESS': self.flip=not self.flip
        if e.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:
            sign=1 if e.type=='WHEELUPMOUSE' else -1
            if e.shift: self.offset += sign*0.001
            else: self.twist += sign*math.radians(5)
        if e.type in {'MOUSEMOVE','INBETWEEN_MOUSEMOVE','F','X','R','LEFT_ARROW','RIGHT_ARROW','UP_ARROW','DOWN_ARROW','WHEELUPMOUSE','WHEELDOWNMOUSE','LEFTMOUSE'}:
            result=pick(c,e,self.mode,exclude=obj,region=self._region,rv=self._rv)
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
        c.view_layer.update()
    def apply_free(self,c,obj):
        m=Matrix([self.original[i:i+4] for i in range(0,16,4)])
        obj.matrix_world=Matrix.Translation(Vector(self.free_point)-(m.translation if self.grab == 'ORIGIN' else Vector(self.source_point))) @ m
        c.view_layer.update()
    def quarter_rotation(self):
        n=Vector(self.target_normal).normalized()
        x=Vector(self.target_tangent)
        x=x-n*x.dot(n)
        if x.length<1e-6: x=n.orthogonal()
        x.normalize()
        y=n.cross(x).normalized()
        return Quaternion(y,self.yaw) @ Quaternion(x,self.pitch + (math.pi if self.axis_flip else 0))
    def apply_alignment(self,c,obj):
        m=Matrix([self.original[i:i+4] for i in range(0,16,4)])
        sn=Vector(self.source_normal).normalized(); tn=Vector(self.target_normal).normalized()
        if self.alignment == 'PIVOT':
            # Exact picked world-space face normal, not an assumed local Z axis.
            # Preserve heading by the shortest rotation; twist remains adjustable.
            q = sn.rotation_difference(-tn if self.flip else tn)
        elif self.alignment == 'LOCAL':
            q = Quaternion(self.target_rotation).normalized() @ m.to_quaternion().normalized().inverted()
        elif self.alignment == 'UPRIGHT':
            # Keep the original local axes and origin; rotate the whole object.
            q = axis_surface_rotation(m, self.target_rotation, tn, self.up_axis, sn, False)
        elif self.alignment == 'WORLD':
            q = world_surface_rotation(m, tn, self.up_axis, self.world_axis)
        elif self.alignment == 'AXIS' and self.normal_axis != 'AUTO':
            q = axis_surface_rotation(m, self.target_rotation, tn, self.normal_axis, sn, self.flip)
        elif self.align_heading or self.alignment == 'AXIS':
            source_frame = edge_frame(sn, self.source_tangent)
            target_frame = edge_frame(-tn if self.flip else tn, self.target_tangent)
            q = (target_frame @ source_frame.transposed()).to_quaternion()
        else:
            q=sn.rotation_difference(-tn if self.flip else tn)
        q=Quaternion(tn,self.twist) @ q
        q=self.quarter_rotation() @ q
        p=m.translation.copy() if self.grab == 'ORIGIN' or self.alignment == 'PIVOT' else Vector(self.source_point); target=Vector(self.target_point)+tn*self.offset
        obj.matrix_world=Matrix.Translation(target) @ q.to_matrix().to_4x4() @ Matrix.Translation(-p) @ m
        c.view_layer.update()
    def remember_settings(self,c):
        # Save only user-facing settings, never picked geometry or transforms.
        c.scene.normal_align_v178_mode=self.mode
        # Origin is a per-drag override, not a change to the saved mesh grab mode.
        if not self.pivot_drag and self.alignment != 'PIVOT':
            c.scene.normal_align_v178_grab=self.grab
        c.scene.normal_align_v112_alignment=self.alignment
        c.scene.normal_align_v178_axis=self.normal_axis
        c.scene.normal_align_v180_up_axis=self.up_axis
        c.scene.normal_align_v181_world_axis=self.world_axis
        c.scene.normal_align_v178_heading=self.align_heading
        c.scene.normal_align_v178_flip=self.flip
        c.scene.normal_align_v178_pitch=self.pitch
        c.scene.normal_align_v178_yaw=self.yaw
        c.scene.normal_align_v178_axis_flip=self.axis_flip
        c.scene.normal_align_v178_twist=self.twist
        c.scene.normal_align_v178_offset=self.offset
    def execute(self,c):
        obj=bpy.data.objects.get(self.object_name)
        if obj is None or Vector(self.source_normal).length<1e-8 or (self.snapped and Vector(self.target_normal).length<1e-8):
            self.report({'WARNING'},'Use the interactive picker first')
            return {'CANCELLED'}
        if self.snapped: self.apply_alignment(c,obj)
        else: self.apply_free(c,obj)
        self.remember_settings(c)
        return {'FINISHED'}
    def draw(self,c):
        layout=self.layout
        layout.label(text='Source grab: ' + dict((a,b) for a,b,_ in GRAB_ITEMS)[self.grab])
        layout.prop(self,'alignment');
        if self.alignment == 'AXIS': layout.prop(self,'normal_axis')
        if self.alignment in {'UPRIGHT', 'WORLD'}: layout.prop(self,'up_axis')
        if self.alignment == 'WORLD': layout.prop(self,'world_axis')
        if self.alignment == 'SURFACE': layout.prop(self,'align_heading')
        if self.alignment not in {'UPRIGHT', 'WORLD'}: layout.prop(self,'flip')
        layout.prop(self,'twist'); layout.prop(self,'offset')
        layout.prop(self,'pitch'); layout.prop(self,'yaw'); layout.prop(self,'axis_flip')

def configure_native_snap(context):
    ts = context.scene.tool_settings
    ts.use_snap = True
    ts.snap_target = 'CENTER'
    ts.snap_elements = {'FACE_PROJECT'}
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
    bl_description = 'Activate the native Move gizmo at the active object origin with Face Project snapping and rotation alignment'

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D' and context.mode == 'OBJECT'

    def execute(self, context):
        configure_native_snap(context)
        result = bpy.ops.wm.tool_set_by_id(name='builtin.move')
        context.area.tag_redraw()
        return result


class VIEW3D_GGT_normal_align_move(bpy.types.GizmoGroup):
    bl_idname = 'VIEW3D_GGT_normal_align_move'
    bl_label = 'Normal Align Interactive Move Handles'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    # Use Blender's zoom-independent screen-space gizmo sizing.
    bl_options = {'3D', 'SELECT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        return (context.mode == 'OBJECT' and context.active_object is not None
                and context.active_object.select_get())

    def setup(self, context):
        self.axes = []
        for i, color in enumerate(((0.9, 0.12, 0.15), (0.35, 0.8, 0.15), (0.15, 0.45, 1.0))):
            g = self.gizmos.new('GIZMO_GT_arrow_3d')
            g.color = color
            g.color_highlight = tuple(min(1.0, c + 0.25) for c in color)
            g.alpha = 0.85
            g.alpha_highlight = 1.0
            g.scale_basis = 1.0
            g.line_width = 2.0
            g.use_draw_modal = True
            op = g.target_set_operator('transform.translate')
            op.orient_type = 'LOCAL'
            op.constraint_axis = tuple(j == i for j in range(3))
            op.release_confirm = True
            self.axes.append(g)
        g = self.gizmos.new('GIZMO_GT_move_3d')
        g.draw_style = 'RING_2D'
        g.draw_options = {'ALIGN_VIEW', 'FILL_SELECT'}
        g.color = (0.95, 0.95, 0.95)
        g.color_highlight = (1.0, 1.0, 1.0)
        g.alpha = 0.9
        g.alpha_highlight = 1.0
        g.scale_basis = 0.22
        g.line_width = 2.0
        g.use_draw_modal = True
        op = g.target_set_operator('object.normal_align_pick')
        op.pivot_drag = True
        self.center = g
        self.refresh(context)

    def refresh(self, context):
        self.draw_prepare(context)

    def draw_prepare(self, context):
        obj = context.active_object
        if obj is None:
            return
        mat = obj.matrix_world
        origin = mat.translation
        rotation = mat.to_quaternion().normalized().to_matrix()
        self.center.matrix_basis = Matrix.Translation(origin)
        for i, g in enumerate(self.axes):
            basis = rotation.col[i].to_track_quat('Z', 'Y').to_matrix().to_4x4()
            basis.translation = origin
            g.matrix_basis = basis


class VIEW3D_PT_normal_align(bpy.types.Panel):
    bl_label='Normal Align'; bl_idname='VIEW3D_PT_normal_align'; bl_space_type='VIEW_3D'; bl_region_type='UI'; bl_category='Normal Align'
    def draw(self,c):
        l=self.layout
        l.operator('object.normal_align_native', text='Normal Align - Native Move', icon='ORIENTATION_LOCAL')
        l.label(text='Alt+N: native Move preset')
        l.separator()
        l.label(text='Advanced custom alignment')
        l.prop(c.scene,'normal_align_v178_grab'); l.prop(c.scene,'normal_align_v178_mode',text='Target Normal')
        l.prop(c.scene,'normal_align_v112_alignment')
        if c.scene.normal_align_v112_alignment in {'UPRIGHT', 'WORLD'}: l.prop(c.scene,'normal_align_v180_up_axis')
        if c.scene.normal_align_v112_alignment == 'WORLD': l.prop(c.scene,'normal_align_v181_world_axis')
        if c.scene.normal_align_v112_alignment == 'AXIS': l.prop(c.scene,'normal_align_v178_axis')
        if c.scene.normal_align_v112_alignment == 'SURFACE': l.prop(c.scene,'normal_align_v178_heading')
        if c.scene.normal_align_v112_alignment not in {'UPRIGHT', 'WORLD'}: l.prop(c.scene,'normal_align_v178_flip')
        l.prop(c.scene,'normal_align_v178_twist')
        l.prop(c.scene,'normal_align_v178_offset')
        l.prop(c.scene,'normal_align_v178_pitch')
        l.prop(c.scene,'normal_align_v178_yaw')
        l.prop(c.scene,'normal_align_v178_axis_flip')
        if c.scene.normal_align_v112_alignment == 'PIVOT':
            l.label(text='Grab the outward-facing mounting face.')
            l.label(text='Origin snaps; saved rotation offsets are retained.')
        l.label(text='Settings remembered in this scene.')
        l.label(text='R: reset rotations.')
        l.label(text='Arrows: rotate 90 degrees; X: flip 180.')
        l.label(text='Select a source mesh in Object Mode.')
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


def update_sidebar_visibility(self, context):
    set_sidebar_visible(self.show_sidebar_panel)
    wm = context.window_manager
    if wm:
        for window in wm.windows:
            if window.screen:
                for area in window.screen.areas:
                    if area.type == 'VIEW_3D':
                        area.tag_redraw()


class NORMALALIGN_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__ or __name__

    show_sidebar_panel: BoolProperty(
        name='Show Sidebar Panel',
        description='Show the Normal Align tab in the 3D View sidebar',
        default=False,
        update=update_sidebar_visibility,
    )

    def draw(self, context):
        self.layout.prop(self, 'show_sidebar_panel')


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
        ('object.normal_align_pick', {'type': 'LEFTMOUSE', 'value': 'PRESS'}, None),
        ('view3d.select', {'type': 'LEFTMOUSE', 'value': 'PRESS'}, None),
    )

    @staticmethod
    def draw_settings(context, layout, tool):
        scene = context.scene
        layout.operator('object.normal_align_native', text='Native Move', icon='ORIENTATION_LOCAL')
        layout.prop(scene, 'normal_align_v180_up_axis', text='Pivot Up')
        layout.prop(scene, 'normal_align_v178_grab', text='Grab')
        layout.prop(scene, 'normal_align_v178_mode', text='Target Normal')
        layout.prop(scene, 'normal_align_v112_alignment', text='Alignment')
        if scene.normal_align_v112_alignment in {'UPRIGHT', 'WORLD'}: layout.prop(scene,'normal_align_v180_up_axis')
        if scene.normal_align_v112_alignment == 'WORLD': layout.prop(scene,'normal_align_v181_world_axis', text='World')
        if scene.normal_align_v112_alignment == 'AXIS': layout.prop(scene, 'normal_align_v178_axis', text='Axis')
        if scene.normal_align_v112_alignment == 'SURFACE': layout.prop(scene, 'normal_align_v178_heading', text='Heading')

classes=(OBJECT_OT_normal_align,OBJECT_OT_normal_align_native,VIEW3D_GGT_normal_align_move,NORMALALIGN_Preferences)
keys=[]
def register():
    global _tool_overlay
    for cls in classes: bpy.utils.register_class(cls)
    bpy.types.Scene.normal_align_v178_grab=EnumProperty(name='Source Grab',items=GRAB_ITEMS,default='ORIGIN')
    bpy.types.Scene.normal_align_v178_mode=EnumProperty(name='Normal Mode',items=[('FACE','Face','Face normal'),('SMOOTH','Smooth','Interpolated surface normal'),('VERTEX','Vertex','Nearest vertex normal')],default='FACE')
    bpy.types.Scene.normal_align_v112_alignment=EnumProperty(name='Alignment',items=[('PIVOT','Pivot + Grabbed Face','Snap the existing origin and align the grabbed face outward to the target normal'),('SURFACE','Surface + Face Edges','Align normals and actual face edges'),('AXIS','Local Axis to Surface','Align an original local axis to the surface normal and use target axes for heading'),('UPRIGHT','Local Up to Surface','Rotate the original local up axis outward along the target normal, independent of the grabbed face'),('WORLD','World Axis to Surface','Align a chosen local axis to the surface normal and use projected world axes for heading'),('LOCAL','Match Target XYZ','Match existing target axes by rotating the whole object') ],default='PIVOT')
    bpy.types.Scene.normal_align_v180_up_axis=EnumProperty(name='Up Axis',items=UP_AXIS_ITEMS,default='+Z')
    bpy.types.Scene.normal_align_v181_world_axis=EnumProperty(name='World Heading Axis',items=WORLD_AXIS_ITEMS,default='+X')
    bpy.types.Scene.normal_align_v178_axis=EnumProperty(name='Source Normal Axis',items=AXIS_ITEMS,default='AUTO')
    bpy.types.Scene.normal_align_v178_heading=BoolProperty(name='Align Surface Heading',default=True)
    bpy.types.Scene.normal_align_v178_flip=BoolProperty(name='Oppose Normals',default=False)
    bpy.types.Scene.normal_align_v178_pitch=FloatProperty(name='Up / Down',subtype='ANGLE',default=0)
    bpy.types.Scene.normal_align_v178_yaw=FloatProperty(name='Left / Right',subtype='ANGLE',default=0)
    bpy.types.Scene.normal_align_v178_axis_flip=BoolProperty(name='Flip Axis 180°',default=False)
    bpy.types.Scene.normal_align_v178_twist=FloatProperty(name='Twist',subtype='ANGLE',default=0)
    bpy.types.Scene.normal_align_v178_offset=FloatProperty(name='Surface Offset',subtype='DISTANCE',default=0)
    addon = bpy.context.preferences.addons.get(NORMALALIGN_Preferences.bl_idname)
    set_sidebar_visible(bool(addon and addon.preferences.show_sidebar_panel))
    tool = VIEW3D_WST_normal_align
    try:
        icon_id = bpy.app.icons.new_triangles_from_file(tool.bl_icon + '.dat')
        if not icon_id:
            raise ValueError('Invalid icon')
        bpy.app.icons.release(icon_id)
    except (RuntimeError, ValueError, OSError):
        tool.bl_icon = 'ops.transform.transform'
        print('Normal Align: custom icon failed to load; using fallback')
    bpy.utils.register_tool(tool, separator=False, group=False)
    _tool_overlay = bpy.types.SpaceView3D.draw_handler_add(draw_tool_gizmo, (), 'WINDOW', 'POST_PIXEL')
    kc=bpy.context.window_manager.keyconfigs.addon
    if kc:
        km=kc.keymaps.new(name='Object Mode',space_type='EMPTY')
        kmi=km.keymap_items.new('object.normal_align_native','N','PRESS',alt=True)
        keys.append((km,kmi))
def unregister():
    global _tool_overlay
    set_sidebar_visible(False)
    if _tool_overlay is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_tool_overlay, 'WINDOW')
        _tool_overlay = None
    _active_drags.clear()
    bpy.utils.unregister_tool(VIEW3D_WST_normal_align)
    for km,kmi in keys: km.keymap_items.remove(kmi)
    keys.clear()
    del bpy.types.Scene.normal_align_v178_flip
    del bpy.types.Scene.normal_align_v178_pitch
    del bpy.types.Scene.normal_align_v178_yaw
    del bpy.types.Scene.normal_align_v178_axis_flip
    del bpy.types.Scene.normal_align_v178_twist
    del bpy.types.Scene.normal_align_v178_offset
    del bpy.types.Scene.normal_align_v178_axis
    del bpy.types.Scene.normal_align_v181_world_axis
    del bpy.types.Scene.normal_align_v180_up_axis
    del bpy.types.Scene.normal_align_v112_alignment
    del bpy.types.Scene.normal_align_v178_heading
    del bpy.types.Scene.normal_align_v178_grab
    del bpy.types.Scene.normal_align_v178_mode
    for cls in reversed(classes): bpy.utils.unregister_class(cls)
if __name__=='__main__': register()
