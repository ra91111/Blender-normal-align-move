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
        self.ctx = NS(mode='OBJECT', selected_editable_objects=[object(),object()])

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

    def test_partial_reset_keeps_undo(self):
        self.ops.rotation_clear.side_effect=RuntimeError('test')
        self.assertEqual(self.op.execute(self.ctx),{'FINISHED'})
        self.ops.scale_clear.assert_not_called()
        self.op.report.assert_called_once()

    def test_first_failure(self):
        self.ops.location_clear.side_effect=None
        self.ops.location_clear.return_value={'CANCELLED'}
        self.assertEqual(self.op.execute(self.ctx),{'CANCELLED'})
        self.ops.rotation_clear.assert_not_called()
        self.redraw.assert_not_called()

    def test_ui(self):
        layout=Mock(); col=layout.box.return_value.column.return_value
        self.draw(layout,self.ctx)
        self.assertTrue(col.enabled)
        self.assertEqual([x.args[0] for x in col.operator.call_args_list],['object.location_clear','object.rotation_clear','object.scale_clear','object.normal_align_reset_all'])
        self.assertIs(col.operator.return_value.clear_delta,False)
        self.draw(layout,NS(mode='OBJECT',selected_editable_objects=[]))
        self.assertFalse(col.enabled)

if __name__ == '__main__': unittest.main()
