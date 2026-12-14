# SPDX-License-Identifier: GPL-3.0-or-later
"""Static rotation-lock tests using SciPy as a mathutils stand-in.
Run with Python, NumPy and SciPy; not a Blender runtime test.
"""
import ast
import itertools
import unittest
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from scipy.spatial.transform import Rotation

class Q:
    def __init__(self, value=None):
        if isinstance(value, Q): self.r = value.r
        elif isinstance(value, Rotation): self.r = value
        elif value is None: self.r = Rotation.identity()
        else: self.r = Rotation.from_quat(np.roll(np.asarray(value), -1))
    def __matmul__(self, other): return Q(self.r * other.r)
    def normalized(self): return self
    def inverted(self): return Q(self.r.inv())
    def to_euler(self, order):
        assert order == 'XYZ'
        return E(self.r.as_euler('xyz'))

class E:
    def __init__(self, angles): self.angles = angles.copy()
    def __setitem__(self, index, value): self.angles[index] = value
    def to_quaternion(self): return Q(Rotation.from_euler('xyz', self.angles))

source = ast.parse(Path(__file__).with_name('__init__.py').read_text())
functions = [n for n in source.body if isinstance(n, ast.FunctionDef)
             and n.name in {'position_only_alignment', 'constrain_alignment_rotation'}]
env = {'Quaternion': Q}
exec(compile(ast.Module(body=functions, type_ignores=[]), '__init__.py', 'exec'), env)
filter_rotation = env['constrain_alignment_rotation']
position_only = env['position_only_alignment']

class LockTests(unittest.TestCase):
    def test_all_masks_and_master(self):
        rng = np.random.default_rng(78)
        for mask in itertools.product((False, True), repeat=3):
            for enabled in (False, True):
                for _ in range(50):
                    frame = Rotation.random(random_state=rng)
                    angles = rng.uniform(-1.3, 1.3, 3)
                    original = Q(frame * Rotation.from_euler('xyz', angles) * frame.inv())
                    state = SimpleNamespace(alignment='SURFACE', lock_rotation=enabled,
                        lock_rotation_axes=mask, rotation_lock_basis=np.roll(frame.as_quat(), 1))
                    output = filter_rotation(state, original)
                    expected_angles = np.where(mask, 0, angles) if enabled else angles
                    expected = frame * Rotation.from_euler('xyz', expected_angles) * frame.inv()
                    np.testing.assert_allclose(output.r.as_matrix(), expected.as_matrix(), atol=1e-10)
                    self.assertEqual(position_only(state), enabled and all(mask))
                    if not enabled or not any(mask): self.assertIs(output, original)
    def test_position_preset_independent(self):
        for mask in itertools.product((False, True), repeat=3):
            for enabled in (False, True):
                self.assertTrue(position_only(SimpleNamespace(alignment='POSITION', lock_rotation=enabled, lock_rotation_axes=mask)))
    def test_one_unlocked_axis(self):
        frame = Rotation.from_euler('xyz', [.4, .6, -.2])
        for axis in range(3):
            mask = tuple(i != axis for i in range(3))
            state = SimpleNamespace(lock_rotation=True, lock_rotation_axes=mask,
                                    rotation_lock_basis=np.roll(frame.as_quat(),1))
            original = Q(frame * Rotation.from_euler('xyz', [.3, .7, -.5]) * frame.inv())
            local = frame.inv() * filter_rotation(state, original).r * frame
            np.testing.assert_allclose(local.apply(np.eye(3)[axis]), np.eye(3)[axis], atol=1e-10)
    def test_existing_full_lock(self):
        state = SimpleNamespace(alignment='SURFACE', lock_rotation=True)
        self.assertTrue(position_only(state))
        np.testing.assert_allclose(filter_rotation(state, Q(Rotation.from_euler('xyz',[.2,.3,.4]))).r.as_matrix(),np.eye(3),atol=1e-10)

if __name__ == '__main__': unittest.main()
