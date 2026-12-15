# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared, transient preview resources. Never rewrite a mesh to restore flags."""
import bpy
import bmesh
import gpu


class VisibilityRecoveryError(RuntimeError):
    pass


class VisibilitySnapshot:
    """Keep live BMesh handles plus guarded, index-based recovery information.

    Capture only elements that will be hidden. Indices are refreshed once at
    drag start; normal confirmation uses the original references, not indices.
    """
    def __init__(self, ob, bm, flags, history, active_face):
        self.mesh = ob.data
        self.bm = bm
        self.flags = tuple(flags)
        self.history = tuple(history)
        self.active_face = active_face
        self.counts = tuple(len(seq) for seq in (bm.verts, bm.edges, bm.faces))
        for seq in (bm.verts, bm.edges, bm.faces):
            seq.index_update()
        self.rows = tuple((self.key(el), bool(selected), self.signature(el))
                          for el, selected in self.flags)
        self.history_keys = tuple(self.key(el) for el in self.history)
        self.active_key = self.key(active_face) if active_face is not None else None

    @staticmethod
    def key(el):
        domain = 0 if isinstance(el, bmesh.types.BMVert) else 1 if isinstance(el, bmesh.types.BMEdge) else 2
        return domain, el.index

    @staticmethod
    def signature(el):
        if isinstance(el, bmesh.types.BMVert):
            return tuple(el.co)
        return tuple(sorted(v.index for v in el.verts))

    def restore(self, update=True, before_update=None):
        mesh, bm = self.mesh, self.bm
        try:
            live = mesh.is_editmode and bm.is_valid and all(el.is_valid for el, _ in self.flags)
        except ReferenceError:
            live = False
        if live:
            self.restore_edit(bm, self.flags, self.history, self.active_face, update, before_update)
            return
        # A mode switch may have destroyed the old BMesh. Recover only against
        # the same datablock, matching counts and matching affected elements.
        if mesh.is_editmode:
            bm = bmesh.from_edit_mesh(mesh)
            seqs = (bm.verts, bm.edges, bm.faces)
            for seq in seqs:
                seq.index_update()
                seq.ensure_lookup_table()
            signature = self.signature
        else:
            seqs = (mesh.vertices, mesh.edges, mesh.polygons)
            def signature(el):
                return tuple(el.co) if hasattr(el, 'co') else tuple(sorted(el.vertices))
        if tuple(map(len, seqs)) != self.counts:
            raise RuntimeError('Preview recovery skipped: mesh topology changed')
        def resolve(key):
            return seqs[key[0]][key[1]]
        rows = [(resolve(key), selected, sig) for key, selected, sig in self.rows]
        if any(signature(el) != sig for el, _, sig in rows):
            raise RuntimeError('Preview recovery skipped: mesh element identity changed')
        flags = [(el, selected) for el, selected, _ in rows]
        if mesh.is_editmode:
            history = [resolve(key) for key in self.history_keys]
            active = resolve(self.active_key) if self.active_key is not None else None
            self.restore_edit(bm, flags, history, active, True, before_update)
        else:
            # RNA flag writes only: no BMesh round-trip, no topology/UV/normal changes.
            for el, _ in flags:
                el.hide = False
            for el, selected in reversed(flags):
                el.select = selected
            mesh.update()

    def restore_edit(self, bm, flags, history, active, update, before_update):
        for el, _ in flags:
            el.hide = False
        for el, selected in reversed(flags):
            el.select = selected
        bm.select_history.clear()
        for el in history:
            if el.is_valid and el.select and not el.hide:
                bm.select_history.add(el)
        bm.faces.active = active if active is not None and active.is_valid else None
        if update:
            if before_update is not None:
                before_update()
            bmesh.update_edit_mesh(self.mesh, loop_triangles=False, destructive=False)


def restore_visibility(pending, update=True, before_update=None):
    """Restore all rows even if one fails; return failures for reporting."""
    failures = []
    for snapshot in pending:
        try:
            snapshot.restore(update, before_update)
        except Exception as exc:
            failures.append(str(exc))
            print('Normal Align: preview visibility recovery:', exc)
    if failures and not update:
        # If a multi-mesh commit is aborted, publish any restored flags rather
        # than leaving them to an edit-mesh update that will no longer happen.
        for snapshot in pending:
            try:
                if snapshot.mesh.is_editmode:
                    if before_update is not None:
                        before_update()
                    bmesh.update_edit_mesh(snapshot.mesh, loop_triangles=False, destructive=False)
            except Exception as exc:
                print('Normal Align: preview recovery update:', exc)
    return failures


# One idle image at most; active previews hold a lease. Images are exclusively
# loaded by this module, never borrowed from or deleted out of user data.
_matcaps = {}


def _dispose(path):
    entry = _matcaps.pop(path, None)
    if entry is None:
        return
    image = entry[0]
    try:
        if image.users == 0 and not image.use_fake_user:
            bpy.data.images.remove(image)
    except (ReferenceError, RuntimeError):
        pass


def acquire_matcap(path):
    entry = _matcaps.get(path)
    if entry is not None:
        try:
            if not entry[0].as_pointer():
                raise ReferenceError('Image no longer valid')
        except ReferenceError:
            _matcaps.pop(path, None)
            entry = None
    if entry is None:
        image = bpy.data.images.load(path, check_existing=False)
        try:
            texture = gpu.texture.from_image(image)
            if texture is None:
                raise ValueError('MatCap GPU texture unavailable')
        except Exception:
            if image.users == 0 and not image.use_fake_user:
                bpy.data.images.remove(image)
            raise
        entry = _matcaps[path] = [image, texture, 0]
    entry[2] += 1
    for other, value in tuple(_matcaps.items()):
        if other != path and value[2] == 0:
            _dispose(other)
    return path, entry[1]


def release_matcap(path):
    if path is None or path not in _matcaps:
        return
    entry = _matcaps[path]
    entry[2] = max(0, entry[2] - 1)
    if not entry[2] and len(_matcaps) > 1:
        _dispose(path)


def clear_matcaps():
    for path in tuple(_matcaps):
        _dispose(path)
