"""Exercise the installed extension in a real Blender process, not direct register()."""
import os
import sys
import tomllib
from pathlib import Path
import bpy

name = 'bl_ext.user_default.normal_align'
assert name in bpy.context.preferences.addons, 'Extension did not enable'
mod = sys.modules[name]
manifest = tomllib.loads(Path(mod.__file__).with_name('blender_manifest.toml').read_text())
assert manifest['version'] == os.environ['EXPECTED_VERSION'], manifest['version']
assert hasattr(bpy.types.Scene, 'normal_align_v178_grab')
scene = bpy.context.scene
stage = os.environ.get('NA_STAGE', 'check')
if stage == 'save-old':
    scene.normal_align_v178_grab = 'VERTEX'
    scene.normal_align_v112_alignment = 'WORLD'
    scene.normal_align_v178_offset = .75
    bpy.ops.wm.save_as_mainfile(filepath=os.environ['NA_UPGRADE_FILE'])
elif stage == 'upgrade':
    assert scene.normal_align_v178_grab == 'VERTEX'
    mod.migrate_object_settings_after_enable()
    assert scene.normal_align_object_face_alignment == 'WORLD'
    assert abs(scene.normal_align_object_face_offset - .75) < 1e-6
print(f"PASS: {stage}; installed Normal Align {manifest['version']}")
