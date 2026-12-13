# SPDX-License-Identifier: GPL-3.0-or-later
"""Small, testable helpers for display caching and conservative ray rejection."""

import math


class DisplayCache:
    """Keep only calculated display values, never use them for mesh edits."""

    def __init__(self):
        self.key = None
        self.value = None

    def get(self, key):
        try:
            return self.value if self.key == key else None
        except (ReferenceError, RuntimeError):
            # Native undo can invalidate the elements in an old display key.
            self.clear()
            return None

    def store(self, key, value):
        self.key = key
        self.value = value
        return value

    def clear(self):
        self.key = self.value = None


def conservative_bounds(corners):
    """Unknown Blender bounds (-1 in every component) cannot reject a ray."""
    points = tuple(tuple(p) for p in corners)
    if len(points) != 8 or any(len(p) != 3 for p in points):
        return None
    if all(x == -1.0 for p in points for x in p):
        return None
    if not all(math.isfinite(x) for p in points for x in p):
        return None
    low = tuple(min(p[i] for p in points) for i in range(3))
    high = tuple(max(p[i] for p in points) for i in range(3))
    return low, high


def ray_intersects_bounds(origin, direction, bounds):
    """Slab test in object-local space; unknown bounds always pass."""
    if bounds is None:
        return True
    if not all(math.isfinite(x) for x in (*origin, *direction)):
        return True
    low, high = bounds
    near, far = 0.0, math.inf
    for i in range(3):
        # Conservative padding for float32 evaluated bounds/rays.
        pad = 1e-6 * max(1.0, abs(low[i]), abs(high[i]), abs(origin[i]))
        a, b = low[i] - pad, high[i] + pad
        o, d = origin[i], direction[i]
        if d == 0.0:
            if o < a or o > b:
                return False
            continue
        t0, t1 = (a - o) / d, (b - o) / d
        near = max(near, min(t0, t1))
        far = min(far, max(t0, t1))
        if far < near:
            return False
    return True


def evaluated_ray_candidate(obj, depsgraph, cache):
    """Reuse evaluated transforms and bounds only within one cursor query."""
    key = obj.as_pointer()
    entry = cache.get(key)
    if entry is None:
        evaluated = obj.evaluated_get(depsgraph)
        matrix = evaluated.matrix_world.copy()
        inverse = matrix.inverted_safe()
        # Object bounds can be stale during Edit Mode; do not reject those.
        bounds = None
        if obj.mode != 'EDIT':
            try:
                bounds = conservative_bounds(evaluated.bound_box)
            except (ReferenceError, RuntimeError, TypeError, ValueError):
                pass
        entry = evaluated, matrix, inverse, bounds
        cache[key] = entry
    return entry


class RepeatSnapCache:
    """One opt-in snapshot for consecutive, explicitly tracked source-only edits.

    Unexpected updates, history, file load, changed selection or BMesh identity
    invalidate the snapshot. A finished operation must receive its expected
    update and a subsequent draw before the tree is eligible for another drag.
    This is not a general mesh revision API: external edits batched with the
    preview's own update cannot be distinguished reliably by Python.
    """

    def __init__(self):
        self.clear()

    def clear(self, reason='no cached tree'):
        self.key = self.bm = self.stamp = self.excluded = self.tree = self.token = None
        self.pending = False
        self.state = 'EMPTY'
        self.last_miss_reason = reason

    def store(self, key, bm, stamp, excluded, tree, token):
        if token is None or not excluded:
            return
        self.clear()
        self.key, self.bm, self.stamp = key, bm, stamp
        self.excluded = frozenset(excluded)
        self.tree, self.token = tree, token
        self.state = 'DRAG'

    def take(self, key, bm, stamp, excluded, token):
        if self.state != 'READY' or self.pending:
            if self.state != 'EMPTY':
                self.last_miss_reason = f'tree not ready ({self.state}, pending update={self.pending})'
            return None
        try:
            match = (key == self.key and bm is self.bm and bm.is_valid
                     and stamp == self.stamp and self.excluded == excluded
                     and all(v.is_valid for v in self.excluded))
        except (ReferenceError, RuntimeError):
            match = False
        if not match:
            self.clear('mesh identity, topology, or moving vertices changed')
            return None
        self.token = token
        self.state = 'DRAG'
        return self.tree

    def expect_update(self, token, key, bm):
        if self.key != key:
            return
        if token is not None and token is self.token and bm is self.bm and self.state == 'DRAG':
            self.pending = True
        else:
            self.clear('untracked source edit')

    def observe_update(self):
        if self.pending and self.state in {'DRAG', 'FINISHED'}:
            self.pending = False
        else:
            self.clear('unexpected depsgraph mesh/object update')

    def finish(self, token):
        if token is not None and token is self.token and self.state == 'DRAG':
            self.state = 'FINISHED'

    def after_draw(self):
        if self.state == 'FINISHED' and not self.pending:
            self.state = 'READY'

    def abort(self, token):
        if token is not None and token is self.token:
            self.clear('previous drag cancelled or preview restored')
