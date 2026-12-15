# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise Object/Edit placement and heading-lock math using SciPy stand-ins, not Blender."""
import ast, math, itertools, unittest
from pathlib import Path
from types import SimpleNamespace as NS
import numpy as np
from scipy.spatial.transform import Rotation
class V:
    def __init__(self,x): self.a=np.array(x.a if isinstance(x,V) else x,float)
    def __getitem__(self,i): return self.a[i]
    def __iter__(self): return iter(self.a)
    def __setitem__(self,i,v): self.a[i]=v
    @property
    def length_squared(self): return float(self.a@self.a)
    @property
    def length(self): return float(np.linalg.norm(self.a))
    def copy(self): return V(self.a.copy())
    def cross(self,o): return V(np.cross(self.a,V(o).a))
    def orthogonal(self): return self.cross(V(np.eye(3)[np.argmin(abs(self.a))]))
    def normalize(self): self.a=self.normalized().a
    def normalized(self): return V(self.a/np.linalg.norm(self.a)) if self.length else self.copy()
    def dot(self,o): return float(self.a @ V(o).a)
    def __add__(self,o): return V(self.a+V(o).a)
    def __sub__(self,o): return V(self.a-V(o).a)
    def __mul__(self,o): return V(self.a*o)
    def __neg__(self): return V(-self.a)
    def __truediv__(self,o): return V(self.a/o)
    def rotation_difference(self,o):
        a,b=self.normalized().a,V(o).normalized().a
        cross=np.cross(a,b); length=np.linalg.norm(cross)
        if length<1e-12:
            if a@b>0: return Q()
            axis=np.eye(3)[np.argmin(abs(a))]; return Q(V(np.cross(a,axis)),math.pi)
        return Q(V(cross),math.atan2(length,a@b))
class M:
    def __init__(self,x): self.a=np.array([list(r) for r in x],float)
    @property
    def col(self): return [V(v) for v in self.a.T]
    def transposed(self): return M(self.a.T)
    def inverted(self): return M(np.linalg.inv(self.a))
    def to_3x3(self): return M(self.a[:3,:3])
    def to_quaternion(self):
        q=Q();m=self.a[:3,:3];q.r=Rotation.from_matrix(m/np.linalg.norm(m,axis=0));return q
    @staticmethod
    def Identity(n): return M(np.eye(n))
    @staticmethod
    def Translation(v):
        m=np.eye(4);m[:3,3]=V(v).a;return M(m)
    @property
    def translation(self): return V(self.a[:3,3])
    def __matmul__(self,o):
        if isinstance(o,M):return M(self.a@o.a)
        if self.a.shape==(4,4): return V((self.a@np.r_[V(o).a,1])[:3])
        return V(self.a@V(o).a)
    def to_4x4(self):
        m=np.eye(4);m[:3,:3]=self.a;return M(m)
class Q:
    def __init__(self,axis=None,angle=0):
        self.r=axis.r if isinstance(axis,Q) else Rotation.identity() if axis is None else (Rotation.from_quat(np.roll(np.asarray(axis),-1)) if len(list(axis))==4 else Rotation.from_rotvec(V(axis).normalized().a*angle))
    def normalized(self): return self
    def inverted(self):
        q=Q();q.r=self.r.inv();return q
    def __matmul__(self,o):
        if isinstance(o,V): return V(self.r.apply(o.a))
        q=Q();q.r=self.r*o.r;return q
    def to_matrix(self):return M(self.r.as_matrix())
source=ast.parse(Path(__file__).with_name('__init__.py').read_text())
funcs=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in {'position_only_alignment','surface_twist_locked','normal_only_alignment_rotation','box_ray_face','box_contact_face','box_face_frame','box_corners','bounding_box_grab','edit_bounds_contact','object_flip_support_offset','mesh_contact_minimum','flipped_mesh_contact_offset','position_only_delta','edit_bounds_support','edge_frame','opposite_box_frame','opposite_signed_axis','axis_surface_rotation','world_surface_rotation','projected_world_axis'}]
cls=next(n for n in source.body if isinstance(n,ast.ClassDef) and n.name=='OBJECT_OT_normal_align')
funcs.extend(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in {'apply_alignment','quarter_rotation'})
cls=next(n for n in source.body if isinstance(n,ast.ClassDef) and n.name=='MESH_OT_normal_align_edit')
funcs.extend(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='alignment_transform')
env={'Vector':V,'Matrix':M,'Quaternion':Q,'math':math,'np':None,'constrain_alignment_rotation':lambda self,q:q}
exec(compile(ast.Module(body=funcs,type_ignores=[]),'__init__.py','exec'),env)
class TestBounds(unittest.TestCase):
    def test_six_ray_faces(self):
        for i in range(3):
            for sign in (-1,1):
                direction=np.eye(3)[i]*sign
                self.assertEqual(env['box_ray_face']([-1]*3,[1]*3,-3*direction,direction),(i,-sign))
                self.assertEqual(env['box_ray_face']([-1]*3,[1]*3,[0]*3,direction),(i,sign))
    def test_opposite_face_frame_and_contact(self):
        rng=np.random.default_rng(83)
        for _ in range(25):
            lo=V(rng.uniform(-4,-.1,3));hi=V(rng.uniform(.1,5,3))
            m=np.eye(4);m[:3,:3]=Rotation.random(random_state=rng).as_matrix()@np.diag(rng.uniform(.2,3,3));m[:3,3]=rng.normal(size=3)
            mat=M(m);region=NS(x=0,y=0);obj=NS();scene=NS(normal_align_object_box_opposite=False)
            env['invertible_object_matrix']=lambda mat: True
            env['object_grab_box']=lambda c,o:(lo,hi,mat)
            env['edit_grab_box']=lambda meshes,frame:(lo,hi,mat)
            for axis,sign in itertools.product(range(3),(-1,1)):
                hovered=(axis,sign);opposite=(axis,-sign)
                self.assertEqual(env['box_contact_face'](hovered,False),hovered)
                self.assertEqual(env['box_contact_face'](hovered,True),opposite)
                origin=(lo+hi)*.5;origin[axis]=hi[axis]+1 if sign>0 else lo[axis]-1
                direction=V(np.eye(3)[axis]*-sign)
                env['view3d_utils']=NS(region_2d_to_origin_3d=lambda *a: mat@origin,region_2d_to_vector_3d=lambda *a: mat.to_3x3()@direction)
                for enabled in (False,True):
                    side=-sign if enabled else sign
                    expected=(lo+hi)*.5;expected[axis]=hi[axis] if side>0 else lo[axis]
                    normal=mat.to_3x3().inverted().transposed()@V(np.eye(3)[axis]*side)
                    frame=env['box_face_frame'](lo,hi,mat,region,None,(0,0),opposite=enabled)
                    self.assertEqual(frame[3],(axis,side))
                    np.testing.assert_allclose(frame[0].a,(mat@expected).a,atol=1e-10)
                    np.testing.assert_allclose(frame[1].a,normal.normalized().a,atol=1e-10)
                    self.assertAlmostEqual(frame[1].dot(frame[2]),0,places=10)
                    scene.normal_align_object_box_opposite=enabled
                    hit=env['bounding_box_grab'](NS(scene=scene),NS(mouse_x=0,mouse_y=0),obj,(obj,None,normal),region,None,None)
                    edit,bounds=env['edit_bounds_contact']([],mat,region,None,(0,0),normal,opposite=enabled)
                    for point in (hit[1],edit[0]):
                        np.testing.assert_allclose(point.a,frame[0].a,atol=1e-10)
                    self.assertEqual(len(bounds),24)
    def test_opposite_face_fallback(self):
        env['invertible_object_matrix']=lambda mat: True
        env['view3d_utils']=NS(region_2d_to_origin_3d=lambda *a:V((2,2,2)),region_2d_to_vector_3d=lambda *a:V((1,0,0)))
        for axis,sign in itertools.product(range(3),(-1,1)):
            frame=env['box_face_frame'](V((-1,-1,-1)),V((1,1,1)),M.Identity(4),NS(x=0,y=0),None,(0,0),V(np.eye(3)[axis]*sign),opposite=True)
            self.assertEqual(frame[3],(axis,-sign))
            np.testing.assert_allclose(frame[0].a,np.eye(3)[axis]*-sign)
    def test_ray_miss(self):
        self.assertIsNone(env['box_ray_face']([-1]*3,[1]*3,[2,0,0],[0,1,0]))
        self.assertIsNone(env['box_ray_face']([-1]*3,[1]*3,[2,0,0],[1,0,0]))
    def test_bounding_support_and_spin(self):
        rng=np.random.default_rng(80);corners=np.array(list(itertools.product((-1,2),(-2,1),(-.5,4))))
        for locked in (True,False):
            for steps in range(5):
                for _ in range(60):
                    m=np.eye(4);m[:3,:3]=Rotation.random(random_state=rng).as_matrix()@np.diag([.8,2,1.3]);m[:3,3]=rng.normal(size=3)
                    p=(m@np.array([.5,-.5,4,1]))[:3];sn=m[:3,2]/np.linalg.norm(m[:3,2]);tn=rng.normal(size=3);tn/=np.linalg.norm(tn);target=rng.normal(size=3);offset=float(rng.normal())
                    spin=steps*math.pi/2
                    op=NS(original=m.ravel(),grab='BOUNDS',source_point=p,source_normal=sn,target_normal=tn,target_point=target,offset=offset,alignment='POSITION' if locked else 'PIVOT',lock_rotation=False,snap_spin=spin,flip=True,twist=0,quarter_rotation=lambda:Q(),flip_bounds_valid=True,flip_bounds=corners.ravel(),axis_flip=False)
                    ob=NS();env['apply_alignment'](op,None,ob);out=ob.matrix_world.a
                    world=corners@out[:3,:3].T+out[:3,3]
                    self.assertAlmostEqual(float(((world-target)@tn).min()),offset,places=10)
                    base=np.eye(3) if locked else V(sn).rotation_difference(V(-tn)).r.as_matrix()
                    expected=Rotation.from_rotvec(tn*spin).as_matrix()@base@m[:3,:3]
                    np.testing.assert_allclose(out[:3,:3],expected,atol=1e-10)
    def test_face_spin_keeps_anchor(self):
        for steps in range(1,5):
            m=np.eye(4);m[:3,3]=[3,4,5]
            op=NS(original=m.ravel(),grab='FACE',source_point=(4,4,5),source_normal=(0,0,1),target_normal=(0,1,0),target_point=(10,20,30),offset=.2,alignment='POSITION',lock_rotation=False,snap_spin=steps*math.pi/2,axis_flip=True)
            ob=NS();env['apply_alignment'](op,None,ob)
            np.testing.assert_allclose(ob.matrix_world.a@np.array([1,0,0,1]),[10,20.2,30,1],atol=1e-10)
    def test_heading_lock_masks(self):
        for mask in itertools.product((False,True),repeat=3):
            for enabled in (False,True):
                self.assertEqual(env['surface_twist_locked'](NS(lock_rotation=enabled,lock_rotation_axes=mask)),enabled and mask==(False,False,True))
    def test_heading_lock_object_and_edit(self):
        rng=np.random.default_rng(82)
        corners=np.array(list(itertools.product((-1,2),(-2,1),(-.5,4))))
        for flip in (False,True):
            for _ in range(150):
                frame=Rotation.random(random_state=rng).as_matrix();m=np.eye(4);m[:3,:3]=frame@np.diag([1.2,.7,2]);m[:3,3]=rng.normal(size=3)
                sn=frame[:,2];tangent=frame[:,0];tn=rng.normal(size=3);tn/=np.linalg.norm(tn)
                point=rng.normal(size=3);anchor=m[:3,3];offset=.2
                desired=-tn if flip else tn
                expected=V(sn).rotation_difference(V(desired)).r.as_matrix()
                for target_heading in ([1.,0.,0.],[0.,1.,0.]):
                    common=dict(alignment='SURFACE',lock_rotation=True,lock_rotation_axes=(False,False,True),flip=flip,align_heading=True,twist=1.5,pitch=0.,yaw=0.,axis_flip=False,offset=offset)
                    op=NS(**common,original=m.ravel(),grab='BOUNDS',source_point=anchor,source_normal=sn,source_tangent=tangent,target_normal=tn,target_tangent=target_heading,target_point=point,snap_spin=0.,quarter_rotation=lambda:Q(),flip_bounds_valid=True,flip_bounds=corners.ravel())
                    ob=NS();env['apply_alignment'](op,None,ob);out=ob.matrix_world.a
                    np.testing.assert_allclose(out[:3,:3],expected@m[:3,:3],atol=1e-10)
                    world=corners@out[:3,:3].T+out[:3,3]
                    self.assertAlmostEqual(float(((world-point)@tn).min()),offset,places=10)
                    oldworld=corners@m[:3,:3].T+m[:3,3]
                    edit=NS(**common,redo_center=anchor,redo_normal=sn,redo_tangent=tangent,redo_basis=np.roll(Rotation.from_matrix(frame).as_quat(),1),redo_snapped=True,redo_vertex_position=False,redo_source_kind='BOUNDS',redo_bounds=oldworld.ravel(),free_delta=(0,0,0),redo_target_point=point,redo_target_normal=tn,redo_target_tangent=target_heading,redo_target_basis=(1,0,0,0))
                    transform=env['alignment_transform'](edit).a
                    np.testing.assert_allclose(transform[:3,:3],expected,atol=1e-10)
                    np.testing.assert_allclose(transform[:3,:3]@sn,desired,atol=1e-10)
                    newworld=oldworld@transform[:3,:3].T+transform[:3,3]
                    self.assertAlmostEqual(float(((newworld-point)@tn).min()),offset,places=10)
    def test_heading_lock_antiparallel(self):
        op=NS(alignment='SURFACE',flip=False)
        q=env['normal_only_alignment_rotation'](op,M.Identity(4),(0,0,1),(1,0,0),(0,0,-1))
        np.testing.assert_allclose(q.r.apply([0,0,1]),[0,0,-1],atol=1e-10)
        np.testing.assert_allclose(q.r.apply([1,0,0]),[1,0,0],atol=1e-10)
    def test_heading_lock_signed_axis(self):
        frame=Rotation.from_euler('xyz',[.4,.8,-.7]);m=M(frame.as_matrix())
        for mode in ('AXIS','UPRIGHT','WORLD'):
            for axis in ('+X','-X','+Y','-Y','+Z','-Z'):
                for flip in (False,True):
                    op=NS(alignment=mode,normal_axis=axis,up_axis=axis,flip=flip)
                    q=env['normal_only_alignment_rotation'](op,m,(0,0,1),(1,0,0),(0,1,0))
                    v=frame.apply(np.eye(3)['XYZ'.index(axis[-1])] * (-1 if axis[0]=='-' else 1))
                    expected=np.array([0,1,0])*(-1 if mode=='AXIS' and flip else 1)
                    np.testing.assert_allclose(q.r.apply(v),expected,atol=1e-10)
    def test_opposite_contact_all_presets(self):
        rng=np.random.default_rng(86)
        corners=np.array(list(itertools.product((-1,2),(-2,1),(-.5,4))))
        mid=corners.mean(axis=0)
        modes=[('PIVOT','AUTO'),('SURFACE','AUTO'),('AXIS','AUTO'),('AXIS','+X'),('AXIS','-Y'),('UPRIGHT','+Z'),('WORLD','-Z'),('LOCAL','AUTO'),('POSITION','AUTO')]
        for mode,axis in modes:
            for opposite in (False,True):
                for xflip in (False,True):
                    for locked in (False,True):
                        for _ in range(8):
                            frame=Rotation.random(random_state=rng).as_matrix()
                            m=np.eye(4);m[:3,:3]=frame@np.diag([.8,2,1.3]);m[:3,3]=rng.normal(size=3)
                            target_rot=Rotation.random(random_state=rng);tframe=target_rot.as_matrix()
                            tn=tframe[:,2];tt=tframe[:,0];target=rng.normal(size=3);offset=.13
                            # Opposite Face toggle at pick time, X at solve time.
                            local=mid.copy();local[2]=corners[:,2].min() if opposite else corners[:,2].max()
                            sn=frame[:,2]*(-1 if opposite else 1);st=frame[:,0];anchor=(m@np.r_[local,1])[:3]
                            common=dict(alignment=mode,normal_axis=axis,up_axis=axis if axis!='AUTO' else '+Z',world_axis='+X',lock_rotation=locked,lock_rotation_axes=(True,True,True),flip=True,align_heading=True,twist=0.,pitch=0.,yaw=0.,axis_flip=xflip,offset=offset)
                            target_q=np.roll(target_rot.as_quat(),1);source_q=np.roll(Rotation.from_matrix(frame).as_quat(),1)
                            op=NS(**common,original=m.ravel(),grab='BOUNDS',source_point=anchor,source_normal=sn,source_tangent=st,target_point=target,target_normal=tn,target_tangent=tt,target_rotation=target_q,snap_spin=0.,flip_bounds_valid=True,flip_bounds=corners.ravel())
                            op.quarter_rotation=lambda:env['quarter_rotation'](op)
                            ob=NS();env['apply_alignment'](op,None,ob);out=ob.matrix_world.a
                            oldworld=corners@m[:3,:3].T+m[:3,3]
                            edit=NS(**common,redo_center=anchor,redo_normal=sn,redo_tangent=st,redo_basis=source_q,redo_snapped=True,redo_vertex_position=False,redo_source_kind='BOUNDS',redo_bounds=oldworld.ravel(),free_delta=(0,0,0),redo_target_point=target,redo_target_normal=tn,redo_target_tangent=tt,redo_target_basis=target_q)
                            transform=env['alignment_transform'](edit).a
                            np.testing.assert_allclose(out,transform@m,atol=1e-10)
                            world=corners@out[:3,:3].T+out[:3,3]
                            self.assertAlmostEqual(float(((world-target)@tn).min()),offset,places=10)
                            result=out[:3,:3]/np.linalg.norm(out[:3,:3],axis=0)
                            if locked or mode=='POSITION':
                                np.testing.assert_allclose(result,frame,atol=1e-10)
                            elif mode=='LOCAL':
                                np.testing.assert_allclose(result,tframe,atol=1e-10)
                            elif mode in ('PIVOT','SURFACE') or (mode=='AXIS' and axis=='AUTO'):
                                sign=(-1 if opposite else 1)*(-1 if xflip else 1)
                                np.testing.assert_allclose(result[:,2]*sign,-tn,atol=1e-10)
                                if mode!='PIVOT': np.testing.assert_allclose(result[:,0],tt,atol=1e-10)
                            else:
                                idx='XYZ'.index(axis[-1]);sign=(-1 if axis[0]=='-' else 1)*(-1 if xflip else 1)
                                np.testing.assert_allclose(result[:,idx]*sign,tn*(-1 if mode=='AXIS' else 1),atol=1e-10)
    def test_box_x_and_heading_lock(self):
        # On an exactly antiparallel normal, retain the original in-plane tangent.
        corners=np.array(list(itertools.product((-1,1),(-2,2),(-3,3))))
        op=NS(original=np.eye(4).ravel(),grab='BOUNDS',source_point=(0,0,3),source_normal=(0,0,1),source_tangent=(1,0,0),target_normal=(0,0,1),target_tangent=(0,1,0),target_point=(0,0,0),alignment='SURFACE',lock_rotation=True,lock_rotation_axes=(False,False,True),flip=False,align_heading=True,twist=2.,pitch=0.,yaw=0.,axis_flip=True,offset=0.,snap_spin=0.,flip_bounds_valid=True,flip_bounds=corners.ravel())
        op.quarter_rotation=lambda:env['quarter_rotation'](op)
        ob=NS();env['apply_alignment'](op,None,ob)
        np.testing.assert_allclose(ob.matrix_world.a[:3,:3]@np.array([1.,0,0]),[1,0,0],atol=1e-10)
        np.testing.assert_allclose(ob.matrix_world.a[:3,:3]@np.array([0.,0,-1]),[0,0,1],atol=1e-10)
    def test_x_never_adds_post_alignment_half_turn(self):
        for grab in ('SURFACE','FACE','VERTEX','ORIGIN','BOUNDS'):
            op=NS(grab=grab,flip_bounds_valid=True,axis_flip=True,target_normal=(0,0,1),target_tangent=(1,0,0),pitch=.2,yaw=-.3)
            q=env['quarter_rotation'](op)
            expected=Rotation.from_rotvec([0,-.3,0])*Rotation.from_rotvec([.2,0,0])
            np.testing.assert_allclose(q.r.as_matrix(),expected.as_matrix(),atol=1e-10)
    def test_non_box_opposite_contact_all_presets(self):
        rng=np.random.default_rng(87)
        corners=np.array(list(itertools.product((-1,2),(-2,1),(-.5,4))))
        # An asymmetric mesh whose support differs from its AABB.
        verts=np.array([[-1,-2,-.5],[2,1,4],[-1,1,1],[1,-2,2],[.4,.2,3]])
        evaluated=NS(data=NS(vertices=[NS(co=V(v)) for v in verts]))
        context=NS(evaluated_depsgraph_get=lambda:None)
        modes=[('PIVOT','AUTO'),('SURFACE','AUTO'),('AXIS','AUTO'),('AXIS','+X'),('AXIS','-Y'),('UPRIGHT','+Z'),('WORLD','-Z'),('LOCAL','AUTO'),('POSITION','AUTO')]
        for grab in ('SURFACE','FACE','VERTEX','ORIGIN'):
            for mode,axis in modes:
                for locked in (False,True):
                    for _ in range(8):
                        frame=Rotation.random(random_state=rng).as_matrix();m=np.eye(4);m[:3,:3]=frame@np.diag([.8,2,1.3]);m[:3,3]=rng.normal(size=3)
                        target_rot=Rotation.random(random_state=rng);tframe=target_rot.as_matrix();tn=tframe[:,2];tt=tframe[:,0];target=rng.normal(size=3);offset=.13
                        anchor=m[:3,3] if grab=='ORIGIN' else (m@np.array([.2,.3,4,1]))[:3]
                        sn=frame[:,2];st=frame[:,0]
                        common=dict(alignment=mode,normal_axis=axis,up_axis=axis if axis!='AUTO' else '+Z',world_axis='+X',lock_rotation=locked,lock_rotation_axes=(True,True,True),flip=True,align_heading=True,twist=0.,pitch=0.,yaw=0.,axis_flip=True,offset=offset)
                        tq=np.roll(target_rot.as_quat(),1);sq=np.roll(Rotation.from_matrix(frame).as_quat(),1)
                        op=NS(**common,original=m.ravel(),grab=grab,source_point=anchor,source_normal=sn,source_tangent=st,target_point=target,target_normal=tn,target_tangent=tt,target_rotation=tq,snap_spin=0.,flip_bounds_valid=True,flip_bounds=corners.ravel())
                        op.quarter_rotation=lambda:env['quarter_rotation'](op)
                        ob=NS(evaluated_get=lambda dg:evaluated);env['apply_alignment'](op,context,ob);out=ob.matrix_world.a
                        oldworld=corners@m[:3,:3].T+m[:3,3]
                        edit=NS(**common,redo_center=anchor,redo_normal=sn,redo_tangent=st,redo_basis=sq,redo_snapped=True,redo_vertex_position=False,redo_source_kind=grab,redo_bounds=oldworld.ravel(),free_delta=(0,0,0),redo_target_point=target,redo_target_normal=tn,redo_target_tangent=tt,redo_target_basis=tq)
                        transform=env['alignment_transform'](edit).a
                        np.testing.assert_allclose(out[:3,:3],(transform@m)[:3,:3],atol=1e-10)
                        result=out[:3,:3]/np.linalg.norm(out[:3,:3],axis=0)
                        if locked or mode=='POSITION':
                            np.testing.assert_allclose(result,frame,atol=1e-10)
                            np.testing.assert_allclose((out@np.linalg.inv(m)@np.r_[anchor,1])[:3],target+tn*offset,atol=1e-10)
                            continue
                        world=verts@out[:3,:3].T+out[:3,3]
                        self.assertAlmostEqual(float(((world-target)@tn).min()),offset,places=10)
                        newworld=oldworld@transform[:3,:3].T+transform[:3,3]
                        self.assertAlmostEqual(float(((newworld-target)@tn).min()),offset,places=10)
                        if mode=='LOCAL': np.testing.assert_allclose(result,tframe,atol=1e-10)
                        elif mode in ('PIVOT','SURFACE') or (mode=='AXIS' and axis=='AUTO'):
                            np.testing.assert_allclose(result[:,2],tn,atol=1e-10)
                            if mode!='PIVOT': np.testing.assert_allclose(result[:,0],tt,atol=1e-10)
                        else:
                            idx='XYZ'.index(axis[-1]);sign=1 if axis[0]=='-' else -1
                            np.testing.assert_allclose(result[:,idx]*sign,tn*(-1 if mode=='AXIS' else 1),atol=1e-10)
if __name__=='__main__':unittest.main()
