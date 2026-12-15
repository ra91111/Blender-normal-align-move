# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated native reset dispatch and UI wiring; does not execute Blender."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

source = ast.parse(Path(__file__).with_name('__init__.py').read_text())
cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'OBJECT_OT_normal_align_reset_all')
fn = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == 'draw_object_transform_reset')

class ResetTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.ops = NS()
        for name in ('location_clear', 'rotation_clear', 'scale_clear'):
            op = Mock(side_effect=lambda *a, name=name, **kw: self.calls.append((name,a,kw)) or {'FINISHED'})
            op.poll.return_value = True
            setattr(self.ops, name, op)
        self.redraw = Mock()
        env = {'bpy': NS(types=NS(Operator=object), ops=NS(object=self.ops)), 'redraw_gizmo_viewports': self.redraw}
        exec(compile(ast.Module(body=[cls,fn],type_ignores=[]),'__init__.py','exec'),env)
        self.cls = env[cls.name]
        self.draw = env[fn.name]
        self.op = self.cls(); self.op.report = Mock()
        self.props = dict(location=(1,2,3), rotation_euler=(.1,.2,.3), rotation_quaternion=(1,0,0,0),
                          rotation_axis_angle=(.3,1,0,0), scale=(2,3,4), delta_location=(.1,.2,.3),
                          delta_rotation_euler=(.2,.3,.4), delta_rotation_quaternion=(1,0,0,0), delta_scale=(1,2,3))
        self.ctx = NS(mode='OBJECT', selected_editable_objects=[NS(rotation_mode='XYZ',**self.props),NS(rotation_mode='QUATERNION',**self.props)])

    def test_all(self):
        self.assertTrue(self.cls.poll(self.ctx))
        self.assertEqual(self.op.execute(self.ctx),{'FINISHED'})
        self.assertEqual(self.calls,[(n,('EXEC_DEFAULT',False),{'clear_delta':False}) for n in ('location_clear','rotation_clear','scale_clear')])
        self.redraw.assert_called_once_with(None,self.ctx)
        self.assertIn('UNDO',self.cls.bl_options)

    def test_poll(self):
        self.assertFalse(self.cls.poll(NS(mode='EDIT_MESH')))
        self.assertFalse(self.cls.poll(NS(mode='OBJECT',selected_editable_objects=[])))
        self.ops.scale_clear.poll.return_value=False
        self.assertFalse(self.cls.poll(self.ctx))

    def test_partial_reset_rolls_back(self):
        def clear_location(*args, **kwargs):
            for ob in self.ctx.selected_editable_objects: ob.location=(0,0,0)
            return {'FINISHED'}
        def fail_rotation(*args, **kwargs):
            self.ctx.selected_editable_objects[0].rotation_euler=(0,0,0)
            self.ctx.selected_editable_objects[1].rotation_quaternion=(0,1,0,0)
            raise RuntimeError('test')
        self.ops.location_clear.side_effect=clear_location
        self.ops.rotation_clear.side_effect=fail_rotation
        self.assertEqual(self.op.execute(self.ctx),{'CANCELLED'})
        for ob in self.ctx.selected_editable_objects:
            for prop, val in self.props.items(): self.assertEqual(getattr(ob, prop),val)
        self.ops.scale_clear.assert_not_called()
        self.op.report.assert_called_once()

    def test_first_failure(self):
        self.ops.location_clear.side_effect=None
        self.ops.location_clear.return_value={'CANCELLED'}
        self.assertEqual(self.op.execute(self.ctx),{'CANCELLED'})
        self.ops.rotation_clear.assert_not_called()

    def test_last_failure_rolls_back(self):
        def clear_location(*a, **k):
            for ob in self.ctx.selected_editable_objects: ob.location=(0,0,0)
            return {'FINISHED'}
        def clear_rotation(*a, **k):
            for ob in self.ctx.selected_editable_objects: ob.rotation_euler=(0,0,0)
            return {'FINISHED'}
        def fail_scale(*a, **k):
            self.ctx.selected_editable_objects[1].scale=(1,1,1)
            return {'CANCELLED'}
        self.ops.location_clear.side_effect=clear_location
        self.ops.rotation_clear.side_effect=clear_rotation
        self.ops.scale_clear.side_effect=fail_scale
        self.assertEqual(self.op.execute(self.ctx),{'CANCELLED'})
        for ob in self.ctx.selected_editable_objects:
            for prop, val in self.props.items(): self.assertEqual(getattr(ob, prop),val)

    def test_rollback_failure_keeps_undo(self):
        class Locked(NS):
            def __setattr__(self, name, value):
                if name=='location' and getattr(self,'blocked',False): raise RuntimeError('read only')
                super().__setattr__(name,value)
        ob=Locked(rotation_mode='XYZ',**self.props)
        self.ctx.selected_editable_objects=[ob]
        def fail(*a,**k):
            ob.location=(0,0,0); ob.blocked=True
            return {'CANCELLED'}
        self.ops.location_clear.side_effect=fail
        self.assertEqual(self.op.execute(self.ctx),{'FINISHED'})
        self.assertIn('rollback incomplete', self.op.report.call_args.args[1])

    def test_ui(self):
        layout=Mock(); col=layout.box.return_value.column.return_value
        self.draw(layout,self.ctx)
        self.assertTrue(col.enabled)
        self.assertEqual([x.args[0] for x in col.operator.call_args_list],['object.location_clear','object.rotation_clear','object.scale_clear','object.normal_align_reset_all'])
        self.assertIs(col.operator.return_value.clear_delta,False)
        self.draw(layout,NS(mode='OBJECT',selected_editable_objects=[]))
        self.assertFalse(col.enabled)

if __name__ == '__main__': unittest.main()
