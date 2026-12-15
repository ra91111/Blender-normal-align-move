# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone simulations of preview resource lifecycles, not Blender runtime tests."""
import ast
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

class Vert:
    def __init__(self, co, selected=True, hidden=False):
        self.co=co; self.select=selected; self.hide=hidden; self.is_valid=True
class Edge:
    def __init__(self, verts):
        self.verts=verts; self.select=True; self.hide=False; self.is_valid=True
    @property
    def vertices(self): return [v.index for v in self.verts]
class Face(Edge): pass
class Seq(list):
    active=None
    def index_update(self):
        for i,e in enumerate(self): e.index=i
    def ensure_lookup_table(self): pass
class History(list):
    def add(self, el): self.append(el)
class Image:
    users=0; use_fake_user=False
    def as_pointer(self): return id(self)

class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.images=NS(load=Mock(side_effect=lambda *a,**kw:Image()),remove=Mock())
        self.bmesh=NS(types=NS(BMVert=Vert,BMEdge=Edge,BMFace=Face),update_edit_mesh=Mock(),from_edit_mesh=Mock())
        self.gpu=NS(texture=NS(from_image=Mock(side_effect=lambda i:object())))
        with patch.dict(sys.modules,{'bpy':NS(data=NS(images=self.images)), 'bmesh':self.bmesh,'gpu':self.gpu}):
            spec=importlib.util.spec_from_file_location('na_preview_test',Path(__file__).with_name('preview_resources.py'))
            self.m=importlib.util.module_from_spec(spec); spec.loader.exec_module(self.m)
    def make_mesh(self):
        verts=Seq([Vert((0,0,0)),Vert((1,0,0),False),Vert((2,0,0),False,True)])
        edges=Seq([Edge(verts[:2])]); faces=Seq()
        bm=NS(verts=verts,edges=edges,faces=faces,select_history=History([verts[0]]),is_valid=True)
        mesh=NS(is_editmode=True,vertices=verts,edges=edges,polygons=faces,update=Mock())
        flags=[(edges[0],True),(verts[0],True),(verts[1],False)]
        snap=self.m.VisibilitySnapshot(NS(data=mesh),bm,flags,list(bm.select_history),None)
        for el,_ in flags: el.hide=True; el.select=False
        bm.select_history.clear()
        return snap,bm,mesh
    def test_live_restore(self):
        snap,bm,mesh=self.make_mesh(); hook=Mock()
        snap.restore(True,hook)
        self.assertEqual([(v.hide,v.select) for v in bm.verts],[(False,True),(False,False),(True,False)])
        self.assertEqual(bm.select_history,[bm.verts[0]])
        hook.assert_called_once(); self.bmesh.update_edit_mesh.assert_called_once()
    def test_object_mode_recovery(self):
        snap,bm,mesh=self.make_mesh(); bm.is_valid=False; mesh.is_editmode=False
        snap.restore()
        self.assertEqual([(v.hide,v.select) for v in mesh.vertices],[(False,True),(False,False),(True,False)])
        mesh.update.assert_called_once(); self.bmesh.update_edit_mesh.assert_not_called()
    def test_recreated_bmesh(self):
        snap,bm,mesh=self.make_mesh(); bm.is_valid=False
        newverts=Seq([Vert(v.co,v.select,v.hide) for v in bm.verts]); newedges=Seq([Edge(newverts[:2])]); newedges[0].hide=True; newedges[0].select=False
        new=NS(verts=newverts,edges=newedges,faces=Seq(),select_history=History(),is_valid=True)
        self.bmesh.from_edit_mesh.return_value=new
        snap.restore()
        self.assertFalse(newverts[0].hide); self.assertTrue(newverts[0].select); self.assertTrue(newverts[2].hide)
        self.assertEqual(new.select_history,[newverts[0]])
    def test_topology_mismatch_does_not_unhide(self):
        snap,bm,mesh=self.make_mesh(); mesh.is_editmode=False; mesh.vertices.append(Vert((3,0,0)))
        with self.assertRaisesRegex(RuntimeError,'topology changed'): snap.restore()
        self.assertTrue(mesh.vertices[0].hide)
    def test_identity_mismatch_does_not_unhide(self):
        snap,bm,mesh=self.make_mesh(); mesh.is_editmode=False; mesh.vertices[0].co=(4,0,0)
        with self.assertRaisesRegex(RuntimeError,'identity changed'): snap.restore()
        self.assertTrue(mesh.vertices[0].hide)
    def test_multi_mesh_failure_restores_other_mesh(self):
        a,_,ma=self.make_mesh(); b,_,mb=self.make_mesh(); ma.is_editmode=False; ma.vertices.append(Vert((3,0,0)))
        errors=self.m.restore_visibility([a,b],False)
        self.assertEqual(len(errors),1); self.assertFalse(mb.vertices[0].hide)
        self.bmesh.update_edit_mesh.assert_called_once()
    def test_reuses_matcap(self):
        key,tex=self.m.acquire_matcap('a'); self.m.release_matcap(key)
        key2,tex2=self.m.acquire_matcap('a'); self.assertIs(tex,tex2)
        self.images.load.assert_called_once_with('a',check_existing=False)
        self.m.release_matcap(key2); self.m.clear_matcaps(); self.images.remove.assert_called_once()
    def test_active_lease_and_switch(self):
        a,_=self.m.acquire_matcap('a'); a2,_=self.m.acquire_matcap('a'); b,_=self.m.acquire_matcap('b')
        self.m.release_matcap(a); self.images.remove.assert_not_called()
        self.m.release_matcap(a2); self.images.remove.assert_called_once()
        self.m.release_matcap(b); self.m.clear_matcaps(); self.assertEqual(self.images.remove.call_count,2)
    def test_does_not_delete_adopted_image(self):
        a,_=self.m.acquire_matcap('a'); self.m._matcaps[a][0].users=1
        self.m.release_matcap(a); self.m.clear_matcaps(); self.images.remove.assert_not_called()
    def test_failed_texture_creation_removes_image(self):
        self.gpu.texture.from_image.side_effect=RuntimeError('GPU error')
        with self.assertRaises(RuntimeError): self.m.acquire_matcap('a')
        self.images.remove.assert_called_once(); self.assertFalse(self.m._matcaps)

class ConflictTests(unittest.TestCase):
    def test_preflight(self):
        source=ast.parse(Path(__file__).with_name('__init__.py').read_text())
        f=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='check_legacy_component_conflict')
        env={'bpy':NS(context=NS(preferences=NS(addons={})),types=NS(Scene=NS()))}
        exec(compile(ast.Module(body=[f],type_ignores=[]),'__init__.py','exec'),env)
        check=env[f.name]; check()
        env['bpy'].context.preferences.addons={'bl_ext.local.fast_component_transform':object()}
        with self.assertRaisesRegex(RuntimeError,'standalone'): check()
        env['bpy'].context.preferences.addons={}; env['bpy'].types.Scene.normal_align_component_step=True
        with self.assertRaisesRegex(RuntimeError,'registration already exists'): check()

if __name__=='__main__': unittest.main()
