# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone tests of shared mesh commit policy; not Blender runtime tests."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

source = ast.parse(Path(__file__).with_name('affine_modifier.py').read_text())
names = {'bake_block_reason', 'bake_mesh_affine', 'last_unpinned_modifier', 'AffineDrag'}
code = compile(ast.Module(body=[n for n in source.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names], type_ignores=[]), 'affine_modifier.py', 'exec')

class SharedMeshTests(unittest.TestCase):
    def setUp(self):
        self.mesh = NS(users=2, use_fake_user=False, library=None, is_editable=True, shape_keys=None, is_editmode=False, copy=Mock(side_effect=AssertionError('shared mesh must not be copied')))
        self.mod = NS(use_pin_to_last=False)
        self.obj = NS(type='MESH', is_editable=True, data=self.mesh, modifiers=[self.mod], update_tag=Mock())
        self.other = NS(data=self.mesh)
        self.env = {'read_matrix': lambda group: None}
        exec(code, self.env)

    def test_apply_modes_never_copy_shared_data(self):
        for upstream in (True, False):
            with self.subTest(auto=upstream):
                result = self.env['bake_mesh_affine'](self.obj, self.mod, None, upstream)
                self.assertIn('shared mesh', result)
                self.assertIs(self.obj.data, self.other.data)
                self.assertEqual(self.obj.modifiers, [self.mod])
                self.mesh.copy.assert_not_called()

    def test_commit_modes(self):
        for mode in ('AUTO', 'SAFE', 'KEEP'):
            with self.subTest(mode=mode):
                drag = self.env['AffineDrag'].__new__(self.env['AffineDrag'])
                drag.obj, drag.mod, drag.closed = self.obj, self.mod, False
                drag.group, drag.old_group = NS(users=1), None
                reason = drag.finish(commit_mode=mode)
                self.assertEqual(reason is None, mode == 'KEEP')
                self.assertTrue(drag.closed)
                self.assertIs(self.obj.data, self.other.data)
                self.assertEqual(self.obj.modifiers, [self.mod])
                self.mesh.copy.assert_not_called()

    def test_single_user_is_eligible(self):
        self.mesh.users = 1
        self.assertIsNone(self.env['bake_block_reason'](self.obj, self.mod, True))
        self.assertIsNone(self.env['bake_block_reason'](self.obj, self.mod, False))

    def test_fake_user_not_duplicate(self):
        self.mesh.use_fake_user = True
        self.assertIsNone(self.env['bake_block_reason'](self.obj, self.mod, True))
        self.mesh.users = 3
        self.assertIn('shared mesh', self.env['bake_block_reason'](self.obj, self.mod, True))

    def test_upstream_and_pinned_modifiers(self):
        self.obj.modifiers.insert(0, NS(use_pin_to_last=False))
        self.obj.modifiers.append(NS(use_pin_to_last=True))
        self.assertIn('shared mesh', self.env['bake_block_reason'](self.obj, self.mod, True))
        self.assertIn('existing modifiers', self.env['bake_block_reason'](self.obj, self.mod, False))
        self.mesh.users = 1
        self.assertIsNone(self.env['bake_block_reason'](self.obj, self.mod, True))

    def test_other_safeguards(self):
        self.mesh.users = 1
        for name, value, reason in [('shape_keys', object(), 'shape keys'), ('library', object(), 'linked mesh data'), ('is_editmode', True, 'Edit Mode')]:
            with self.subTest(name=name):
                old = getattr(self.mesh, name)
                setattr(self.mesh, name, value)
                self.assertIn(reason, self.env['bake_block_reason'](self.obj, self.mod, True))
                setattr(self.mesh, name, old)

if __name__ == '__main__':
    unittest.main()
