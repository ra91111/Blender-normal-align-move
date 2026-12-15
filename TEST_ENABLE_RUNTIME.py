# SPDX-License-Identifier: GPL-3.0-or-later
"""Run from a disposable factory-startup Blender session, never a production file:
blender -b --factory-startup --python-exit-code 1 --python TEST_ENABLE_RUNTIME.py

Use addon_utils.enable (not a direct register() call) to exercise Blender's
actual restricted registration context. Tests a temporary local add-on package;
it does not exercise the Extensions download UI or interactive GPU drawing.
"""
from pathlib import Path
import shutil
import sys
import tempfile
import addon_utils
import bpy

ROOT = Path(__file__).resolve().parent
NAME = 'normal_align_enable_smoke'


def run():
    with tempfile.TemporaryDirectory(prefix='normal-align-enable-') as tmp:
        pkg = Path(tmp) / NAME
        pkg.mkdir()
        for name in ('__init__.py', 'affine_modifier.py', 'component.py', 'performance.py',
                     'preview_resources.py', 'slide.py', 'blender_manifest.toml'):
            shutil.copy2(ROOT / name, pkg / name)
        shutil.copytree(ROOT / 'icons', pkg / 'icons')
        sys.path.insert(0, tmp)
        try:
            for i in range(3):
                mod = addon_utils.enable(NAME, default_set=True)
                assert mod is not None, 'Actual add-on enable failed; see Blender traceback above'
                try:
                    assert hasattr(bpy.types.Scene, 'normal_align_v178_grab')
                    assert mod.migrate_object_settings_on_load in bpy.app.handlers.load_post
                    assert bpy.app.timers.is_registered(mod.migrate_object_settings_after_enable)
                    scene = bpy.context.scene
                    marker = mod._OBJECT_SETTINGS_MIGRATED
                    if i == 0:
                        if marker in scene: del scene[marker]
                        scene.normal_align_v178_grab = 'VERTEX'
                        scene.normal_align_v112_alignment = 'WORLD'
                        scene.normal_align_v178_offset = .75
                        # Background scripts do not necessarily pump app timers.
                        # Invoke the exact callback now, outside RestrictBlend.
                        assert mod.migrate_object_settings_after_enable() is None
                        assert scene.normal_align_object_face_alignment == 'WORLD'
                        assert abs(scene.normal_align_object_face_offset - .75) < 1e-6
                        scene.normal_align_object_face_alignment = 'POSITION'
                        mod.migrate_object_settings_on_load(None)
                        assert scene.normal_align_object_face_alignment == 'POSITION'
                    print(f'PASS: Blender enable cycle {i + 1}')
                finally:
                    addon_utils.disable(NAME, default_set=True)
                assert not hasattr(bpy.types.Scene, 'normal_align_v178_grab')
                assert not bpy.app.timers.is_registered(mod.migrate_object_settings_after_enable)
                assert mod.migrate_object_settings_on_load not in bpy.app.handlers.load_post
                assert not mod._registration_cleanup
                print(f'PASS: Blender disable cycle {i + 1}; no pending migration or registered scene property')
        finally:
            sys.path.remove(tmp)


if __name__ == '__main__':
    run()
