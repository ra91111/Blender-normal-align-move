# SPDX-License-Identifier: GPL-3.0-or-later
"""Run after installing the actual extension: Blender -b --python-exit-code 1 --python thisfile."""
import bpy,bmesh,sys,itertools,random,time,os
from mathutils import Vector,Matrix,Euler
from types import SimpleNamespace as NS
name='bl_ext.user_default.normal_align'
assert name in bpy.context.preferences.addons, 'Install and enable candidate extension first'
na=sys.modules[name]; assert na.ADDON_VERSION==os.environ.get('EXPECTED_VERSION',na.ADDON_VERSION)
C=bpy.context; sc=C.scene; rng=random.Random(89); EPS=2e-4

def flat(m): return [v for row in m for v in row]
def close(a,b,eps=EPS):
    if isinstance(a,Matrix): assert max(abs(x-y) for x,y in zip(flat(a),flat(b)))<eps,(a,b)
    else: assert (Vector(a)-Vector(b)).length<eps,(a,b)
def randomrot(): return Euler(tuple(rng.uniform(-2.8,2.8) for _ in range(3)),'XYZ').to_matrix()
def cube():
    bpy.ops.object.select_all(action='DESELECT'); bpy.ops.mesh.primitive_cube_add(); return C.object
ob=cube(); sc.normal_align_object_combined=True; sc.normal_align_object_orientation='LOCAL'; sc.normal_align_object_transform_only=False
modes=('SURFACE','VERTEX','ORIGIN','FACE','BOUNDS')
presets=(('PIVOT','AUTO'),('SURFACE','AUTO'),('AXIS','AUTO'),('AXIS','+X'),('AXIS','-Y'),('UPRIGHT','+Z'),('WORLD','-Z'),('LOCAL','AUTO'),('POSITION','AUTO'))
counts=edit_counts=0; start=time.perf_counter()
area=next(a for a in C.screen.areas if a.type=='VIEW_3D'); region=next(r for r in area.regions if r.type=='WINDOW')
for repeat in range(3):
    frame=randomrot(); m=Matrix.Translation(Vector((3,-2,7)))@frame.to_4x4()@Matrix.Diagonal((.8,2,1.3,1))
    for grab,(mode,axis),opposite,locked in itertools.product(modes,presets,(False,True),(False,True)):
        ob.matrix_world=m; C.view_layer.update(); original=ob.matrix_world.copy(); corners=[Vector(v) for v in ob.bound_box]
        sn=frame.col[2].copy(); st=frame.col[0].copy(); target_rot=randomrot(); tn=target_rot.col[2].copy(); tt=target_rot.col[0].copy(); target=Vector((2.3,-1.7,.8)); offset=.13
        anchor=original.translation.copy() if grab=='ORIGIN' else original@Vector((0,0,1)); sc.normal_align_v178_grab=grab
        props=dict(grab=grab,alignment=mode,normal_axis=axis,up_axis=axis if axis!='AUTO' else '+Z',world_axis='+X',lock_rotation=locked,lock_rotation_axes=(True,True,True),flip=True,align_heading=True,twist=0.,pitch=0.,yaw=0.,axis_flip=opposite,offset=offset,original=flat(original),source_point=anchor,source_normal=sn,source_tangent=st,target_point=target,target_normal=tn,target_tangent=tt,target_rotation=target_rot.to_quaternion(),snap_spin=0.,flip_bounds_valid=True,flip_bounds=flat(corners),object_name=ob.name,snapped=True)
        with C.temp_override(area=area,region=region): assert bpy.ops.object.normal_align_pick('EXEC_DEFAULT',**props)=={'FINISHED'}
        C.view_layer.update(); out=ob.matrix_world.copy(); result=out.to_quaternion().to_matrix(); assert sc.normal_align_v178_grab==grab
        if locked or mode=='POSITION': close(result,frame)
        elif mode=='LOCAL': close(result,target_rot)
        elif mode in ('PIVOT','SURFACE') or (mode=='AXIS' and axis=='AUTO'):
            sign=-1 if opposite else 1; close(result.col[2]*sign,-tn)
            if mode!='PIVOT': close(result.col[0],tt)
        else:
            idx='XYZ'.index(axis[-1]); sign=(-1 if axis[0]=='-' else 1)*(-1 if opposite else 1); close(result.col[idx]*sign,tn*(-1 if mode=='AXIS' else 1))
        if grab=='BOUNDS' or (opposite and not locked and mode!='POSITION'):
            contact=min((out@p-target).dot(tn) for p in corners); assert abs(contact-offset)<EPS,(grab,mode,opposite,locked,contact)
        else: close(out@original.inverted()@anchor,target+tn*offset)
        close(out.to_scale(),original.to_scale()); counts+=1
        ed=NS(**{k:props[k] for k in ('alignment','normal_axis','up_axis','world_axis','lock_rotation','lock_rotation_axes','flip','align_heading','twist','pitch','yaw','axis_flip','offset')},redo_center=anchor,redo_normal=sn,redo_tangent=st,redo_basis=frame.to_quaternion(),redo_snapped=True,redo_vertex_position=False,redo_source_kind=grab,redo_bounds=flat([original@p for p in corners]),free_delta=(0,0,0),redo_target_point=target,redo_target_normal=tn,redo_target_tangent=tt,redo_target_basis=target_rot.to_quaternion())
        tr=na.MESH_OT_normal_align_edit.alignment_transform(ed); close((tr@original).to_quaternion().to_matrix(),result)
        if grab=='BOUNDS': close(tr@original,out)
        edit_counts+=1
print(f'PASS: {counts} actual installed object operator executions, {edit_counts} Edit Mode solver cases using real mathutils ({time.perf_counter()-start:.2f}s)',flush=True)
ob.matrix_world=m; C.view_layer.update(); original=ob.matrix_world.copy()
for grab in modes:
    sc.normal_align_v178_grab=grab
    if grab!='ORIGIN': assert na.remember_object_face(ob,original,original@Vector((.4,.2,1)),frame.col[2],frame.col[0],grab)
    else: sc.normal_align_v180_up_axis='+Z'; na.restore_opposite_pivot(ob,grab,False,'+Z')
    p,b=na.object_grabbed_face_frame(C); expected=na.opposite_face_pivot((p,b),na.object_cage_bounds(C,b,p,objects=(ob,)))
    assert bpy.ops.object.normal_align_flip_pivot()=={'FINISHED'}
    fp,fb=na.object_transform_face_frame(C); close(fp,expected[0]); close(fb,expected[1]); close(ob.matrix_world,original)
    assert bpy.ops.object.normal_align_flip_pivot()=={'FINISHED'}
    fp,fb=na.object_transform_face_frame(C); close(fp,p); close(fb,b); close(ob.matrix_world,original)
assert len(na.snapshot_object_pivots(ob))>=4
print('PASS: 10 actual Flip Pivot operator executions for all five modes; object matrix unchanged',flush=True)
objects=[]
for mode in ('XYZ','QUATERNION','AXIS_ANGLE'):
    x=cube(); x.rotation_mode=mode;x.location=(1,2,3);x.scale=(2,3,4);x.rotation_euler=(.3,.5,.7);x.rotation_quaternion=(.8,.2,.3,.4);x.rotation_axis_angle=(.8,1,0,0);x.delta_location=(.1,.2,.3);objects.append(x)
for x in objects:x.select_set(True)
assert bpy.ops.object.normal_align_reset_all()=={'FINISHED'}; C.view_layer.update()
for x in objects:
    close(x.location,(0,0,0));close(x.scale,(1,1,1));close(x.delta_location,(.1,.2,.3));close(x.matrix_basis.to_quaternion().to_matrix(),Matrix.Identity(3))
print('PASS: multi-object reset with Euler, quaternion and axis-angle rotations',flush=True)
bpy.ops.object.select_all(action='DESELECT'); bpy.ops.mesh.primitive_grid_add(x_subdivisions=257,y_subdivisions=257); grid=C.object
bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bm=bmesh.from_edit_mesh(grid.data)
vs=list(bm.verts); orig=[(v,v.co.copy()) for v in vs]; m=grid.matrix_world.copy(); delta=Vector((.5,-.4,1.2)); before=(len(bm.verts),len(bm.edges),len(bm.faces))
t0=time.perf_counter(); na.MESH_OT_normal_align_edit.transform_meshes([(grid,bm,m,m.inverted(),orig)],Matrix.Translation(delta)); bmesh.update_edit_mesh(grid.data,loop_triangles=False,destructive=False); dt=time.perf_counter()-t0
assert before==(len(bm.verts),len(bm.edges),len(bm.faces)); assert all((v.co-co-delta).length<EPS for v,co in orig)
bpy.ops.object.mode_set(mode='OBJECT'); print(f'PASS: real BMesh transform {before[0]:,} vertices; {dt*1000:.1f} ms including update (not interactive latency)',flush=True)
print('EXTENSIVE_RUNTIME_PASS',flush=True)
