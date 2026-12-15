# SPDX-License-Identifier: GPL-3.0-or-later
"""Directly invoke the center-pivot modal operator, then feed native X11 mouse/key events.
This intentionally does not assert initial workspace CLICK_DRAG dispatch.
Run in a disposable profile under Xvfb on Linux.
"""
import bpy,sys,os,traceback,math,ctypes,subprocess,re
from ctypes import c_void_p,c_int,c_uint,c_ulong,c_char_p
xlib=ctypes.CDLL("libX11.so.6"); xtst=ctypes.CDLL("libXtst.so.6")
xlib.XOpenDisplay.argtypes=[c_char_p];xlib.XOpenDisplay.restype=c_void_p
display=xlib.XOpenDisplay(None);assert display
xlib.XSetInputFocus.argtypes=[c_void_p,c_ulong,c_int,c_ulong];xlib.XFlush.argtypes=[c_void_p]
xlib.XStringToKeysym.argtypes=[c_char_p];xlib.XStringToKeysym.restype=c_ulong
xlib.XKeysymToKeycode.argtypes=[c_void_p,c_ulong];xlib.XKeysymToKeycode.restype=c_uint
xtst.XTestFakeMotionEvent.argtypes=[c_void_p,c_int,c_int,c_int,c_ulong]
xtst.XTestFakeButtonEvent.argtypes=[c_void_p,c_uint,c_int,c_ulong]
xtst.XTestFakeKeyEvent.argtypes=[c_void_p,c_uint,c_int,c_ulong]
from mathutils import Vector,Quaternion
from bpy_extras.view3d_utils import location_3d_to_region_2d
na=sys.modules['bl_ext.user_default.normal_align']; state={'s':0}
def tick():
    try:
        c=bpy.context; w=c.window_manager.windows[0]; a=next(a for a in w.screen.areas if a.type=='VIEW_3D');r=next(r for r in a.regions if r.type=='WINDOW'); s=state['s'];sc=w.scene
        with c.temp_override(window=w,area=a,region=r):
            def pixel(p):
                xy=location_3d_to_region_2d(r,c.region_data,Vector(p));return (round(xy.x+r.x),round(xy.y+r.y))
            def event(t,v,p=None,**kw):
                x,y=state['target'] if p is None else p
                xtst.XTestFakeMotionEvent(display,-1,x,w.height-y-1,0)
                if t=='LEFTMOUSE':xtst.XTestFakeButtonEvent(display,1,int(v=='PRESS'),0)
                elif t!='MOUSEMOVE':
                    key=xlib.XKeysymToKeycode(display,xlib.XStringToKeysym(('Escape' if t=='ESC' else t.lower()).encode()));xtst.XTestFakeKeyEvent(display,key,1,0);xtst.XTestFakeKeyEvent(display,key,0,0)
                xlib.XFlush(display)
            if s==0:
                ids=re.findall(r'(?m)^\s+(0x[0-9a-f]+).*\("Blender" "Blender"\)',subprocess.check_output(['xwininfo','-root','-tree'],text=True));assert ids; xlib.XSetInputFocus(display,int(ids[0],16),1,0);xlib.XFlush(display)
                bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete();bpy.ops.mesh.primitive_plane_add(size=4,location=(3,0,0));target=c.object
                bpy.ops.mesh.primitive_cube_add(size=2,location=(-3,0,1.5));ob=c.object;state['ob']=ob;state['original']=ob.matrix_world.copy()
                bpy.ops.wm.tool_set_by_id(name='normal_align.drag_tool');sc.normal_align_object_show_gizmo=False;sc.normal_align_object_direct_grab=False;sc.normal_align_object_combined=True;sc.normal_align_object_transform_only=False;sc.normal_align_v178_grab='BOUNDS';sc.normal_align_v178_mode='FACE';sc.normal_align_object_box_opposite=False;sc.normal_align_object_face_alignment='SURFACE';sc.normal_align_object_face_axis_flip=False;sc.normal_align_object_face_flip=True;sc.normal_align_object_face_offset=.1;sc.normal_align_object_lock_rotation=False;sc.tool_settings.use_snap=False
                rv=c.region_data;rv.view_rotation=Quaternion((1,0,0,0));rv.view_location=(0,0,0);rv.view_distance=14;rv.view_perspective='ORTHO';a.tag_redraw()
            elif s==1:
                state['source']=pixel((-3,.3,2.5));state['target']=pixel((3,.1,0));event('MOUSEMOVE','NOTHING',state['source'])
                print('Coordinates',state['source'],state['target'],flush=True)
            elif s==2:
                ob=state['ob'];assert na.remember_object_face(ob,ob.matrix_world,ob.matrix_world@Vector((0,0,1)),Vector((0,0,1)),Vector((1,0,0)),'BOUNDS');assert bpy.ops.object.normal_align_pick('INVOKE_DEFAULT',pivot_drag=True)=={'RUNNING_MODAL'};event('LEFTMOUSE','PRESS',state['source'])
            elif s==3:event('MOUSEMOVE','NOTHING',(state['source'][0]+20,state['source'][1]))
            elif s==4:event('MOUSEMOVE','NOTHING')
            elif s==5:
                ob=state['ob'];assert ob.location.x>1,('drag failed',tuple(ob.location)); state['pre_x']=ob.matrix_world.copy();event('X','PRESS')
            elif s==6:
                ob=state['ob'];assert (ob.matrix_world.to_quaternion().rotation_difference(state['pre_x'].to_quaternion()).angle)>1, 'X did not rotate';state['pre_z']=ob.matrix_world.copy();event('Z','PRESS')
            elif s==7:
                ob=state['ob'];angle=ob.matrix_world.to_quaternion().rotation_difference(state['pre_z'].to_quaternion()).angle;assert abs(angle-math.pi/2)<.01 or abs(angle-3*math.pi/2)<.01,angle;event('LEFTMOUSE','RELEASE')
            elif s==8:
                ob=state['ob'];assert abs(min((ob.matrix_world@Vector(p)).z for p in ob.bound_box)-.1)<.01;assert sc.normal_align_v178_grab=='BOUNDS';assert sc.normal_align_object_face_axis_flip;state['confirmed']=ob.matrix_world.copy();state['source']=pixel(ob.matrix_world.translation);state['target']=pixel((-3,0,0));event('MOUSEMOVE','NOTHING',state['source']);print('PASS: directly invoked Bounding Box modal operator, X opposite contact, Z quarter-turn, release and contact offset',flush=True)
            elif s==9:assert bpy.ops.object.normal_align_pick('INVOKE_DEFAULT',pivot_drag=True)=={'RUNNING_MODAL'};event('LEFTMOUSE','PRESS',state['source'])
            elif s==10:event('MOUSEMOVE','NOTHING',(state['source'][0]-20,state['source'][1]))
            elif s==11:event('MOUSEMOVE','NOTHING')
            elif s==12:
                assert (state['ob'].matrix_world.translation-state['confirmed'].translation).length>1;event('ESC','PRESS')
            elif s==13:
                ob=state['ob'];assert max(abs(x-y) for ra,rb in zip(ob.matrix_world,state['confirmed']) for x,y in zip(ra,rb))<1e-4;print('PASS: directly invoked modal drag cancelled by Esc; transform restored',flush=True);event('LEFTMOUSE','RELEASE')
            elif s==14:
                print('MODAL_RUNTIME_PASS',flush=True);bpy.ops.wm.quit_blender();return None
            state['s']+=1
        return .35
    except Exception:
        traceback.print_exc();print('MODAL_RUNTIME_FAIL',flush=True);os._exit(1)
bpy.app.timers.register(tick,first_interval=2)
