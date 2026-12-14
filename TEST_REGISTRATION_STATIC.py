# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone simulations of toolbar registration; does not import Blender."""
import ast
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

source = ast.parse(Path(__file__).with_name('__init__.py').read_text())
names = {'registered_workspace_tool', 'register_workspace_tool', 'unregister_workspace_tool', 'workspace_tool_matches'}
body = [n for n in source.body if (isinstance(n, ast.FunctionDef) and n.name in names)
        or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_TOOL_LOOKUP_UNAVAILABLE' for t in n.targets))]
code = compile(ast.Module(body=body, type_ignores=[]), '__init__.py', 'exec')


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.tools = {'OBJECT': [], 'EDIT_MESH': []}
        self.calls = []
        self.panel = SimpleNamespace(_tools=self.tools, _tools_flatten=lambda items: iter(items))
        helper = SimpleNamespace(_tool_class_from_space_type=lambda space: self.panel)
        module = ModuleType('bl_ui.space_toolsystem_common')
        module.ToolSelectPanelHelper = helper
        self.modules = patch.dict(sys.modules, {'bl_ui.space_toolsystem_common': module})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.env = {'__name__': 'normal_align_test', 'bpy': SimpleNamespace(utils=SimpleNamespace(register_tool=self.register, unregister_tool=self.unregister))}
        exec(code, self.env)

    def cls(self, mode='OBJECT'):
        return type('Tool', (), dict(bl_idname='normal_align.drag_tool', bl_space_type='VIEW_3D', bl_context_mode=mode, draw_settings=staticmethod(lambda: None)))

    def definition(self, cls, owner='normal_align_test'):
        return SimpleNamespace(idname=cls.bl_idname, draw_settings=SimpleNamespace(__module__=owner))

    def register(self, cls, **kwargs):
        self.calls.append('register')
        if any(t.idname == cls.bl_idname for t in self.tools[cls.bl_context_mode]):
            return  # Simulate Blender reporting duplicate without raising.
        cls._bl_tool = self.definition(cls)
        self.tools[cls.bl_context_mode].append(cls._bl_tool)

    def unregister(self, cls):
        self.calls.append('unregister')
        self.tools[cls.bl_context_mode].remove(cls._bl_tool)

    def test_enable_disable_reenable_both_modes(self):
        for mode in self.tools:
            with self.subTest(mode=mode):
                cls = self.cls(mode)
                for _ in range(2):
                    self.env['register_workspace_tool'](cls)
                    self.assertEqual(len(self.tools[mode]), 1)
                    self.env['unregister_workspace_tool'](cls)
                    self.assertEqual(self.tools[mode], [])

    def test_private_lookup_missing(self):
        cls = self.cls()
        del self.panel._tools_flatten
        self.env['register_workspace_tool'](cls)
        self.env['unregister_workspace_tool'](cls)
        self.assertEqual(self.calls, ['register', 'unregister'])
        self.assertEqual(self.tools['OBJECT'], [])

    def test_stale_same_module(self):
        cls = self.cls()
        stale = self.definition(cls)
        self.tools['OBJECT'].append(stale)
        self.env['register_workspace_tool'](cls)
        self.assertEqual(self.calls, ['unregister', 'register'])
        self.assertIsNot(self.tools['OBJECT'][0], stale)

    def test_foreign_tool_not_removed(self):
        cls = self.cls()
        foreign = self.definition(cls, 'other_addon')
        self.tools['OBJECT'].append(foreign)
        with self.assertRaises(RuntimeError):
            self.env['register_workspace_tool'](cls)
        self.assertEqual(self.calls, [])
        self.assertIs(self.tools['OBJECT'][0], foreign)

    def test_cleanup_does_not_remove_replacement(self):
        cls = self.cls()
        self.env['register_workspace_tool'](cls)
        replacement = self.definition(cls)
        self.tools['OBJECT'][:] = [replacement]
        self.env['unregister_workspace_tool'](cls)
        self.assertIs(self.tools['OBJECT'][0], replacement)
        self.assertEqual(self.calls, ['register'])

    def test_copied_definition_is_accepted_and_removed(self):
        for mode in self.tools:
            cls = self.cls(mode)
            def register_copy(tool, **kwargs):
                tool._bl_tool = SimpleNamespace(idname=tool.bl_idname, draw_settings=tool.draw_settings)
                self.tools[mode].append(SimpleNamespace(idname=tool.bl_idname, draw_settings=tool.draw_settings))
            self.env['bpy'].utils.register_tool = register_copy
            self.env['register_workspace_tool'](cls)
            self.assertIs(cls._bl_tool, self.tools[mode][0])
            self.env['unregister_workspace_tool'](cls)
            self.assertEqual(self.tools[mode], [])

    def test_partial_registration_exception_rolls_back(self):
        cls = self.cls()
        def register_then_raise(tool, **kwargs):
            self.register(tool, **kwargs)
            raise RuntimeError('simulated partial failure')
        self.env['bpy'].utils.register_tool = register_then_raise
        with self.assertRaisesRegex(RuntimeError, 'simulated partial failure'):
            self.env['register_workspace_tool'](cls)
        self.assertEqual(self.tools['OBJECT'], [])
        self.assertEqual(self.calls, ['register', 'unregister'])

    def test_partial_registration_without_lookup_rolls_back(self):
        cls = self.cls()
        del self.panel._tools_flatten
        def register_then_raise(tool, **kwargs):
            self.register(tool, **kwargs)
            raise RuntimeError('simulated partial failure')
        self.env['bpy'].utils.register_tool = register_then_raise
        with self.assertRaisesRegex(RuntimeError, 'simulated partial failure'):
            self.env['register_workspace_tool'](cls)
        self.assertEqual(self.tools['OBJECT'], [])

    def test_foreign_entry_during_registration_not_removed(self):
        cls = self.cls()
        foreign = self.definition(cls, 'other_addon')
        def register_foreign(tool, **kwargs):
            self.tools['OBJECT'].append(foreign)
        self.env['bpy'].utils.register_tool = register_foreign
        with self.assertRaises(RuntimeError):
            self.env['register_workspace_tool'](cls)
        self.assertIs(self.tools['OBJECT'][0], foreign)
        self.assertNotIn('unregister', self.calls)

    def test_silent_registration_failure(self):
        cls = self.cls()
        self.env['bpy'].utils.register_tool = lambda *a, **k: None
        with self.assertRaises(RuntimeError):
            self.env['register_workspace_tool'](cls)


if __name__ == '__main__':
    unittest.main(verbosity=2)
