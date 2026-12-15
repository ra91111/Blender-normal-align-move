# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the full registration lifecycle with simulated restricted bpy.data.

This executes the real register/_register_impl/unregister bodies, but stubs
Blender class, RNA property, toolbar, draw handler and timer APIs. It does not
replace live Blender enable/install or interactive testing.
"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

source = ast.parse(Path(__file__).with_name('__init__.py').read_text())
names = {'register', '_register_impl', 'unregister', 'rollback_registration',
         'check_legacy_component_conflict', 'migrate_object_settings',
         'migrate_object_settings_on_load', 'migrate_object_settings_after_enable',
         'cancel_object_settings_migration', 'schedule_object_settings_migration'}
nodes = [n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in names]
nodes += [n for n in source.body if isinstance(n, ast.Assign) and any(
    isinstance(t, ast.Name) and t.id in {'_registration_cleanup', '_OBJECT_SETTINGS_MIGRATED'} for t in n.targets)]
code = compile(ast.Module(body=nodes, type_ignores=[]), '__init__.py', 'exec')


class RestrictedData:
    def __getattr__(self, name):
        raise AttributeError(f"'_RestrictData' object has no attribute '{name}'")


class Scene(dict):
    is_editable = True
    def is_property_set(self, name):
        return name in self.explicit_properties

    explicit_properties = frozenset('normal_align_v112_alignment' if k == 'alignment' else 'normal_align_v178_'+k
                                    for k in ('alignment','flip','pitch','yaw','twist','offset','axis_flip'))
    def __init__(self, grab='VERTEX', editable=True):
        super().__init__()
        self.is_editable = editable
        self.normal_align_v178_grab = grab
        for k, v in dict(alignment='WORLD', flip=False, pitch=.2, yaw=.4,
                         twist=.6, offset=.8, axis_flip=True).items():
            setattr(self, 'normal_align_v112_alignment' if k == 'alignment' else 'normal_align_v178_'+k, v)
            setattr(self, 'normal_align_object_face_'+k, 'SURFACE' if k == 'alignment' else None)


class Timers:
    def __init__(self): self.pending = {}
    def is_registered(self, cb): return cb in self.pending
    def register(self, cb, **kw):
        assert cb not in self.pending
        self.pending[cb] = kw
    def unregister(self, cb): del self.pending[cb]
    def run(self):
        for cb in list(self.pending):
            if cb() is None: self.pending.pop(cb, None)


class EnableTests(unittest.TestCase):
    def setUp(self):
        self.timers = Timers()
        self.registered = set()
        self.tools = set()
        self.draws = set()
        self.component_registered = False
        self.scene_type = type('SceneRNA', (), {})
        self.handlers = NS(persistent=lambda fn: fn, **{n: [] for n in (
            'depsgraph_update_post', 'undo_pre', 'undo_post', 'redo_pre', 'redo_post', 'load_pre', 'load_post')})
        def draw_add(*args):
            handle = object(); self.draws.add(handle); return handle
        self.bpy = NS(data=RestrictedData(), context=NS(preferences=NS(addons={})),
                      app=NS(timers=self.timers, handlers=self.handlers,
                             icons=NS(new_triangles_from_file=lambda _: 1, release=lambda _: None)),
                      types=NS(Scene=self.scene_type, SpaceView3D=NS(draw_handler_add=draw_add,
                          draw_handler_remove=lambda h, _: self.draws.remove(h))),
                      utils=NS(register_class=self.registered.add, unregister_class=self.registered.remove))
        def component_register():
            assert not self.component_registered
            self.component_registered = True
            self.scene_type.normal_align_component_step = True
        def component_unregister():
            self.component_registered = False
            del self.scene_type.normal_align_component_step
        noop = lambda *a, **k: None
        self.env = dict(bpy=self.bpy, component=NS(register=component_register, unregister=component_unregister),
            classes=(object(), object()), slide=NS(MODES=[]), NORMALALIGN_Preferences=NS(bl_idname='normal_align'),
            VIEW3D_WST_normal_align=type('ObjectTool', (), {'bl_icon':'icon'}),
            VIEW3D_WST_normal_align_edit=type('EditTool', (), {}),
            register_workspace_tool=self.tools.add, unregister_workspace_tool=self.tools.remove,
            set_sidebar_visible=noop, cleanup_active_previews=noop)
        for n in ('EnumProperty','BoolProperty','IntProperty','FloatProperty','BoolVectorProperty'):
            self.env[n] = lambda **kw: object()
        for n in ('EDIT_GIZMO_ORIENTATION_ITEMS','EDIT_ALIGNMENT_ITEMS','GRAB_ITEMS','TARGET_ITEMS','UP_AXIS_ITEMS','WORLD_AXIS_ITEMS','AXIS_ITEMS'):
            self.env[n] = []
        for n in ('redraw_edit_orientation','redraw_gizmo_viewports','draw_box_hover','clear_box_hover','draw_edit_preview',
                  'invalidate_display_on_edit','profile_history_pre','profile_history_post','invalidate_display_on_history','invalidate_repeat_on_load'):
            self.env[n] = noop
        for n in ('_preview_surface_shaders','_idle_profile','_post_commit_timing','_repeat_snap','_object_cage_projection_cache'):
            self.env[n] = {}
        exec(code, self.env)

    def assert_clean(self):
        self.assertFalse(self.timers.pending)
        self.assertFalse(self.tools)
        self.assertFalse(self.draws)
        self.assertFalse(self.registered)
        self.assertFalse(self.component_registered)
        self.assertFalse(self.env['_registration_cleanup'])
        self.assertFalse(any(n.startswith('normal_align_') for n in vars(self.scene_type)))
        self.assertFalse(any(getattr(self.handlers,n) for n in vars(self.handlers) if n != 'persistent'))

    def test_enable_disable_reenable_under_restricted_data(self):
        for _ in range(3):
            self.env['register']()
            self.env['register']() # idempotent while enabled
            self.assertEqual(len(self.timers.pending),1)
            self.assertEqual(len(self.tools),2)
            self.assertEqual(len(self.handlers.load_post),1)
            self.env['unregister']()
            self.assert_clean()

    def test_migration_runs_after_data_available_and_only_once(self):
        self.env['register']()
        scene, face, linked = Scene(), Scene('FACE'), Scene(editable=False)
        self.bpy.data = NS(scenes=[scene, face, linked])
        self.assertEqual(scene.normal_align_object_face_alignment,'SURFACE')
        self.timers.run()
        self.assertFalse(self.timers.pending)
        self.assertEqual(scene.normal_align_object_face_alignment,'WORLD')
        self.assertEqual(scene.normal_align_object_face_offset,.8)
        self.assertEqual(face.normal_align_object_face_alignment,'SURFACE')
        self.assertFalse(linked)
        scene.normal_align_object_face_alignment = 'POSITION'
        self.handlers.load_post[0](None)
        self.assertEqual(scene.normal_align_object_face_alignment,'POSITION')
        self.env['unregister'](); self.assert_clean()

    def test_migration_preserves_defaults_and_explicit_shared_settings(self):
        fresh, existing = Scene(), Scene()
        fresh.explicit_properties = frozenset()
        fresh.normal_align_object_face_alignment = 'PIVOT'
        fresh.normal_align_object_face_axis_flip = True
        existing.explicit_properties = existing.explicit_properties | {'normal_align_object_face_alignment'}
        existing.normal_align_object_face_alignment = 'LOCAL'
        for scene in (fresh, existing):
            self.env['migrate_object_settings'](scene)
        self.assertEqual(fresh.normal_align_object_face_alignment, 'PIVOT')
        self.assertTrue(fresh.normal_align_object_face_axis_flip)
        self.assertEqual(existing.normal_align_object_face_alignment, 'LOCAL')
        self.assertEqual(existing.normal_align_object_face_offset, .8)

    def test_load_post_restricted_data_is_harmless(self):
        self.env['register']()
        self.handlers.load_post[0](None)
        self.env['unregister'](); self.assert_clean()

    def test_pending_timer_is_nonpersistent(self):
        self.env['register']()
        self.assertEqual(next(iter(self.timers.pending.values())),dict(first_interval=0.0,persistent=False))
        self.env['unregister'](); self.assert_clean()

    def test_rollback_cancels_partially_registered_timer(self):
        register = self.timers.register
        def fail(cb, **kw):
            register(cb, **kw)
            raise RuntimeError('simulated timer failure')
        self.timers.register = fail
        with self.assertRaisesRegex(RuntimeError,'simulated timer failure'):
            self.env['register']()
        self.assert_clean()

    def test_failing_scene_does_not_skip_other_scenes(self):
        self.env['register']()
        invalid, valid = Scene(), Scene()
        del invalid.normal_align_v178_offset
        self.bpy.data = NS(scenes=[invalid,valid])
        self.timers.run()
        self.assertFalse(invalid.get('_normal_align_shared_object_settings_v1',False))
        self.assertEqual(valid.normal_align_object_face_alignment,'WORLD')
        self.env['unregister'](); self.assert_clean()


if __name__ == '__main__': unittest.main()
