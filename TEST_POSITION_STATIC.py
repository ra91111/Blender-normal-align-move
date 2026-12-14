# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the actual translation branches with simulated mathutils, not Blender."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
import numpy as np

class V:
    def __init__(self,x): self.a = np.array(x.a if isinstance(x,V) else x,dtype=float)
    @property
    def length_squared(self): return float(self.a @ self.a)
    def normalize(self): self.a /= np.linalg.norm(self.a)
    def __add__(self,o): return V(self.a+V(o).a)
    def __sub__(self,o): return V(self.a-V(o).a)
    def __mul__(self,o): return V(self.a*o)

class M:
    def __init__(self,x): self.a=np.array(x,dtype=float)
    @property
    def translation(self): return V(self.a[:3,3])
    @staticmethod
    def Translation(v):
        a=np.eye(4); a[:3,3]=V(v).a; return M(a)
    def __matmul__(self,o): return M(self.a @ o.a)

source=ast.parse(Path(__file__).with_name('__init__.py').read_text())
functions=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in {'position_only_alignment','position_only_delta'}]
for cls,name in [('OBJECT_OT_normal_align','apply_alignment'),('MESH_OT_normal_align_edit','alignment_transform')]:
    node=next(n for n in source.body if isinstance(n,ast.ClassDef) and n.name==cls)
    functions.append(next(n for n in node.body if isinstance(n,ast.FunctionDef) and n.name==name))
env={'Vector':V,'Matrix':M}
exec(compile(ast.Module(body=functions,type_ignores=[]),'__init__.py','exec'),env)

class PositionTests(unittest.TestCase):
    def test_preset_and_toggle(self):
        for mode in ('PIVOT','SURFACE','AXIS','UPRIGHT','WORLD','LOCAL','POSITION'):
            for lock in (False,True):
                self.assertEqual(env['position_only_alignment'](NS(alignment=mode,lock_rotation=lock)), lock or mode=='POSITION')
    def test_object_contact(self):
        rng=np.random.default_rng(77)
        for mode,lock in [('POSITION',False),('SURFACE',True),('WORLD',True),('PIVOT',True)]:
            for grab in ('ORIGIN','FACE','VERTEX','POINT'):
                for _ in range(50):
                    # Arbitrary rotated, non-uniform and signed object scale.
                    R,_=np.linalg.qr(rng.normal(size=(3,3)))
                    a=np.eye(4);a[:3,:3]=R@np.diag([2.,.4,-1.]);a[:3,3]=rng.normal(size=3)
                    anchor=rng.normal(size=3) if grab!='ORIGIN' else a[:3,3]
                    point=rng.normal(size=3);n=rng.normal(size=3);offset=float(rng.normal())
                    op=NS(original=a.ravel(),grab=grab,source_point=anchor,target_point=point,target_normal=n,offset=offset,alignment=mode,lock_rotation=lock,twist=1.5,axis_flip=True)
                    ob=NS();env['apply_alignment'](op,None,ob)
                    out=ob.matrix_world.a
                    np.testing.assert_array_equal(out[:3,:3],a[:3,:3])
                    np.testing.assert_allclose(anchor+out[:3,3]-a[:3,3],point+n/np.linalg.norm(n)*offset,atol=1e-12)
    def test_edit_contact_and_free(self):
        for mode,lock in [('POSITION',False),('SURFACE',True)]:
            for snapped in (True,False):
                for vertex_flag in (True,False):
                    op=NS(alignment=mode,lock_rotation=lock,redo_center=(2,3,4),redo_snapped=snapped,redo_vertex_position=vertex_flag,redo_target_point=(10,20,30),redo_target_normal=(0,0,2),offset=.5,free_delta=(1,2,3),axis_flip=True,twist=2)
                    out=env['alignment_transform'](op).a
                    np.testing.assert_array_equal(out[:3,:3],np.eye(3))
                    np.testing.assert_allclose(out[:3,3],(8,17,26.5) if snapped else (1,2,3))
    def test_zero_normal(self):
        np.testing.assert_allclose(env['position_only_delta']((0,0,0),(1,2,3),(0,0,0),5).a,(1,2,3))

if __name__=='__main__': unittest.main()
