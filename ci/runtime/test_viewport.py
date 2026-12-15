# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in graphical Blender with a disposable user profile and OpenGL display."""
import bpy,bmesh,gpu,sys,traceback,os
from mathutils import Matrix,Vector
name='bl_ext.user_default.normal_align'; na=sys.modules[name]
state={'step':0,'draws':0,'errors':[],'active':[]}

def draw():
    try:
        for p in state['active']: p.draw(bpy.context)
        state['draws']+=1
    except Exception:
        state['errors'].append(traceback.format_exc())

def tick():
    try:
        c=bpy.context; window=c.window_manager.windows[0]; area=next(a for a in window.screen.areas if a.type=='VIEW_3D');region=next(r for r in area.regions if r.type=='WINDOW'); s=state['step']; scene=window.scene
        with c.temp_override(window=window,area=area,region=region):
            if s==0:
                print('GPU:',gpu.platform.renderer_get(),flush=True)
                bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete();bpy.ops.mesh.primitive_cube_add()
                bpy.ops.wm.tool_set_by_id(name='normal_align.drag_tool'); assert c.workspace.tools.from_space_view3d_mode('OBJECT').idname=='normal_align.drag_tool'
                scene.normal_align_object_show_gizmo=True;scene.normal_align_object_combined=True;scene.normal_align_object_cage=True
                scene.normal_align_v178_grab='BOUNDS'; ob=c.object
                na.remember_object_face(ob,ob.matrix_world,Vector((0,0,1)),Vector((0,0,1)),Vector((1,0,0)),'BOUNDS')
                assert bpy.ops.object.normal_align_flip_pivot()=={'FINISHED'}
                print('PASS: actual Object Mode toolbar activation and bounding-box pivot flip',flush=True)
            elif s==1:
                bpy.ops.object.mode_set(mode='EDIT');bpy.ops.mesh.select_all(action='SELECT')
                bpy.ops.wm.tool_set_by_id(name='normal_align.edit_tool');assert c.workspace.tools.from_space_view3d_mode('EDIT_MESH').idname=='normal_align.edit_tool'
                scene.normal_align_edit_show_gizmo=True;scene.normal_align_edit_scale_cage=True;scene.normal_align_edit_preview_style='SHADED';scene.normal_align_edit_grab='BOUNDS';scene.normal_align_component_mode=False
                area.spaces.active.shading.type='SOLID';area.spaces.active.shading.light='STUDIO'
                print('PASS: actual Edit Mode toolbar activation',flush=True)
            elif s in (2,4,6,8):
                ob=c.object;bm=bmesh.from_edit_mesh(ob.data);m=ob.matrix_world.copy();snapshots=[(ob,bm,m,m.inverted(),[(v,v.co.copy()) for v in bm.verts])]
                area.spaces.active.shading.light='MATCAP' if s in (6,8) else 'STUDIO'
                if s in (2,6): p=na.EditTransformPreview(snapshots,c,shaded=True,hide_original=True);assert p.shaded and p.surface is not None
                else: p=na.component.PatchPreview(c,snapshots,shaded_override=True);assert p.surface is not None
                assert all(v.hide for v in bm.verts), 'Source not hidden'
                p.transform=Matrix.Translation(Vector((.5,.4,.3)))
                state['active']=[p];state['draws']=0;state['handler']=bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_VIEW')
            elif s in (3,5,7,9):
                p=state['active'].pop();bpy.types.SpaceView3D.draw_handler_remove(state.pop('handler'),'WINDOW')
                assert not state['errors'],state['errors'];assert state['draws']>0,'No GPU draw occurred'
                assert (p.restore_source() if s in (3,7) else p.restore())
                bm=bmesh.from_edit_mesh(c.object.data); assert all(not v.hide and v.select for v in bm.verts)
                print(f'PASS: {"regular" if s in (3,7) else "fast"} {"MatCap" if s in (7,9) else "Studio"} GPU preview draw and source restoration ({state["draws"]} draws)',flush=True)
            elif s==10:
                # Compile the slide preview shaders with a real GPU context.
                for matcap in (False,True):assert na.component.surface_shader(matcap,True)
                assert na.component.shader(True); print('PASS: slide GPU shader compilation',flush=True)
                bpy.ops.object.mode_set(mode='OBJECT');na.clear_matcaps();assert not na.preview_resources._matcaps
                print('VIEWPORT_RUNTIME_PASS',flush=True);bpy.ops.wm.quit_blender();return None
            area.tag_redraw();state['step']+=1
        return .6
    except Exception:
        traceback.print_exc(); print('VIEWPORT_RUNTIME_FAIL',flush=True);os._exit(1)
bpy.app.timers.register(tick,first_interval=2)
