# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the actual pivot storage/frame helpers with NumPy/SciPy stand-ins."""
import ast
import math
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
import numpy as np
from scipy.spatial.transform import Rotation
from TEST_BOUNDS_STATIC import V, M, Q

source = ast.parse(Path(__file__).with_name('__init__.py').read_text())
names = {'pivot_key', 'object_pivot_keys', 'snapshot_object_pivots', 'restore_object_pivots',
         'stored_object_anchor', 'copy_opposite_pivot', 'restore_opposite_pivot', 'invertible_object_matrix',
         'remember_object_face', 'stable_local_face_axis', 'object_origin_frame', 'object_grabbed_face_frame',
         'opposite_face_pivot', 'object_transform_face_frame', 'object_gizmo_frame', 'object_face_scale_active',
         'transform_face_anchor', 'transform_object_pivots', 'edge_frame', 'migrate_object_settings'}
constants = {'_OBJECT_FACE_ANCHOR', '_OBJECT_ANCHOR_GRAB', '_OBJECT_PIVOT_FLIPPED', '_OBJECT_GRAB_MODES',
             '_OBJECT_ORIGIN_FLIP_AXIS', '_OBJECT_SETTINGS_MIGRATED'}
nodes = [n for n in source.body if (isinstance(n, ast.FunctionDef) and n.name in names)
         or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in constants for t in n.targets))]
cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'OBJECT_OT_normal_align')
nodes += [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in {'apply_free'}]
flip_cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'OBJECT_OT_normal_align_flip_pivot')
flip_exec = next(n for n in flip_cls.body if isinstance(n, ast.FunctionDef) and n.name == 'execute')
flip_exec.name = 'execute_flip'
nodes.append(flip_exec)
# Exercise the real alignment function using the already extracted test environment.
from TEST_BOUNDS_STATIC import env as bounds_env
env = dict(Vector=V, Matrix=M, Quaternion=Q, math=math)
exec(compile(ast.Module(body=nodes, type_ignores=[]), '__init__.py', 'exec'), env)

class Object(dict):
    type = 'MESH'
    is_editable = True
    def __init__(self, mat):
        super().__init__(); self.matrix_world = mat

class Scene(dict):
    is_editable = True
    def is_property_set(self, name):
        return name in self.explicit_properties

    explicit_properties = frozenset('normal_align_v112_alignment' if k == 'alignment' else 'normal_align_v178_'+k
                                    for k in ('alignment','flip','pitch','yaw','twist','offset','axis_flip'))

class TestGrabPivots(unittest.TestCase):
    def setUp(self):
        a = np.eye(4); a[:3,:3] = Rotation.from_euler('xyz', [.4,.8,-.2]).as_matrix() @ np.diag([1.5,.4,2.]); a[:3,3] = [3.,-4.,7.]
        self.ob = Object(M(a))
        self.sc = NS(normal_align_object_combined=True, normal_align_v178_grab='FACE',
                     normal_align_v180_up_axis='+Z', normal_align_object_orientation='LOCAL')
        self.c = NS(active_object=self.ob, scene=self.sc)
        self.modes = ['SURFACE','VERTEX','FACE','BOUNDS']
    def call(self, name, *args):
        return env[name](*args)
    def save(self, mode, point):
        m = self.ob.matrix_world
        normal = m.to_3x3().inverted().transposed() @ V((0,0,1))
        tangent = m.to_3x3() @ V((1,0,0))
        self.assertTrue(self.call('remember_object_face', self.ob, m, m@V(point), normal, tangent, mode))
    def test_independent_grabs_and_flip(self):
        for i,mode in enumerate(self.modes):
            self.save(mode, (i,1,2))
            self.call('restore_opposite_pivot', self.ob, mode, [i,1,-2])
        world = self.ob.matrix_world.a.copy()
        for i,mode in enumerate(self.modes):
            self.sc.normal_align_v178_grab = mode
            p, frame = self.call('object_grabbed_face_frame', self.c)
            fp, ff = self.call('object_transform_face_frame', self.c)
            np.testing.assert_allclose(p.a,(self.ob.matrix_world@V((i,1,2))).a)
            np.testing.assert_allclose(fp.a,(self.ob.matrix_world@V((i,1,-2))).a)
            np.testing.assert_allclose(ff.col[2].a,-frame.col[2].a)
        self.save('SURFACE', (4,5,6))
        self.assertFalse(self.call('copy_opposite_pivot',self.ob,'SURFACE'))
        self.assertEqual(self.call('copy_opposite_pivot',self.ob,'VERTEX'),[1,1,-2])
        np.testing.assert_array_equal(world,self.ob.matrix_world.a)
    def test_flip_operator_all_five_grab_modes(self):
        # Exercise the actual operator body; deterministic bounds stand in for Blender's evaluated mesh.
        env['object_cage_bounds'] = lambda c, basis, point, objects: {'center': point + basis.col[2]*.5, 'half': NS(z=2.)}
        env['redraw_gizmo_viewports'] = lambda *a: None
        op = NS(report=lambda *args: self.fail(str(args)))
        for mode in self.modes + ['ORIGIN']:
            self.sc.normal_align_v178_grab = mode
            if mode != 'ORIGIN': self.save(mode, (1,2,3))
            before, frame = self.call('object_grabbed_face_frame', self.c)
            self.assertEqual(self.call('execute_flip',op,self.c),{'FINISHED'})
            point, flipped = self.call('object_transform_face_frame', self.c)
            np.testing.assert_allclose(point.a,(before-frame.col[2]*1.5).a)
            np.testing.assert_allclose(flipped.col[2].a,-frame.col[2].a)
            self.assertEqual(self.call('execute_flip',op,self.c),{'FINISHED'})
            point, restored = self.call('object_transform_face_frame', self.c)
            np.testing.assert_allclose(point.a,before.a)
            np.testing.assert_allclose(restored.a,frame.a)
    def test_origin_axis_and_flip(self):
        self.sc.normal_align_v178_grab = 'ORIGIN'
        self.sc.normal_align_v180_up_axis = '-Y'
        p, frame = self.call('object_grabbed_face_frame',self.c)
        np.testing.assert_allclose(p.a,self.ob.matrix_world.translation.a)
        expected = self.ob.matrix_world.to_quaternion().to_matrix()@V((0,-1,0))
        np.testing.assert_allclose(frame.col[2].a,expected.a)
        self.assertFalse(self.call('object_face_scale_active',self.c))
        self.call('restore_opposite_pivot',self.ob,'ORIGIN',[0,3,0],'-Y')
        fp, ff = self.call('object_transform_face_frame',self.c)
        np.testing.assert_allclose(fp.a,(self.ob.matrix_world@V((0,3,0))).a)
        self.assertTrue(self.call('object_face_scale_active',self.c))
        self.sc.normal_align_v180_up_axis = '+X'
        p2, _ = self.call('object_transform_face_frame',self.c)
        np.testing.assert_allclose(p2.a,p.a)
    def test_legacy_face_data_and_cancel_snapshot(self):
        self.ob[env['_OBJECT_FACE_ANCHOR']] = [1,2,3,0,0,1,1,0,0]
        self.ob[env['_OBJECT_PIVOT_FLIPPED']] = [1,2,-3]
        before = self.call('snapshot_object_pivots',self.ob)
        self.assertEqual(self.call('copy_opposite_pivot',self.ob,'FACE'),[1,2,-3])
        self.assertIsNone(self.call('stored_object_anchor',self.ob,'BOUNDS'))
        self.save('FACE',(7,8,9)); self.save('BOUNDS',(1,2,0))
        self.assertFalse(self.call('copy_opposite_pivot',self.ob,'FACE'))
        self.call('restore_object_pivots',self.ob,before)
        self.assertEqual(self.call('snapshot_object_pivots',self.ob),before)
    def test_affine_updates_all_saved_contacts(self):
        for i,mode in enumerate(self.modes):
            self.save(mode,(i,1,2)); self.call('restore_opposite_pivot',self.ob,mode,[i,1,-2])
        self.call('restore_opposite_pivot',self.ob,'ORIGIN',[0,0,-2],'+Z')
        before = self.call('snapshot_object_pivots',self.ob)
        a = np.array([[2.,.3,0,3],[0,1.3,.4,4],[.2,0,.8,-5],[0,0,0,1]])
        aff = M(a)
        after = self.call('transform_object_pivots',before,aff)
        self.call('restore_object_pivots',self.ob,after)
        for i,mode in enumerate(self.modes):
            stored=self.call('stored_object_anchor',self.ob,mode)
            np.testing.assert_allclose(stored[:3],(aff@V((i,1,2))).a)
            np.testing.assert_allclose(stored[3:6],(aff.to_3x3().inverted().transposed()@V((0,0,1))).normalized().a)
            np.testing.assert_allclose(self.call('copy_opposite_pivot',self.ob,mode),(aff@V((i,1,-2))).a)
        np.testing.assert_allclose(self.call('copy_opposite_pivot',self.ob,'ORIGIN','+Z'),(aff@V((0,0,-2))).a)
        self.call('restore_object_pivots',self.ob,before)
        self.assertEqual(self.call('snapshot_object_pivots',self.ob),before)
    def test_missing_geometry_never_reuses_other_mode(self):
        self.save('FACE',(0,0,2)); self.sc.normal_align_v178_grab='VERTEX'
        self.assertIsNone(self.call('object_grabbed_face_frame',self.c))
        self.assertIsNone(self.call('object_transform_face_frame',self.c))
        np.testing.assert_allclose(self.call('object_gizmo_frame',self.c)[0].a,self.ob.matrix_world.translation.a)
    def test_flipped_origin_center_drag_uses_displayed_point(self):
        a=self.ob.matrix_world.a; contact=(self.ob.matrix_world@V((0,0,-2))).a
        target=np.array([9.,2.,-3.]); ob=NS()
        op=NS(original=a.ravel(),grab='ORIGIN',pivot_drag=True,source_point=contact,free_point=target)
        self.call('apply_free',op,None,ob)
        np.testing.assert_allclose((ob.matrix_world@V((0,0,-2))).a,target)
        op.alignment='POSITION';op.lock_rotation=False;op.target_point=target;op.target_normal=(0,0,1);op.offset=.2
        bounds_env['apply_alignment'](op,None,ob)
        np.testing.assert_allclose((ob.matrix_world@V((0,0,-2))).a,target+[0,0,.2])
        np.testing.assert_allclose(ob.matrix_world.a[:3,:3],a[:3,:3])
    def test_shared_settings_migration_is_one_time(self):
        sc=Scene();sc.normal_align_v178_grab='VERTEX'
        for k,v in dict(alignment='WORLD',flip=False,pitch=.2,yaw=.4,twist=.6,offset=.8,axis_flip=True).items():
            setattr(sc,'normal_align_v112_alignment' if k=='alignment' else 'normal_align_v178_'+k,v)
            setattr(sc,'normal_align_object_face_'+k,None)
        self.call('migrate_object_settings',sc)
        self.assertEqual(sc.normal_align_object_face_alignment,'WORLD')
        self.assertEqual(sc.normal_align_object_face_offset,.8)
        sc.normal_align_object_face_alignment='POSITION';sc.normal_align_v178_grab='FACE'
        self.call('migrate_object_settings',sc)
        self.assertEqual(sc.normal_align_object_face_alignment,'POSITION')
    def test_invoke_does_not_assign_alternate_grab(self):
        invoke=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='invoke_drag')
        writes=[n for n in ast.walk(invoke) if isinstance(n,ast.Attribute) and n.attr=='grab' and isinstance(n.ctx,ast.Store)]
        self.assertEqual(len(writes),1)

if __name__ == '__main__': unittest.main()
