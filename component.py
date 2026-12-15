# SPDX-License-Identifier: GPL-3.0-or-later
"""Deferred, selection-only mesh transforms for dense Edit Mode meshes."""
import math
import heapq
import itertools
from time import perf_counter
from types import SimpleNamespace
from mathutils.kdtree import KDTree
import bpy
import bmesh
import gpu
from mathutils import Vector, Matrix, Quaternion
from mathutils.geometry import tessellate_polygon
from bpy_extras import view3d_utils as vu
from gpu_extras.batch import batch_for_shader
from bpy.props import EnumProperty, FloatVectorProperty, BoolProperty, BoolVectorProperty, IntProperty, FloatProperty, StringProperty

from .performance import evaluated_ray_candidate, ray_intersects_bounds
from .preview_resources import VisibilitySnapshot, restore_visibility, acquire_matcap, release_matcap
from . import EDIT_ALIGNMENT_ITEMS, AXIS_ITEMS as ALIGN_AXIS_ITEMS, UP_AXIS_ITEMS, WORLD_AXIS_ITEMS

VERSION = '2.0.88'
_active = {}
_shader = None
_slide_shader = None
_surface_shaders = {}
_handler = None
AXES = ('X','Y','Z','XY','XZ','YZ','FREE','XYZ')
AXIS_ITEMS = [(x,x if x!='FREE' else 'View','Move along '+x) for x in AXES]


def element_vertices(e):
    if isinstance(e,bmesh.types.BMVert): return (e,)
    return tuple(e.verts)


def selected_vertices(ob,bm,cache=None):
    from . import visible_selected_vertices
    return visible_selected_vertices(ob,bm,cache)


def selection(c,cache=None):
    out=[]
    for ob in c.objects_in_mode_unique_data:
        if ob.type!='MESH' or not ob.data.total_vert_sel: continue
        bm=bmesh.from_edit_mesh(ob.data)
        verts=selected_vertices(ob,bm,cache)
        if verts: out.append((ob,bm,verts))
    return out


def pivot(c,selected):
    if not selected: return None
    mode=c.scene.tool_settings.transform_pivot_point
    if mode=='CURSOR': return c.scene.cursor.location.copy()
    if mode=='ACTIVE_ELEMENT':
        for ob,bm,vs in selected:
            if ob!=c.active_object: continue
            e=bm.select_history.active
            if e is None or not e.select or e.hide: e=bm.faces.active
            if e is not None and e.is_valid and e.select and not e.hide:
                ev=element_vertices(e)
                return ob.matrix_world @ (sum((v.co for v in ev),Vector((0,0,0)))/len(ev))
    if mode=='BOUNDING_BOX_CENTER':
        lo=[float('inf')]*3; hi=[-float('inf')]*3
        for ob,bm,vs in selected:
            for v in vs:
                p=ob.matrix_world @ v.co
                for i in range(3): lo[i]=min(lo[i],p[i]); hi[i]=max(hi[i],p[i])
        return (Vector(lo)+Vector(hi))*.5
    return sum((ob.matrix_world@v.co for ob,bm,vs in selected for v in vs),Vector((0,0,0)))/sum(len(vs) for _,_,vs in selected)


def orientation(c,cache=None):
    from . import edit_gizmo_rotation
    return edit_gizmo_rotation(c,cache)


def key(c): return (c.area.as_pointer(),c.region.as_pointer())


def shader(slide=False):
    global _shader, _slide_shader
    cached = _slide_shader if slide else _shader
    if cached is None:
        iface=gpu.types.GPUStageInterfaceInfo('na_component_slide_interface' if slide else 'na_component_interface')
        iface.smooth('VEC3','worldPos')
        info=gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4','mvp'); info.push_constant('VEC3','lightDir')
        info.typedef_source('struct TransformData { mat4 transform; vec4 pivotAngle; vec4 axisRotation; };')
        info.uniform_buf(0,'TransformData','transformData'); info.push_constant('VEC4','baseColor'); info.push_constant('INT','shaded')
        info.vertex_in(0,'VEC3','position'); info.vertex_in(1,'FLOAT','weight')
        if slide:
            info.vertex_in(2,'VEC3','slidePositive'); info.vertex_in(3,'VEC3','slideNegative')
        info.vertex_out(iface); info.fragment_out(0,'VEC4','fragColor')
        vertex_source = '''void main(){ vec4 original=vec4(position,1.0); vec4 p=mix(original,transformData.transform*original,weight); if(transformData.axisRotation.w>0.5){vec3 a=transformData.axisRotation.xyz; vec3 v=position-transformData.pivotAngle.xyz; float t=transformData.pivotAngle.w*weight; p=vec4(transformData.pivotAngle.xyz+v*cos(t)+cross(a,v)*sin(t)+a*dot(a,v)*(1.0-cos(t)),1.0);} gl_Position=mvp*p; worldPos=p.xyz; }'''
        if slide:
            vertex_source = vertex_source.replace('gl_Position=mvp*p;', 'float f=transformData.pivotAngle.w; p.xyz+=(f>=0.0?slidePositive:slideNegative)*abs(f); gl_Position=mvp*p;')
        info.vertex_source(vertex_source)
        info.fragment_source('''void main(){ float light=1.0; if(shaded!=0){vec3 n=cross(dFdx(worldPos),dFdy(worldPos)); float len=length(n); if(len>1e-10){n/=len; light=0.42+0.58*abs(dot(n,normalize(lightDir))); }} fragColor=vec4(baseColor.rgb*light,baseColor.a); }''')
        cached=gpu.shader.create_from_info(info)
        if slide: _slide_shader=cached
        else: _shader=cached
    return cached


def viewport_material(shading, ob, face):
    from . import preview_viewport_material
    return preview_viewport_material(shading, ob, face)


def surface_shader(matcap=False, slide=False):
    shader_key=(matcap,slide)
    if shader_key in _surface_shaders: return _surface_shaders[shader_key]
    iface=gpu.types.GPUStageInterfaceInfo('na_component_surface_iface_'+str(int(matcap))+str(int(slide)))
    for name in ('pNow','pRest','nSmooth','nFace','faceColor'): iface.smooth('VEC3',name)
    iface.flat('VEC4','surfaceParams')
    info=gpu.types.GPUShaderCreateInfo()
    info.push_constant('MAT4','mvp')
    info.typedef_source('struct PreviewData { mat4 transform; mat4 view; vec4 ambient; vec4 options; vec4 dirs[4]; vec4 diffuse[4]; vec4 specular[4]; vec4 pivotAngle; vec4 axisRotation; };')
    info.uniform_buf(0,'PreviewData','previewData')
    for i,(typ,name) in enumerate((('VEC3','position'),('FLOAT','weight'),('VEC3','normal'),('VEC3','faceNormal'),('VEC3','color'),('VEC4','params'))): info.vertex_in(i,typ,name)
    if slide:
        info.vertex_in(6,'VEC3','slidePositive'); info.vertex_in(7,'VEC3','slideNegative')
    if matcap: info.sampler(0,'FLOAT_2D','matcapImage')
    info.vertex_out(iface); info.fragment_out(0,'VEC4','fragColor')
    vertex_source = '''
    void main(){
      vec4 p=mix(vec4(position,1.0),previewData.transform*vec4(position,1.0),weight);
      if(previewData.axisRotation.w>0.5){vec3 a=previewData.axisRotation.xyz; vec3 v=position-previewData.pivotAngle.xyz; float t=previewData.pivotAngle.w*weight; p=vec4(previewData.pivotAngle.xyz+v*cos(t)+cross(a,v)*sin(t)+a*dot(a,v)*(1.0-cos(t)),1.0);}
      pNow=p.xyz; pRest=position; nSmooth=normal; nFace=faceNormal;
      if(params.z>0.5){ mat3 nm=transpose(inverse(mat3(previewData.transform))); nSmooth=nm*normal; nFace=nm*faceNormal; }
      faceColor=color; surfaceParams=params; gl_Position=mvp*p;
    }'''
    if slide:
        vertex_source = vertex_source.replace('pNow=p.xyz;', 'float f=previewData.pivotAngle.w; p.xyz+=(f>=0.0?slidePositive:slideNegative)*abs(f); pNow=p.xyz;')
    info.vertex_source(vertex_source)
    common='''
    vec3 safe_normal(vec3 v,vec3 fallback){float m=dot(v,v);return m>1e-20?v*inversesqrt(m):fallback;}
    vec3 surface_normal(){
      vec3 n=safe_normal(nSmooth,vec3(0,0,1));
      if(surfaceParams.z<0.5){
        vec3 ref=safe_normal(nFace,n);
        vec3 a=safe_normal(cross(dFdx(pRest),dFdy(pRest)),ref);
        vec3 b=safe_normal(cross(dFdx(pNow),dFdy(pNow)),a);
        if(dot(a,ref)<0.0){a=-a;b=-b;}
        vec3 k=cross(a,b); float d=clamp(dot(a,b),-1.0,1.0);
        if(d> -0.9999) n=n+cross(k,n)+cross(k,cross(k,n))/max(1.0+d,0.0001);
        else n=b;
      }
      return safe_normal(mat3(previewData.view)*n,vec3(0,0,1));
    }
    float wrap_diff(float x,float w){return clamp((x+w)/((1.0+w)*(1.0+w)),0.0,1.0);}
    '''
    # Output is linear Rec.709 in the viewport overlay framebuffer.
    if matcap:
        body='''
        vec3 N=surface_normal(); vec3 I=previewData.options.y>0.5?safe_normal(-(previewData.view*vec4(pNow,1.0)).xyz,vec3(0,0,1)):vec3(0,0,1);
        if(dot(N,I)<0.0) N=-N;
        vec3 X=safe_normal(vec3(I.z,0,-I.x),vec3(1,0,0)); vec3 Y=cross(I,X);
        vec2 uv=vec2(dot(N,X),dot(N,Y))*0.495+0.5;
        if(previewData.options.z>0.5) uv.x=1.0-uv.x;
        vec3 lit=texture(matcapImage,clamp(uv,vec2(0),vec2(1))).rgb*faceColor;
        '''
    else:
        body='''
        vec3 N=surface_normal(); vec3 I=previewData.options.y>0.5?safe_normal(-(previewData.view*vec4(pNow,1.0)).xyz,vec3(0,0,1)):vec3(0,0,1);
        if(dot(N,I)<0.0) N=-N;
        vec3 lit=faceColor;
        if(previewData.ambient.w>0.5){
          float rough=clamp(surfaceParams.x,0.0,1.0), metal=clamp(surfaceParams.y,0.0,1.0);
          bool spec=previewData.options.x>0.5;
          vec3 diffuseBase=spec?faceColor*(1.0-metal):faceColor;
          vec3 specBase=spec?mix(vec3(0.05),faceColor,metal):vec3(0.0);
          vec3 dl=previewData.ambient.rgb, sl=previewData.ambient.rgb;
          for(int i=0;i<4;i++){
            vec3 L=previewData.dirs[i].xyz;
            float w=clamp(previewData.diffuse[i].w,0.0,1.0);
            float NL=dot(N,L);
            dl+=previewData.diffuse[i].rgb*wrap_diff(NL,w);
            if(spec){
              vec3 H=safe_normal(L+I,N);
              float exponent=exp2(1.0+10.0*(1.0-rough)*(1.0-w));
              float shine=pow(max(dot(H,N),0.0),exponent)*max(NL,0.0)*(1.0+exponent*0.125);
              float env=wrap_diff(dot(L,-reflect(I,N)),mix(w,1.0,rough));
              sl+=previewData.specular[i].rgb*mix(shine,env,w*w);
            }
          }
          if(spec) specBase=mix(specBase,vec3(1.0),exp2(-8.35*max(dot(N,I),0.0))*(1.0-rough));
          lit=dl*diffuseBase*(1.0-dot(specBase,vec3(0.333333)))+sl*specBase;
        }
        '''
    info.fragment_source(common+'void main(){'+body+'fragColor=vec4(max(lit,vec3(0)),surfaceParams.w);}')
    sh=gpu.shader.create_from_info(info); _surface_shaders[shader_key]=sh; return sh


def viewport_lights(c):
    from . import preview_viewport_lights
    return preview_viewport_lights(c)


def surface_buffer_data(c, transform, lights, rotation_data=(0.,0.,0.,0.,0.,0.,1.,0.)):
    ambient,dirs,diffuse,specular=lights
    sh=c.space_data.shading
    options=(float(sh.type in {'MATERIAL','RENDERED'} or sh.show_specular_highlight),float(c.region_data.is_perspective),float(getattr(sh,'show_matcap_flip',getattr(sh,'use_matcap_flip',False))),0.)
    return [float(m[i][j]) for m in (transform,c.region_data.view_matrix) for j in range(4) for i in range(4)]+list(ambient)+list(options)+[float(x) for group in (dirs,diffuse,specular) for v in group for x in v]+list(rotation_data)


class PatchPreview:
    def __init__(self,c,snapshots,weights=None,shaded_override=None,slide_rails=None):
        self.weights=weights or {}; self.rotation_data=(0.,0.,0.,0.,0.,0.,1.,0.)
        self.transform=Matrix.Identity(4); self.failed=False; self.hidden=[]
        self.regions={}
        self.shader=shader(slide_rails is not None); self.batches=[]; self.surface=None; self.matcap_key=None; self.matcap_texture=None
        self.transform_buffer=gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT',24,[float(i==j) for j in range(4) for i in range(4)]+list(self.rotation_data)))
        facepos=[]; faceweights=[]; facenormals=[]; faceflat=[]; facecolors=[]; faceparams=[]; edgepos=[]; edgeweights=[]; points=[]; pointweights=[]; plans=[]
        face_rails=[]; edge_rails=[]; point_rails=[]
        shading=c.space_data.shading; shaded=(c.scene.normal_align_edit_preview_style!='WIRE') if shaded_override is None else shaded_override
        from . import hide_source_for_preview, preview_is_matcap, preview_world_corner_normal
        hide_source=shaded and hide_source_for_preview(c)
        is_matcap=preview_is_matcap(shading)
        for ob,bm,mat,inv,items in snapshots:
            moved={v for v,co in items}
            wmap=self.weights.get(ob.data.as_pointer(),{})
            def weight(v): return wmap.get(v,1.0 if v in moved else 0.0)
            rails = slide_rails.get(ob.data.as_pointer(),{}) if slide_rails is not None else {}
            def rail(v): return rails.get(v,((0.,0.,0.),(0.,0.,0.)))
            all_faces={f for v in moved for f in v.link_faces}
            faces={f for f in all_faces if not f.hide}
            affected=moved | {v for f in all_faces for v in f.verts}
            self.regions[ob.as_pointer()]=(all_faces, affected,
                all(all(v in moved for v in f.verts) for f in all_faces))
            edges={e for v in moved for e in v.link_edges if not e.hide}
            # Include stationary boundary edges to make the deformation readable.
            edges.update(e for f in faces for e in f.edges if not e.hide)
            if len(faces)>100000 or len(edges)>250000: raise ValueError('Preview patch too large')
            coords={}
            def world(v):
                if v not in coords: coords[v]=tuple(mat@v.co)
                return coords[v]
            normal_matrix=inv.to_3x3().transposed(); normal_cache={}; world_normal_cache={}; material_cache={}
            for f in faces if shaded else ():
                vs=list(f.verts)
                mi=f.material_index
                if mi not in material_cache: material_cache[mi]=((1.,1.,1.),.4,0.) if is_matcap else viewport_material(shading,ob,f)
                color,rough,metal=material_cache[mi]
                fn=tuple((normal_matrix@f.normal).normalized())
                corner_normals={v:preview_world_corner_normal(f,v,normal_matrix,normal_cache,world_normal_cache,fn) for v in vs}
                whole=float(slide_rails is None and all(weight(v)>=1.0 for v in vs))
                params=(rough,metal,whole,1.0)
                if len(vs)==3:
                    tris=[(0,1,2)]; lookup=None
                else:
                    local=[v.co.copy() for v in vs]
                    lookup={tuple(co):v for co,v in zip(local,vs)}
                    tris=tessellate_polygon([local])
                if len(vs)>=3 and not tris: raise ValueError('Unable to tessellate preview face')
                for tri in tris:
                    for p in tri:
                        v=vs[p] if isinstance(p,int) else lookup[tuple(p)]
                        facepos.append(world(v)); faceweights.append(weight(v))
                        if slide_rails is not None: face_rails.append(rail(v))
                        facenormals.append(corner_normals[v])
                        faceflat.append(fn); facecolors.append(color); faceparams.append(params)
            for e in edges:
                for v in e.verts:
                    edgepos.append(world(v)); edgeweights.append(weight(v))
                    if slide_rails is not None: edge_rails.append(rail(v))
            for v in moved:
                if v.select:
                    points.append(world(v)); pointweights.append(weight(v))
                    if slide_rails is not None: point_rails.append(rail(v))
            # Hide only the replaced patch. Keep stationary boundary edges
            # visible if they are shared with an unaffected visible face.
            if hide_source:
                hide_edges={e for e in edges if any(v in moved for v in e.verts) or all(f.hide or f in faces for f in e.link_faces)}
                flags=[(el,bool(el.select)) for el in (*faces,*hide_edges,*moved) if not el.hide]
                plans.append((ob,bm,flags,list(bm.select_history),bm.faces.active))
        def attributes(data, pairs):
            if slide_rails is not None:
                data['slidePositive']=[a for a,b in pairs]
                data['slideNegative']=[b for a,b in pairs]
            return data
        if edgepos:
            self.batches.append((batch_for_shader(self.shader,'LINES',attributes({'position':edgepos,'weight':edgeweights},edge_rails)),(1.0,.48,.08,1.0),0))
        if points:
            self.batches.append((batch_for_shader(self.shader,'POINTS',attributes({'position':points,'weight':pointweights},point_rails)),(1.0,.62,.15,1.0),0))
        if shaded and facepos:
            try:
                face_shader=surface_shader(is_matcap,slide_rails is not None)
                self.lights=viewport_lights(c)
                if is_matcap:
                    light=getattr(shading,'selected_studio_light',None)
                    if light is None: light=c.preferences.studio_lights.get(shading.studio_light)
                    if light is None or not light.path: raise ValueError('MatCap image unavailable')
                    self.matcap_key,self.matcap_texture=acquire_matcap(light.path)
                self.surface=(face_shader,batch_for_shader(face_shader,'TRIS',attributes({'position':facepos,'weight':faceweights,'normal':facenormals,'faceNormal':faceflat,'color':facecolors,'params':faceparams},face_rails)))
                data=surface_buffer_data(c,self.transform,self.lights,self.rotation_data)
                self.surface_buffer=gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT',len(data),data))
            except Exception:
                self.release_matcap()
                raise
        self.hide_enabled=hide_source
        if self.hide_enabled:
            from . import drag_timing
            hide_started=perf_counter()
            try:
                for ob,bm,flags,history,active_face in plans:
                    self.hidden.append(VisibilitySnapshot(ob,bm,flags,history,active_face))
                    for el,was_selected in flags:
                        if was_selected: el.select=False
                        el.hide=True
                    bm.select_history.validate()
                    if bm.faces.active is not None and bm.faces.active.hide: bm.faces.active=None
                    update_started=perf_counter()
                    bmesh.update_edit_mesh(ob.data,loop_triangles=False,destructive=False)
                    drag_timing('component source hide mesh update',update_started)
                drag_timing('component source hide total',hide_started)
            except Exception:
                if not self.restore(True):
                    from .preview_resources import VisibilityRecoveryError
                    raise VisibilityRecoveryError('Source visibility recovery failed; transform cancelled')
                raise
    def release_matcap(self):
        self.matcap_texture=None
        key,self.matcap_key=self.matcap_key,None
        release_matcap(key)
    def restore(self,update=True):
        self.release_matcap()
        pending,self.hidden=self.hidden,[]
        failures=restore_visibility(pending,update)
        if failures: self.failed=True
        return not failures
    def draw(self,c):
        old_depth=gpu.state.depth_test_get(); old_mask=gpu.state.depth_mask_get(); old_blend=gpu.state.blend_get()
        try:
            gpu.state.depth_test_set('LESS_EQUAL' if self.surface is not None or self.hide_enabled else 'NONE'); gpu.state.depth_mask_set(False); gpu.state.blend_set('ALPHA')
            if self.surface is not None:
                face_shader,batch=self.surface
                gpu.state.depth_mask_set(self.hide_enabled)
                face_shader.bind(); face_shader.uniform_float('mvp',c.region_data.perspective_matrix)
                data=surface_buffer_data(c,self.transform,self.lights,self.rotation_data)
                self.surface_buffer.update(gpu.types.Buffer('FLOAT',len(data),data)); face_shader.uniform_block('previewData',self.surface_buffer)
                if self.matcap_texture is not None: face_shader.uniform_sampler('matcapImage',self.matcap_texture)
                batch.draw(face_shader)
            self.shader.bind(); self.shader.uniform_float('mvp',c.region_data.perspective_matrix)
            self.shader.uniform_float('lightDir',c.region_data.view_rotation@Vector((-.4,.6,1.0))); self.transform_buffer.update(gpu.types.Buffer('FLOAT',24,[self.transform[i][j] for j in range(4) for i in range(4)]+list(self.rotation_data))); self.shader.uniform_block('transformData',self.transform_buffer)
            for batch,color,shaded in self.batches:
                gpu.state.depth_mask_set(bool(shaded and self.hide_enabled)); self.shader.uniform_float('baseColor',color); self.shader.uniform_int('shaded',shaded); batch.draw(self.shader)
        finally:
            gpu.state.blend_set(old_blend); gpu.state.depth_mask_set(old_mask); gpu.state.depth_test_set(old_depth)


def draw_preview():
    c=bpy.context
    if c.mode!='EDIT_MESH' or not c.area or not c.region or not c.region_data: return
    owner=_active.get(key(c))
    if owner is None or owner.preview is None or owner.preview.failed: return
    try:
        owner.preview.draw(c); owner.draw_radius(c)
        started=getattr(owner.preview,'_first_draw_started',None)
        if started is not None:
            owner.preview._first_draw_started=None
            from . import drag_timing
            drag_timing('component preview init to first draw',started)
            drag_timing('component preview ready to first draw',owner.preview._ready_draw_started)
    except Exception as exc:
        owner.preview.failed=True
        print('Fast Component Transform preview:',exc)


def quantize(v,step): return math.copysign(math.floor(abs(v)/step+.5)*step,v)


def axis_parameter(axis,pivot,origin,direction):
    dot=axis.dot(direction); denom=1-dot*dot
    if denom<.025: return None
    rel=origin-pivot
    return (rel.dot(axis)-dot*rel.dot(direction))/denom


def plane_hit(pivot,normal,origin,direction):
    den=normal.dot(direction)
    if abs(den)<.08: return None
    return origin+direction*(normal.dot(pivot-origin)/den)


FALLOFFS={'SMOOTH','SPHERE','ROOT','SHARP','LINEAR','CONSTANT','INVERSE_SQUARE'}
GEOMETRY_MODES={'VERTEX','EDGE','EDGE_MIDPOINT','FACE','FACE_CENTER'}

def falloff_weight(distance,radius,mode):
    if distance>=radius: return 0.0
    x=max(0.,min(1.,1.-distance/radius))
    if mode=='SMOOTH': return x*x*(3.-2.*x)
    if mode=='SPHERE': return math.sqrt(max(0.,2.*x-x*x))
    if mode=='ROOT': return math.sqrt(x)
    if mode=='SHARP': return x*x
    if mode=='INVERSE_SQUARE': return x*(2.-x)
    if mode=='CONSTANT': return 1.
    return x


def soft_snapshots(selected,radius,mode,connected,projected,view_axis):
    # Only connected mode traverses topology, and stops at the radius.
    # Euclidean mode scans once per radius change; never on mouse movement.
    out=[]; weights={}; serial=itertools.count()
    for ob,bm,vs in selected:
        mat=ob.matrix_world.copy(); inv=mat.inverted(); seeds=set(vs)
        world=lambda v: mat@v.co
        distances={v:0. for v in vs}
        if connected:
            queue=[(0.,next(serial),v) for v in vs]; heapq.heapify(queue)
            while queue:
                d,_,v=heapq.heappop(queue)
                if d!=distances[v]: continue
                for edge in v.link_edges:
                    if edge.hide: continue
                    w=edge.other_vert(v)
                    if w.hide: continue
                    nd=d+(mat.to_3x3()@(w.co-v.co)).length
                    if nd<radius and nd<distances.get(w,float('inf')):
                        distances[w]=nd; heapq.heappush(queue,(nd,next(serial),w))
                        if len(distances)>50000: raise ValueError('Soft selection exceeds 50,000 affected vertices')
        else:
            def project(p): return p-view_axis*p.dot(view_axis) if projected else p
            tree=KDTree(len(vs))
            for i,v in enumerate(vs): tree.insert(project(world(v)),i)
            tree.balance()
            for v in bm.verts:
                if v.hide or v in seeds: continue
                _,_,d=tree.find(project(world(v)))
                if d<radius: distances[v]=d
                if len(distances)>50000: raise ValueError('Soft selection exceeds 50,000 affected vertices')
        wmap={v:1. if v in seeds else falloff_weight(d,radius,mode) for v,d in distances.items()}
        wmap={v:w for v,w in wmap.items() if w>0.}
        if len(wmap)>50000: raise ValueError('Soft selection exceeds 50,000 affected vertices')
        weights[ob.data.as_pointer()]=wmap
        out.append((ob,bm,mat,inv,[(v,v.co.copy()) for v in wmap]))
    if sum(len(items) for _,_,_,_,items in out)>50000: raise ValueError('Soft selection exceeds 50,000 affected vertices')
    return out,weights


def snap_modes(ts):
    modes = set(getattr(ts,'snap_elements_base',getattr(ts,'snap_elements',())))
    if getattr(ts.id_data,'normal_align_snap_face_center',False): modes.add('FACE_CENTER')
    return modes


def step_enabled(scene, operation, ctrl=False, cage=False):
    # Dedicated Step is independent of the native magnet and affect flags.
    # Ctrl temporarily disables it; Shift chooses fine increments.
    if scene.normal_align_component_step:
        return not ctrl
    ts=scene.tool_settings
    if scene.normal_align_transform_only: return bool(ctrl)
    modes=snap_modes(ts)
    affect=getattr(ts,{'MOVE':'use_snap_translate','ROTATE':'use_snap_rotate','SCALE':'use_snap_scale'}[operation],True)
    if affect and modes&{'INCREMENT','GRID'} and bool(ts.use_snap)!=bool(ctrl):
        return True
    # Geometry snap is reserved for its supported transforms. Ctrl still
    # provides ordinary increments when geometry snapping is not applicable.
    return bool(ctrl and not ts.use_snap and (not affect or not modes or not modes&GEOMETRY_MODES or (operation!='MOVE' and not cage)))



def closest_on_segment(p,a,b):
    v=b-a; t=max(0.,min(1.,(p-a).dot(v)/v.length_squared)) if v.length_squared>1e-20 else 0.
    return a+v*t


class LocalSnap:
    def __init__(self,c,snapshots,source=None):
        from . import LocalEditSurface
        self.local=source or LocalEditSurface(c,snapshots,respect_snap=True)
        self.local.exclude_moving(snapshots)
        self.edited=self.local.edited
        self.deps=None
    def ray(self,c,o,d,candidate_cache=None):
        ts=c.scene.tool_settings
        entries=[entry for entry in self.local.entries if
                 (getattr(ts,'use_snap_self',True) if entry[0]==c.active_object else getattr(ts,'use_snap_edit',True))
                 and (not getattr(ts,'use_snap_selectable',False) or not entry[0].hide_select)]
        hit=self.local.ray(o,d,entries)
        best=None; depth=float('inf')
        if hit is not None:
            ob,face,world,depth,entry=hit
            mat=entry[2]
            best=(world,[mat@v.co for v in face.verts])
        ts=c.scene.tool_settings
        if getattr(ts,'use_snap_nonedit',True):
            candidate_cache = {} if candidate_cache is None else candidate_cache
            for ob in c.visible_objects:
                if ob in self.edited or ob.type!='MESH' or (getattr(ts,'use_snap_selectable',False) and ob.hide_select): continue
                if self.deps is None: self.deps=c.evaluated_depsgraph_get()
                ev, mat, inv, bounds = evaluated_ray_candidate(ob, self.deps, candidate_cache)
                local_origin = inv @ o
                local_direction = (inv.to_3x3() @ d).normalized()
                if not ray_intersects_bounds(local_origin, local_direction, bounds):
                    continue
                hit, p, _, idx = ev.ray_cast(local_origin, local_direction)
                if not hit: continue
                world=mat@p; dist=(world-o).dot(d)
                if not 0<=dist<depth: continue
                mesh=ev.data
                if 0<=idx<len(mesh.polygons):
                    best=(world,[mat@mesh.vertices[i].co for i in mesh.polygons[idx].vertices]); depth=dist
        return best
    def target(self,c,xy,modes):
        radius=14.*max(1.,c.preferences.system.ui_scale); best=None
        candidate_cache = {}
        # center and surrounding probes cover edges/vertices beside the silhouette.
        for dx,dy in ((0,0),(.7,0),(-.7,0),(0,.7),(0,-.7),(.7,.7),(.7,-.7),(-.7,.7),(-.7,-.7)):
            q=xy+Vector((dx*radius,dy*radius)); o=vu.region_2d_to_origin_3d(c.region,c.region_data,q); d=vu.region_2d_to_vector_3d(c.region,c.region_data,q)
            hit=self.ray(c,o,d,candidate_cache)
            if hit is None: continue
            point,coords=hit; candidates=[]
            if 'VERTEX' in modes: candidates.extend((v,0) for v in coords)
            for a,b in zip(coords,coords[1:]+coords[:1]):
                if 'EDGE_MIDPOINT' in modes: candidates.append(((a+b)*.5,1))
                if 'EDGE' in modes: candidates.append((closest_on_segment(point,a,b),2))
            if 'FACE_CENTER' in modes: candidates.append((sum(coords,Vector((0,0,0)))/len(coords),1))
            if 'FACE' in modes: candidates.append((point,3))
            for p,rank in candidates:
                screen=vu.location_3d_to_region_2d(c.region,c.region_data,p)
                if screen is None: continue
                dist=(screen-xy).length_squared
                if dist>radius*radius: continue
                # Discrete features take priority over continuous face hits.
                score=(rank==3,dist,rank,(p-o).dot(d))
                if best is None or score<best[0]: best=(score,p)
        return best[1] if best else None


def native_reason(c,selected,operation,cage=False,align_move=False):
    ts=c.scene.tool_settings
    if ts.use_mesh_automerge: return 'Auto Merge is enabled'
    if ts.use_proportional_edit and (ts.proportional_edit_falloff not in FALLOFFS or (ts.use_proportional_connected and ts.use_proportional_projected)): return 'Unsupported proportional editing settings'
    # Dormant snap options must never force a native transform. Ctrl can
    # still request supported geometry snapping or increments mid-drag.
    if ts.use_snap and not align_move and not c.scene.normal_align_component_step and not c.scene.normal_align_transform_only:
        modes=snap_modes(ts)
        affect=getattr(ts,{'MOVE':'use_snap_translate','ROTATE':'use_snap_rotate','SCALE':'use_snap_scale'}[operation],True)
        individual=set(getattr(ts,'snap_elements_individual',()))
        if affect and (modes-({'INCREMENT'}|GEOMETRY_MODES) or individual or (getattr(ts,'use_snap_align_rotation',False) and not align_move) or getattr(ts,'use_snap_project',False) or getattr(ts,'use_snap_backface_culling',False)):
            return 'Active snap options require Blender native transform; use Transform Only or Step'
        if affect and operation!='MOVE' and not cage and modes&GEOMETRY_MODES:
            return 'Geometry-driven rotation/scale requires native transform; use Step'
    for ob,bm,verts in selected:
        if ob.data.shape_keys: return 'Shape keys'
        if any(getattr(ob.data,'use_mirror_'+a,False) for a in 'xyz') or getattr(ob.data,'use_mirror_topology',False): return 'Edit mesh symmetry'
        if any(m.show_viewport and m.show_in_editmode and m.show_on_cage for m in ob.modifiers): return 'Modifier deforming the edit cage'
    return None


def preview_shaded(c):
    shading=c.space_data.shading
    from . import preview_shading_supported
    return c.scene.normal_align_edit_preview_style!='WIRE' and preview_shading_supported(shading)


class MESH_OT_normal_align_component_transform(bpy.types.Operator):
    bl_idname='mesh.normal_align_component_transform'; bl_label='Fast Component Transform'
    bl_description='Transform only selected vertices using a deferred deformation preview; confirm to update the mesh'
    bl_options={'REGISTER','UNDO','BLOCKING'}
    operation: EnumProperty(name='Operation',items=[('MOVE','Move','Move selected components'),('ROTATE','Rotate','Rotate selected components'),('SCALE','Scale','Scale selected components')],default='MOVE',options={'SKIP_SAVE'})
    angle: FloatProperty(name='Angle',subtype='ANGLE',default=0,options={'SKIP_SAVE'})
    factor: FloatProperty(name='Scale',default=1,options={'SKIP_SAVE'})
    factor_v: FloatProperty(name='Second Axis Scale',default=1,options={'SKIP_SAVE'})
    factor_w: FloatProperty(name='Third Axis Scale',default=1,min=.001,max=1000.,options={'SKIP_SAVE'})
    cage_grab: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    cage_signs: FloatVectorProperty(size=3,default=(0,0,0),options={'HIDDEN','SKIP_SAVE'})
    aligned_move: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    aligned_rotation: FloatVectorProperty(size=4,default=(1,0,0,0),options={'HIDDEN','SKIP_SAVE'})
    aligned_anchor: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    alignment: EnumProperty(name='Alignment', items=EDIT_ALIGNMENT_ITEMS, default='SURFACE')
    lock_rotation: BoolProperty(name='Lock Rotation', default=False, description='Preserve rotation during surface snapping')
    lock_rotation_axes: BoolVectorProperty(name='Rotation Lock Axes', size=3, default=(True,True,True), description='Lock relative rotation in the drag-start gizmo frame. Z alone aligns the normal without changing surface heading')
    rotation_lock_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    align_heading: BoolProperty(name='Align Surface Heading', default=True)
    flip: BoolProperty(name='Oppose Normals', default=True)
    twist: FloatProperty(name='Twist', subtype='ANGLE', default=0)
    offset: FloatProperty(name='Surface Offset', subtype='DISTANCE', default=0)
    pitch: FloatProperty(name='Up / Down', subtype='ANGLE', default=0)
    yaw: FloatProperty(name='Left / Right', subtype='ANGLE', default=0)
    axis_flip: BoolProperty(name='Opposite Contact (X)', default=False)
    normal_axis: EnumProperty(name='Source Normal Axis', items=ALIGN_AXIS_ITEMS, default='AUTO')
    up_axis: EnumProperty(name='Up Axis', items=UP_AXIS_ITEMS, default='+Z')
    world_axis: EnumProperty(name='World Heading Axis', items=WORLD_AXIS_ITEMS, default='+X')
    redo_source_kind: StringProperty(default='PIVOT', options={'HIDDEN','SKIP_SAVE'})
    redo_bounds: FloatVectorProperty(size=24, options={'HIDDEN','SKIP_SAVE'})
    redo_normal: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_tangent: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    redo_target_point: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_target_normal: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_target_tangent: FloatVectorProperty(size=3, options={'HIDDEN','SKIP_SAVE'})
    redo_target_basis: FloatVectorProperty(size=4, default=(1,0,0,0), options={'HIDDEN','SKIP_SAVE'})
    redo_vertex_position: BoolProperty(default=False, options={'HIDDEN','SKIP_SAVE'})

    saved_pivot: FloatVectorProperty(size=3,options={'HIDDEN','SKIP_SAVE'})
    saved_basis: FloatVectorProperty(size=4,default=(1,0,0,0),options={'HIDDEN','SKIP_SAVE'})
    saved_view: FloatVectorProperty(size=3,default=(0,0,1),options={'HIDDEN','SKIP_SAVE'})
    axes: EnumProperty(items=AXIS_ITEMS,default='FREE',options={'SKIP_SAVE'})
    delta: FloatVectorProperty(name='World Move',size=3,subtype='TRANSLATION',unit='LENGTH',options={'SKIP_SAVE'})
    soft_enabled: BoolProperty(name='Proportional Editing',default=False,options={'SKIP_SAVE'})
    soft_radius: FloatProperty(name='Influence Radius',subtype='DISTANCE',unit='LENGTH',default=1.,min=1e-5,max=5000.0,options={'SKIP_SAVE'})
    soft_falloff: EnumProperty(name='Falloff',items=[(x,x.replace('_',' ').title(),x) for x in sorted(FALLOFFS)],default='SMOOTH',options={'SKIP_SAVE'})
    soft_connected: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    soft_projected: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    redo_ready: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    from_handle: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    direct_drag: BoolProperty(default=False,options={'HIDDEN','SKIP_SAVE'})
    redo_direct_object: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_direct_kind: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    redo_direct_index: IntProperty(default=-1,options={'HIDDEN','SKIP_SAVE'})
    redo_direct_signature: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    @classmethod
    def poll(cls,c):
        from . import use_fast_components
        return (c.mode=='EDIT_MESH' and use_fast_components(c.scene) and c.area is not None
                and c.area.type=='VIEW_3D' and c.region is not None and c.region.type=='WINDOW'
                and c.active_object is not None and c.active_object.type=='MESH')
    def restore_direct_selection(self,c):
        from . import restore_edit_selection
        state=getattr(self,'_direct_selection_before',None)
        self._direct_pick=False
        self._direct_selection_before=None
        self._direct_source=None
        restore_edit_selection(c,state)
    def reject(self,c,reason):
        if self.cage_grab:
            self.report({'WARNING'}, 'Fast Cage: '+reason+'; disable Fast Transform to use the regular cage')
            return {'CANCELLED'}
        if getattr(self,'_direct_pick',False):
            self.restore_direct_selection(c)
            self.report({'WARNING'},'Direct Grab: '+reason+'; select first for native fallback')
            return {'CANCELLED'}
        return self.native(c,reason)
    def native(self,c,reason='Unsupported transform'):
        self.report({'WARNING'},'Fast Transform: native fallback — '+reason)
        print('Normal Align Fast Transform: native fallback — '+reason)
        kwargs={'orient_type':c.scene.normal_align_edit_gizmo_orientation,'release_confirm':self.from_handle or self.direct_drag}
        if self.axes!='FREE': kwargs['constraint_axis']=tuple(a in self.axes for a in 'XYZ')
        if c.scene.normal_align_component_step:
            kwargs.update(snap=True, snap_elements={'INCREMENT'})
        elif c.scene.normal_align_transform_only:
            kwargs.update(snap=False, snap_elements={'INCREMENT'})
        op={'MOVE':bpy.ops.transform.translate,'ROTATE':bpy.ops.transform.rotate,'SCALE':bpy.ops.transform.resize}[self.operation]
        if 'snap_elements' in kwargs and op.get_rna_type().properties.get('snap_elements') is None:
            kwargs.pop('snap_elements')
        op('INVOKE_DEFAULT',**kwargs)
        return {'CANCELLED'}
    def invoke(self,c,e):
        from . import clear_box_hover
        clear_box_hover()
        if self.direct_drag and c.scene.normal_align_slide_mode != 'OFF': return {'PASS_THROUGH'}
        self.area,self.region,self.rv=c.area,c.region,c.region_data
        self.redo_ready=False
        self.aligned_move=False; self.aligned_rotation=(1,0,0,0)
        self._align_target_warned=False
        self._oppose_normals_override=None
        self._last_surface_contact=None
        self._alignment_redo_state=None
        self.local_surface=None
        self.align_surface=None
        self._last_update_state=None
        self.preview=None; self.snapshots=[]; self.delta=(0,0,0); self.angle=0.; self.factor=1.; self.factor_v=1.; self.factor_w=1.
        self._direct_pick=False
        self._direct_selection_before=None
        self._direct_source=None
        self.redo_direct_object=self.redo_direct_kind=self.redo_direct_signature=''
        self.redo_direct_index=-1
        if self.rv is None or key(c) in _active: return {'CANCELLED'}
        selection_cache={}
        # Direct picking captures the old selection itself. Scan the final
        # selection only after that transaction, not before it as well.
        if self.direct_drag and c.scene.normal_align_edit_direct_grab:
            from . import drag_press, pick_direct_edit_source, direct_source_id, MESH_OT_normal_align_edit
            try:
                self._direct_source,self._direct_selection_before=pick_direct_edit_source(c,self.region,drag_press(e))
                if self._direct_source is None: return {'CANCELLED','PASS_THROUGH'}
                self._direct_pick=self._direct_selection_before is not None
                selection_cache.clear()
                self.selected=selection(c,selection_cache)
                if not self.selected:
                    self.restore_direct_selection(c)
                    return {'CANCELLED'}
                if self._direct_pick:
                    ob,bm,elem=self._direct_source
                    mat=ob.matrix_world.copy()
                    picked=[(ob,bm,mat,mat.inverted_safe(),[(v,v.co.copy()) for v in element_vertices(elem)])]
                    self.redo_direct_object,self.redo_direct_kind,self.redo_direct_index=direct_source_id(self._direct_source)
                    self.redo_direct_signature=MESH_OT_normal_align_edit.selection_signature(picked)
            except Exception as exc:
                self.restore_direct_selection(c)
                self.report({'ERROR'},'Direct Grab: '+str(exc))
                return {'CANCELLED'}
        else:
            self.selected=selection(c,selection_cache)
        if not self.selected: return {'CANCELLED','PASS_THROUGH'}
        count=sum(len(vs) for _,_,vs in self.selected)
        dense=sum(len(bm.verts) for _,bm,_ in self.selected)
        if self.cage_grab:
            from . import scale_cage_bounds, EditCageDrag
            base=orientation(c,selection_cache); center=pivot(c,self.selected)
            cage_snapshots=[]
            for ob,bm,vs in self.selected:
                mat=ob.matrix_world.copy()
                cage_snapshots.append((ob,bm,mat,mat.inverted_safe(),[(v,v.co.copy()) for v in vs]))
            bounds=scale_cage_bounds(c,base,selected=cage_snapshots,pivot=center,expanded=cage_snapshots)
            if bounds is None: return {'CANCELLED'}
            try:
                self.cage_drag=EditCageDrag(c,base,bounds,self.cage_signs,self.region,self.rv,self.mouse(e))
            except ValueError as exc:
                self.report({'WARNING'},str(exc)); return {'CANCELLED'}
            center=self.cage_drag.pivot
            self.grip=self.cage_drag.grip
            self.grip_offset=self.cage_drag.offset
            self.axes='FREE' if self.cage_drag.axis=='UNIFORM' else self.cage_drag.axis
            self.link_xy=self.cage_drag.link
        reason = native_reason(c,self.selected,self.operation,self.cage_grab,self.surface_align_enabled(c))
        if not c.scene.normal_align_edit_fast_preview: reason='GPU Preview disabled'
        elif dense<c.scene.normal_align_component_min_verts and not self.cage_grab and not c.scene.normal_align_component_step and not self.surface_align_enabled(c): reason='Below configured preview threshold'
        elif count>50000: reason='More than 50,000 selected vertices'
        elif self.operation!='MOVE' and c.scene.tool_settings.transform_pivot_point=='INDIVIDUAL_ORIGINS': reason='Individual Origins pivot'
        if reason:
            if self.surface_align_enabled(c):
                self.restore_direct_selection(c)
                self.report({'WARNING'},'Fast surface alignment unavailable: '+reason+' (enable Transform Only for native fallback)')
                return {'CANCELLED'}
            return self.reject(c,reason)
        try:
            self.pivot=center if self.cage_grab else pivot(c,self.selected)
            self.basis=base if self.cage_grab else orientation(c,selection_cache)
            if self.cage_grab:
                if any(abs(mat.to_3x3().determinant())<1e-12 for _,_,mat,_,_ in cage_snapshots):
                    return self.reject(c,'Zero object scale')
                self.snapshots=cage_snapshots
            else:
                for ob,bm,vs in self.selected:
                    mat=ob.matrix_world.copy()
                    if abs(mat.to_3x3().determinant())<1e-12: return self.reject(c,'Zero object scale')
                    self.snapshots.append((ob,bm,mat,mat.inverted(),[(v,v.co.copy()) for v in vs]))
            self.key=key(c)
            # CLICK_DRAG arrives after the mouse crosses Blender's drag threshold.
            # Start at the original press, not the delayed event position.
            self.start=(Vector((e.mouse_prev_press_x-self.region.x,e.mouse_prev_press_y-self.region.y))
                        if self.direct_drag and e.type=='LEFTMOUSE' and e.value=='CLICK_DRAG' else self.mouse(e))
            self.last=self.start.copy(); self.accum=Vector((0,0,0)); self.raw_previous=Vector((0,0,0))
            self.reset_constraint(self.start)
            if self.cage_grab:
                self.cage_prev=[0.]*len(self.cage_drag.levers)
                self.cage_accum=[0.]*len(self.cage_drag.levers)
            self.saved_pivot=self.pivot; self.saved_basis=self.basis.to_quaternion(); self.saved_view=self.rv.view_rotation@Vector((0,0,1))
            ts=c.scene.tool_settings
            self.soft_enabled=ts.use_proportional_edit
            self.soft_radius=max(1e-5,float(getattr(ts,'proportional_size',c.scene.normal_align_component_radius)))
            self.soft_falloff=ts.proportional_edit_falloff if ts.proportional_edit_falloff in FALLOFFS else 'SMOOTH'
            self.soft_connected=ts.use_proportional_connected; self.soft_projected=ts.use_proportional_projected
            self.weights={}; self.snap_index=None; self.snap_state=''; self.snap_anchor_tree=None
            self.base_snapshots=self.snapshots
            self.active_anchor=self.pivot.copy()
            for ob,bm,vs in self.selected:
                if ob!=c.active_object: continue
                elem=bm.select_history.active
                if elem is None or not elem.select: elem=bm.faces.active
                if elem is not None and elem.is_valid and elem.select:
                    ev=element_vertices(elem); self.active_anchor=ob.matrix_world@(sum((v.co for v in ev),Vector((0,0,0)))/len(ev))
            if self.surface_align_enabled(c): self.init_alignment_source(c)
            from . import drag_timing
            preview_started=perf_counter()
            self.prepare_preview(c)
            self.preview=self.make_preview(c)
            self.preview._first_draw_started=preview_started
            drag_timing('component preview build + hide',preview_started)
            self.preview._ready_draw_started=perf_counter()
            if self.surface_align_enabled(c): self.snap_state='Surface align ready'
            _active[self.key]=self
            if self.direct_drag: self.update(c,e)
            c.window_manager.modal_handler_add(self); self.header(c,e); self.area.tag_redraw()
            return {'RUNNING_MODAL'}
        except Exception as exc:
            self.cleanup()
            if self.surface_align_enabled(c):
                self.restore_direct_selection(c)
                self.report({'ERROR'},'Fast surface alignment initialization failed: '+str(exc))
                return {'CANCELLED'}
            return self.reject(c,'Preview initialization failed: '+str(exc))
    def make_preview(self,c):
        shaded=preview_shaded(c)
        try:
            return PatchPreview(c,self.snapshots,self.weights,shaded_override=shaded)
        except Exception as exc:
            from .preview_resources import VisibilityRecoveryError
            if not shaded or isinstance(exc, VisibilityRecoveryError): raise
            print('Normal Align: shaded preview unavailable, using wireframe:',exc)
            self.report({'WARNING'},'Shaded preview unavailable; using fast wireframe')
            return PatchPreview(c,self.snapshots,self.weights,shaded_override=False)
    def prepare_preview(self,c):
        if self.soft_enabled:
            self.snapshots,self.weights=soft_snapshots(self.selected,self.soft_radius,self.soft_falloff,self.soft_connected,self.soft_projected,Vector(self.saved_view).normalized())
        else: self.snapshots=self.base_snapshots; self.weights={}
        self.snap_index=None
        # Capture the stationary BVH before PatchPreview changes BMesh hide
        # flags and triggers a draw-cache update. Rebuild only for a new radius.
        if self.surface_align_enabled(c):
            from . import LocalEditSurface
            if self.align_surface is None:
                self.align_surface=self.local_surface or LocalEditSurface(c,self.snapshots,respect_snap=False)
            self.align_surface.exclude_moving(self.snapshots)
    def resize_radius(self,c,e):
        old=self.soft_radius
        if not self.preview.restore(True):
            raise RuntimeError('Source visibility recovery failed; transform cancelled')
        self.preview=None
        self.soft_radius=max(1e-5,min(5000.,old*(1.1 if e.type in {'WHEELDOWNMOUSE','PAGEDOWN'} else 1./1.1)))
        try: self.prepare_preview(c); self.preview=self.make_preview(c)
        except Exception as exc:
            from .preview_resources import VisibilityRecoveryError
            if isinstance(exc, VisibilityRecoveryError): raise
            self.soft_radius=old; self.prepare_preview(c); self.preview=self.make_preview(c)
            self.report({'WARNING'},'Influence radius too large for fast preview')
        self.sync_preview(); self.header(c,e); self.area.tag_redraw()
    def sync_preview(self):
        self.preview.transform=self.world_transform()
        if self.operation=='ROTATE':
            self.preview.rotation_data=(*self.saved_pivot,self.angle,*self.rotation_axis(),1.)
        else: self.preview.rotation_data=(0.,0.,0.,0.,0.,0.,1.,0.)
    def rotation_axis(self):
        basis=Quaternion(self.saved_basis).normalized().to_matrix()
        return (basis.col['XYZ'.index(self.axes)] if len(self.axes)==1 and self.axes in 'XYZ' else Vector(self.saved_view)).normalized()
    def draw_radius(self,c):
        if not self.soft_enabled: return
        # View-facing influence circle, in world units. No mesh updates.
        rot=c.region_data.view_rotation; x=rot@Vector((1,0,0)); y=rot@Vector((0,1,0))
        points=[self.pivot+(x*math.cos(i*math.tau/64)+y*math.sin(i*math.tau/64))*self.soft_radius for i in range(65)]
        sh=gpu.shader.from_builtin('UNIFORM_COLOR'); batch=batch_for_shader(sh,'LINE_STRIP',{'pos':points})
        old=gpu.state.depth_test_get()
        try:
            gpu.state.depth_test_set('NONE'); sh.bind(); sh.uniform_float('color',(.85,.85,.85,1.)); batch.draw(sh)
        finally: gpu.state.depth_test_set(old)
    def snap_active(self,c,e):
        ts=c.scene.tool_settings
        affect=getattr(ts,{'MOVE':'use_snap_translate','ROTATE':'use_snap_rotate','SCALE':'use_snap_scale'}[self.operation],True)
        return bool(not c.scene.normal_align_transform_only and not c.scene.normal_align_component_step and affect and bool(ts.use_snap)!=bool(e.ctrl))
    def surface_align_enabled(self,c):
        scene=c.scene
        return (self.operation=='MOVE' and self.axes=='FREE' and
                not scene.normal_align_transform_only and not scene.normal_align_component_step)
    def init_alignment_source(self,c):
        # Capture the source before the preview hides any elements.
        from . import single_selected_element, element_center, element_normal, element_kind, surface_frame
        snapshots=self.base_snapshots
        ob,bm,mat,inv,items=next((x for x in snapshots if x[0]==c.active_object),snapshots[0])
        lone=elem=single_selected_element(c,snapshots)
        if elem is not None:
            ob,bm,mat,inv,items=snapshots[0]
        else:
            elem=bm.select_history.active
            if elem is None or not elem.is_valid or not elem.select or elem.hide: elem=bm.faces.active
            if elem is not None and (not elem.is_valid or not elem.select or elem.hide): elem=None
        # A single selected element provides an exact contact anchor; a larger
        # selection uses its pivot, but the active element supplies the frame.
        anchor=mat@element_center(lone) if lone is not None else self.pivot.copy()
        if self.direct_drag:
            from . import resolve_edit_grab
            # Use the same source picking path as Normal Align, including
            # Surface Point grabbing. A miss retains the selected anchor.
            hit=resolve_edit_grab(c,self.region,self.rv,(self.start.x+self.region.x,self.start.y+self.region.y),snapshots,lone,self)
            if hit is not None:
                ob,bm,elem,point=hit
                _,_,mat,inv,items=next(x for x in snapshots if x[0]==ob)
                anchor=mat@element_center(elem) if c.scene.normal_align_edit_grab=='FACE_CENTER' or element_kind(elem)=='VERTEX' else point.copy()
        normal=element_normal(elem) if elem is not None else sum((v.normal for v,_ in items),Vector((0,0,0)))
        normal=(inv.to_3x3().transposed()@normal).normalized()
        if normal.length_squared<1e-12: normal=self.basis.col[2].copy()
        tangent=surface_frame(normal,mat.to_quaternion()).col[0].copy()
        kind=element_kind(elem) if elem is not None else 'PIVOT'
        if kind=='EDGE':
            v=mat.to_3x3()@(elem.verts[1].co-elem.verts[0].co)
            if v.length_squared>1e-12:
                tangent=v.normalized()
                n=normal-tangent*normal.dot(tangent)
                normal=n.normalized() if n.length_squared>1e-12 else tangent.orthogonal().normalized()
        elif kind=='FACE':
            edges=[mat.to_3x3()@(ed.verts[1].co-ed.verts[0].co) for ed in elem.edges]
            if edges:
                longest=max(v.length for v in edges)
                candidates=[v.normalized() for v in edges if v.length>1e-8 and v.length>=longest*.999]
                if candidates:
                    v=max(candidates,key=lambda v:abs(v.dot(tangent)))
                    tangent=v if v.dot(tangent)>=0 else -v
        self.redo_bounds = (0.0,) * 24
        if c.scene.normal_align_edit_grab == 'BOUNDS':
            from . import edit_bounds_contact
            contact=edit_bounds_contact(snapshots,mat,self.region,self.rv,(self.start.x+self.region.x,self.start.y+self.region.y),normal,
                                        opposite=c.scene.normal_align_edit_box_opposite)
            if contact is not None:
                (anchor,normal,tangent),self.redo_bounds=contact
                kind='BOUNDS'
        if kind != 'BOUNDS':
            from . import edit_grab_box, box_corners
            box = edit_grab_box(snapshots, mat)
            if box is not None:
                self.redo_bounds = tuple(v for pt in box_corners(*box) for v in pt)
        self.aligned_anchor=anchor
        self.align_source=(normal,tangent,mat.to_quaternion().normalized(),kind)
        self.rotation_lock_basis=self.basis.to_quaternion().normalized()
    def surface_target(self,c,e,p):
        from . import LocalEditSurface, pick, active_geometry_snap_modes
        scene=c.scene; ts=scene.tool_settings
        if self.align_surface is None:
            self.align_surface=LocalEditSurface(c,self.snapshots,respect_snap=False)
        local=self.align_surface
        modes=active_geometry_snap_modes(ts,e.ctrl)
        if modes:
            hits=local.candidates(c,e,self.region,self.rv,p,modes,True,True)
            if hits: return hits[0]
            # Alignment remains available when no discrete element is in
            # range. The dedicated target dropdown governs this fallback,
            # independently of the magnet's discrete snapping options.
        mode=scene.normal_align_v178_mode
        if mode=='VERTEX': mode='FACE'
        result=local.surface(self.region,self.rv,p,mode)
        if any(ob.type=='MESH' and ob not in local.edited for ob in c.visible_objects):
            external=pick(c,e,mode,exclude=local.edited,region=self.region,rv=self.rv,fallback_on_miss=True,with_depth=True,external_only=True)
            if external is not None and (result is None or external[4]<result[4]): result=external
        return mode,result[:4] if result is not None else None
    def aligned_delta(self,c,e,p):
        from . import MESH_OT_normal_align_edit, position_only_alignment, surface_twist_locked
        mode,target=self.surface_target(c,e,p)
        if target is None and self._last_surface_contact is not None and e.type=='LEFTMOUSE' and e.value=='RELEASE':
            old_p,old_ctrl,old_mode,old_target=self._last_surface_contact
            if bool(e.ctrl)==old_ctrl and (p-old_p).length<=3:
                mode,target=old_mode,old_target
        self._last_surface_contact=(p.copy(),bool(e.ctrl),mode,target) if target is not None else None
        if target is None: return None
        ob,point,n,t=target
        normal,tangent,basis,kind=self.align_source
        scene=c.scene; anchor=Vector(self.aligned_anchor)
        flip=scene.normal_align_edit_flip if kind!='PIVOT' else scene.normal_align_v178_flip
        if self._oppose_normals_override is not None: flip=self._oppose_normals_override
        if n.length_squared<1e-12: n=-normal if flip else normal.copy()
        # Share the original alignment implementation, including every mode,
        # heading, normal direction, offset and manual rotation adjustment.
        state=SimpleNamespace(redo_center=anchor,redo_normal=normal,redo_tangent=tangent,
            redo_basis=basis,redo_source_kind=kind,redo_bounds=tuple(self.redo_bounds),redo_snapped=True,
            redo_vertex_position=(not (scene.normal_align_edit_lock_rotation and all(scene.normal_align_edit_lock_rotation_axes)) and scene.normal_align_edit_alignment != 'POSITION' and kind=='VERTEX' and mode=='VERTEX' and scene.normal_align_edit_vertex_grab=='TRANSLATE'),
            free_delta=(0,0,0),redo_target_point=point,redo_target_normal=n,
            redo_target_tangent=t,redo_target_basis=ob.matrix_world.to_quaternion().normalized(),
            alignment=scene.normal_align_edit_alignment,lock_rotation=scene.normal_align_edit_lock_rotation,lock_rotation_axes=tuple(scene.normal_align_edit_lock_rotation_axes),rotation_lock_basis=self.rotation_lock_basis,align_heading=scene.normal_align_v178_heading,
            flip=flip,twist=scene.normal_align_edit_twist,offset=scene.normal_align_edit_offset,
            pitch=scene.normal_align_edit_pitch,yaw=scene.normal_align_edit_yaw,
            axis_flip=scene.normal_align_edit_axis_flip,normal_axis=scene.normal_align_v178_axis,
            up_axis=scene.normal_align_v180_up_axis,world_axis=scene.normal_align_v181_world_axis)
        matrix=MESH_OT_normal_align_edit.alignment_transform(state)
        self._alignment_redo_state=state
        self.aligned_rotation=matrix.to_quaternion().normalized()
        self.aligned_move=True
        self.snap_state='Position only (rotation locked)' if position_only_alignment(state) else 'Normal aligned | heading locked' if surface_twist_locked(state) else 'Vertex snap only' if state.redo_vertex_position else mode.replace('_',' ').title()+' snap + align'
        return matrix@anchor-anchor
    def snap_move(self,c,e,p,out):
        ts=c.scene.tool_settings; modes=snap_modes(ts); self.snap_state=''
        self.aligned_move=False; self.aligned_rotation=(1,0,0,0)
        if self.surface_align_enabled(c):
            try:
                target=self.aligned_delta(c,e,p)
            except (RuntimeError,ReferenceError,ValueError,IndexError,AttributeError) as exc:
                self.aligned_move=False; self.aligned_rotation=(1,0,0,0)
                if not getattr(self,'_align_target_warned',False):
                    print('Fast Transform surface target unavailable:',exc)
                    self.report({'WARNING'},'Surface alignment error: '+str(exc))
                    self._align_target_warned=True
                self.snap_state='Alignment error: '+str(exc)
                return out
            if target is not None: return target
            self.snap_state='No surface target | Free move'
            if not step_enabled(c.scene,self.operation,e.ctrl): return out
            # With no contact, preserve the normal increment fallback.
            step=max(float(getattr(c.space_data.overlay,'grid_scale',1.0)),1e-9)*(.1 if e.shift else 1.)
            axes=[self.rv.view_rotation@Vector((1,0,0)),self.rv.view_rotation@Vector((0,1,0))]
            self.snap_state='Increment snap'
            return sum((a*quantize(out.dot(a),step) for a in axes),Vector((0,0,0)))
        if self.snap_active(c,e) and modes&GEOMETRY_MODES:
            if self.snap_index is None: self.snap_index=LocalSnap(c,self.snapshots,self.local_surface or self.align_surface)
            target=self.snap_index.target(c,p,modes&GEOMETRY_MODES)
            if target is not None:
                method=getattr(ts,'snap_target','CLOSEST')
                if method=='CLOSEST':
                    if self.snap_anchor_tree is None:
                        pts=[mat@co for _,_,mat,_,items in self.base_snapshots for _,co in items]
                        self.snap_anchor_tree=KDTree(len(pts))
                        for i,pt in enumerate(pts): self.snap_anchor_tree.insert(pt,i)
                        self.snap_anchor_tree.balance()
                    anchor,_,_=self.snap_anchor_tree.find(target-out)
                elif method=='MEDIAN':
                    pts=[mat@co for _,_,mat,_,items in self.base_snapshots for _,co in items]; anchor=sum(pts,Vector((0,0,0)))/len(pts)
                elif method=='ACTIVE': anchor=self.active_anchor
                else: anchor=self.pivot
                delta=target-anchor
                self.snap_state='Geometry snap'
                return sum((a*delta.dot(a) for a in self.u),Vector((0,0,0))) if self.u else delta
        if step_enabled(c.scene,self.operation,e.ctrl):
            step=max(float(getattr(c.space_data.overlay,'grid_scale',1.0)),1e-9)*(.1 if e.shift else 1.)
            axes=self.u or [self.rv.view_rotation@Vector((1,0,0)),self.rv.view_rotation@Vector((0,1,0))]
            self.snap_state='Increment snap'
            return sum((a*quantize(out.dot(a),step) for a in axes),Vector((0,0,0)))
        return out
    def mouse(self,e): return Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
    def ray(self,p): return vu.region_2d_to_origin_3d(self.region,self.rv,p),vu.region_2d_to_vector_3d(self.region,self.rv,p)
    def reset_constraint(self,p):
        self.constraint_start=p.copy()
        self.screen=vu.location_3d_to_region_2d(self.region,self.rv,self.pivot)
        if self.screen is None: raise ValueError('Selection is outside the view')
        self.view_normal=self.rv.view_rotation@Vector((0,0,1))
        self.axis_indices=tuple(i for i,a in enumerate('XYZ') if a in self.axes) if self.axes!='FREE' else ()
        self.u=[self.basis.col[i].copy() for i in self.axis_indices]
        self.start_param=None; self.start_hit=None
        o,d=self.ray(p)
        if len(self.u)==1:
            self.start_param=axis_parameter(self.u[0],self.pivot,o,d)
            unit=(vu.region_2d_to_location_3d(self.region,self.rv,self.screen+Vector((64,0)),self.pivot)-self.pivot).length
            tip=vu.location_3d_to_region_2d(self.region,self.rv,self.pivot+self.u[0]*unit)
            proj=tip-self.screen if tip is not None else Vector((0,0))
            self.fallback_direction=proj.normalized() if proj.length>2 else Vector((0,1)); self.fallback_scale=unit/max(proj.length,16.)
        elif len(self.u)==2:
            self.plane_normal=self.u[0].cross(self.u[1]).normalized(); self.start_hit=plane_hit(self.pivot,self.plane_normal,o,d)
        self.start_view=vu.region_2d_to_location_3d(self.region,self.rv,p,self.pivot)
        self.raw_previous=Vector((0,0,0)); self.accum=Vector((0,0,0))
        self.scalar_accum=0.; self.scalar_previous=0.; self.rot_raw=0.
        self.rot_normal=self.u[0] if len(self.u)==1 else self.view_normal
        self.rot_last=self.rotation_vector(p)
        radial=p-self.screen
        self.radial_direction=radial.normalized() if radial.length>2 else Vector((1,0))
        if self.operation=='SCALE' and len(self.u)==1:
            tip=vu.location_3d_to_region_2d(self.region,self.rv,self.pivot+self.u[0]*max(getattr(self,'fallback_scale',.01)*64,1e-8))
            if tip is not None and (tip-self.screen).length>2:
                self.radial_direction=(tip-self.screen).normalized()
                if radial.dot(self.radial_direction)<0: self.radial_direction=-self.radial_direction
        self.radial_length=max(abs(radial.dot(self.radial_direction)),32.)
    def rotation_vector(self,p):
        o,d=self.ray(p); hit=plane_hit(self.pivot,self.rot_normal,o,d)
        v=hit-self.pivot if hit is not None else None
        return v.normalized() if v is not None and v.length>1e-8 else None
    def world_transform(self):
        if self.operation=='MOVE':
            if self.aligned_move:
                anchor=Vector(self.aligned_anchor)
                return Matrix.Translation(anchor+Vector(self.delta))@Quaternion(self.aligned_rotation).normalized().to_matrix().to_4x4()@Matrix.Translation(-anchor)
            return Matrix.Translation(Vector(self.delta))
        pivot=Vector(self.saved_pivot); basis=Quaternion(self.saved_basis).normalized().to_matrix()
        if self.operation=='ROTATE':
            axis=basis.col['XYZ'.index(self.axes)] if self.axes in 'XYZ' and len(self.axes)==1 else Vector(self.saved_view)
            m=Quaternion(axis.normalized(),self.angle).to_matrix().to_4x4()
        else:
            from . import shape_scale_factors
            factors=Vector(shape_scale_factors('UNIFORM' if self.axes=='FREE' else self.axes,self.factor,self.factor_v if self.cage_grab else self.factor,self.factor_w if self.cage_grab else self.factor))
            m=(basis@Matrix.Diagonal(factors)@basis.transposed()).to_4x4()
        return Matrix.Translation(pivot)@m@Matrix.Translation(-pivot)
    def update_shape(self,c,e,p):
        if self.cage_grab:
            from . import cage_vertex_factors
            raw=self.cage_drag.raw(p)
            self.cage_accum=[x+(v-old)*(.1 if e.shift else 1.) for x,v,old in zip(self.cage_accum,raw,self.cage_prev)]
            self.cage_prev=list(raw)
            values=[1.+x for x in self.cage_accum]; self.snap_state=''
            if self.link_xy: values=[values[0],values[0]]
            modes=snap_modes(c.scene.tool_settings)
            if self.snap_active(c,e):
                if modes&GEOMETRY_MODES:
                    if self.snap_index is None: self.snap_index=LocalSnap(c,self.snapshots,self.local_surface or self.align_surface)
                    target=self.snap_index.target(c,p,modes&GEOMETRY_MODES)
                    if target is not None:
                        snapped=cage_vertex_factors('UNIFORM' if self.axes=='FREE' else self.axes,self.grip_offset,self.basis.transposed()@(target-self.pivot),self.link_xy)
                        if snapped is not None: values=list(snapped); self.snap_state='Geometry snap'
            if not self.snap_state and step_enabled(c.scene,self.operation,e.ctrl,cage=True):
                values=[1.+quantize(x-1.,.01 if e.shift else .1) for x in values]
                self.snap_state='Increment snap'
            factors=tuple(max(.001,min(1000.,v)) for v in values)+(1.,)*(3-len(values))
            self.factor,self.factor_v,self.factor_w=factors
            self.sync_preview(); self.last=p; self.header(c,e); self.area.tag_redraw(); return
        if self.operation=='ROTATE':
            v=self.rotation_vector(p)
            if v is not None and self.rot_last is not None:
                self.rot_raw+=math.atan2(self.rot_normal.dot(self.rot_last.cross(v)),self.rot_last.dot(v))
            elif (p-self.last).length_squared>0:
                tangent=Vector((-self.radial_direction.y,self.radial_direction.x))
                self.rot_raw+=(p-self.last).dot(tangent)/64.
            self.rot_last=v
            raw=self.rot_raw; step=math.radians(1 if e.shift else 5)
        else:
            raw=(p-self.constraint_start).dot(self.radial_direction)/self.radial_length
            step=.01 if e.shift else .1
        self.scalar_accum+=(raw-self.scalar_previous)*(.1 if e.shift else 1.)
        self.scalar_previous=raw
        stepped=step_enabled(c.scene,self.operation,e.ctrl)
        out=quantize(self.scalar_accum,step) if stepped else self.scalar_accum
        self.snap_state='Increment snap' if stepped else ''
        if self.operation=='ROTATE': self.angle=out
        else: self.factor=max(.001,min(1000.,1.+out))
        self.sync_preview(); self.last=p
        self.header(c,e); self.area.tag_redraw()
    def raw(self,p):
        o,d=self.ray(p)
        if len(self.u)==1:
            t=axis_parameter(self.u[0],self.pivot,o,d) if self.start_param is not None else None
            if t is not None: return self.u[0]*(t-self.start_param)
            # Avoid jumps if the viewing ray becomes nearly parallel.
            if self.start_param is not None: return self.raw_previous.copy()
            return self.u[0]*((p-self.constraint_start).dot(self.fallback_direction)*self.fallback_scale)
        if len(self.u)==2 and self.start_hit is not None:
            h=plane_hit(self.pivot,self.plane_normal,o,d)
            if h is None: return self.raw_previous.copy()
            v=h-self.start_hit; return sum((a*v.dot(a) for a in self.u),Vector((0,0,0)))
        v=vu.region_2d_to_location_3d(self.region,self.rv,p,self.pivot)-self.start_view
        return sum((a*v.dot(a) for a in self.u),Vector((0,0,0))) if self.u else v
    def update(self,c,e):
        p=self.mouse(e)
        state=(tuple(p),bool(e.ctrl),bool(e.shift),self.axes)
        if state==self._last_update_state:
            return
        self._last_update_state=state
        if self.operation!='MOVE': return self.update_shape(c,e,p)
        raw=self.raw(p)
        if not all(math.isfinite(x) for x in raw): return
        self.accum+=(raw-self.raw_previous)*(.1 if e.shift else 1.0); self.raw_previous=raw
        out=self.accum.copy()
        out=self.snap_move(c,e,p,out)
        self.delta=out; self.sync_preview(); self.last=p
        self.header(c,e); self.area.tag_redraw()
    def header(self,c,e):
        if self.operation=='ROTATE': amount='%.2f°'%math.degrees(self.angle)
        elif self.operation=='SCALE': amount=' / '.join('%.4f'%v for v in (self.factor,self.factor_v,self.factor_w)[:len(self.axes) if self.cage_grab and self.axes!='FREE' else 1])
        else: amount='%.5g units'%Vector(self.delta).length
        self.area.header_text_set('Fast '+self.operation.title()+' | '+self.axes+' | '+amount+((' | GPU shaded (hide source)' if self.preview.hide_enabled else ' | GPU shaded (overlay)') if self.preview.surface is not None else ' | GPU wire preview')+(' | '+self.snap_state if self.snap_state else '')+(' | Radius %.4g (wheel)'%self.soft_radius if self.soft_enabled else '')+' | Ctrl snap / Shift precision | Esc: cancel')
    def cleanup(self,update=True):
        preview=getattr(self,'preview',None)
        if preview is not None:
            if not preview.restore(update):
                self._visibility_failed=True
        # Redo operators can remain resident. Release GPU batches, large BVHs
        # and evaluated dependency graph references as soon as the drag ends.
        self.preview=None
        self.cage_drag=None
        self.snap_index=self.local_surface=self.align_surface=self.snap_anchor_tree=None
        k=getattr(self,'key',None)
        if k is not None and _active.get(k) is self: _active.pop(k,None)
        try: self.area.header_text_set(None); self.area.tag_redraw()
        except (AttributeError,ReferenceError,RuntimeError): pass
    def cancel(self,c):
        self.cleanup()
        self.restore_direct_selection(c)
    def modal(self,c,e):
        if getattr(self, '_preview_invalidated', False):
            return {'CANCELLED'}
        try:
            if c.mode!='EDIT_MESH' or c.area!=self.area or e.type=='WINDOW_DEACTIVATE' or (e.type in {'ESC','RIGHTMOUSE','TAB'} and e.value=='PRESS'):
                self.cancel(c); return {'CANCELLED'}
            if self.preview.failed:
                self.cancel(c); self.report({'WARNING'},'GPU preview failed; use the native transform tool'); return {'CANCELLED'}
            if self.soft_enabled and e.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE','PAGEUP','PAGEDOWN'} and e.value=='PRESS': self.resize_radius(c,e)
            elif e.type=='X' and e.alt:
                if e.value=='PRESS' and not getattr(e,'is_repeat',False) and self.surface_align_enabled(c):
                    scene=c.scene
                    if scene.normal_align_edit_alignment!='POSITION' and not (scene.normal_align_edit_lock_rotation and all(scene.normal_align_edit_lock_rotation_axes)):
                        flip=self._oppose_normals_override
                        if flip is None: flip=scene.normal_align_v178_flip if self.align_source[3]=='PIVOT' else scene.normal_align_edit_flip
                        self._oppose_normals_override=not flip
                        self._last_update_state=None; self.update(c,e)
            elif e.type in {'X','Y','Z'} and e.value=='PRESS' and not self.from_handle:
                requested=''.join(a for a in 'XYZ' if a!=e.type) if e.shift and self.operation!='ROTATE' else e.type
                self.axes='FREE' if self.axes==requested else requested
                self.last=self.start.copy(); self.reset_constraint(self.start); self._last_update_state=None; self.update(c,e)
            elif e.type in {'MOUSEMOVE','INBETWEEN_MOUSEMOVE','LEFT_CTRL','RIGHT_CTRL','LEFT_SHIFT','RIGHT_SHIFT'}: self.update(c,e)
            elif (e.type=='LEFTMOUSE' and e.value==('RELEASE' if self.from_handle or self.direct_drag else 'PRESS')) or (e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS'):
                self.update(c,e)
                changed=abs(self.angle)>1e-9 if self.operation=='ROTATE' else (abs(self.factor-1)>1e-9 or abs(self.factor_v-1)>1e-9 or abs(self.factor_w-1)>1e-9) if self.operation=='SCALE' else (Vector(self.delta).length_squared>=1e-20 or (self.aligned_move and abs(abs(self.aligned_rotation[0])-1.)>1e-12))
                release_started=perf_counter()
                regions=self.preview.regions
                self.cleanup(update=not changed)
                if getattr(self, '_visibility_failed', False):
                    self.report({'ERROR'}, 'Source visibility could not be restored; transform cancelled')
                    return {'CANCELLED'}
                if self.soft_enabled:
                    c.scene.normal_align_component_radius=self.soft_radius
                    if hasattr(c.scene.tool_settings,'proportional_size'):
                        try: c.scene.tool_settings.proportional_size=self.soft_radius
                        except (AttributeError,RuntimeError): pass
                if not changed:
                    self.restore_direct_selection(c)
                    return {'CANCELLED'}
                self.redo_ready=True
                if self.operation=='MOVE' and self.aligned_move and self._alignment_redo_state is not None:
                    for name in ('redo_source_kind','redo_bounds','redo_normal','redo_tangent','redo_basis','redo_target_point',
                                 'redo_target_normal','redo_target_tangent','redo_target_basis','redo_vertex_position',
                                 'alignment','lock_rotation','lock_rotation_axes','rotation_lock_basis','align_heading','flip','twist','offset','pitch','yaw','axis_flip','normal_axis','up_axis','world_axis'):
                        setattr(self, name, getattr(self._alignment_redo_state, name))
                self._alignment_redo_state=None
                result=self.commit(self.snapshots,self.world_transform(),regions=regions)
                if 'FINISHED' in result:
                    self._direct_pick=False
                    self._direct_selection_before=None
                    self._direct_source=None
                    from . import drag_timing, mark_post_commit
                    drag_timing('component restore + commit',release_started)
                    mark_post_commit(c)
                else: self.restore_direct_selection(c)
                self.snapshots=[]; self.base_snapshots=[]; self.selected=[]; self.weights={}
                return result
            return {'RUNNING_MODAL'}
        except Exception as exc:
            self.cancel(c); self.report({'ERROR'},str(exc)); return {'CANCELLED'}
    def commit(self,snapshots,transform,regions=None):
        try:
            if not all(bm.is_valid and all(v.is_valid for v,co in items) for ob,bm,mat,inv,items in snapshots): raise RuntimeError('Mesh changed during preview')
            for ob,bm,mat,inv,items in snapshots:
                local=inv@transform@mat
                wmap=getattr(self,'weights',{}).get(ob.data.as_pointer(),{})
                for v,co in items:
                    w=wmap.get(v,1.)
                    if self.operation=='ROTATE' and w<1.:
                        center=Vector(self.saved_pivot); world=mat@co
                        v.co=inv@(center+Quaternion(self.rotation_axis(),self.angle*w)@(world-center))
                    else: v.co=co.lerp(local@co,w)
                from . import affected_mesh_region, refresh_affected_normals, preserves_normals, preserves_tessellation, drag_timing
                region=regions[ob.as_pointer()] if regions is not None else affected_mesh_region(bm,items)
                faces,_,whole=region
                # Weighted edits deform the patch, so only use the rigid fast
                # path when every affected vertex receives the full transform.
                rigid=whole and all(wmap.get(v,1.)==1. for v,co in items)
                normal_started=perf_counter()
                if not (rigid and preserves_normals(local)):
                    refresh_affected_normals(bm,items,region)
                drag_timing('component commit normals',normal_started)
                retessellate=not ((rigid and preserves_tessellation(local)) or all(len(f.verts)==3 for f in faces))
                update_started=perf_counter()
                bmesh.update_edit_mesh(ob.data,loop_triangles=retessellate,destructive=False)
                drag_timing('component commit mesh update',update_started)
            return {'FINISHED'}
        except Exception as exc:
            for ob,bm,mat,inv,items in snapshots:
                try:
                    for v,co in items:
                        if v.is_valid: v.co=co
                    bm.normal_update(); bmesh.update_edit_mesh(ob.data,loop_triangles=True,destructive=False)
                except Exception: pass
            self.report({'ERROR'},str(exc)); return {'CANCELLED'}
    def execute(self,c):
        if not self.redo_ready or c.mode!='EDIT_MESH': return {'CANCELLED'}
        snapshots=[]
        try:
            selected=selection(c); self.weights={}
            direct=None
            if self.redo_direct_object and self.redo_direct_index>=0:
                selected=[]
                from . import direct_edit_element, MESH_OT_normal_align_edit
                ob=next((ob for ob in c.objects_in_mode_unique_data if ob.type=='MESH' and ob.name==self.redo_direct_object),None)
                if ob is not None:
                    bm=bmesh.from_edit_mesh(ob.data)
                    elem=direct_edit_element(bm,self.redo_direct_kind,self.redo_direct_index)
                    if elem is not None:
                        mat=ob.matrix_world.copy(); vs=list(element_vertices(elem))
                        probe=[(ob,bm,mat,mat.inverted_safe(),[(v,v.co.copy()) for v in vs])]
                        if MESH_OT_normal_align_edit.selection_signature(probe)!=self.redo_direct_signature:
                            self.report({'WARNING'},'Direct Grab source has changed; start a new drag')
                            return {'CANCELLED'}
                        selected=[(ob,bm,vs)]; direct=(ob,bm,elem)
            if self.soft_enabled:
                snapshots,self.weights=soft_snapshots(selected,self.soft_radius,self.soft_falloff,self.soft_connected,self.soft_projected,Vector(self.saved_view).normalized())
            else:
                for ob,bm,vs in selected:
                    mat=ob.matrix_world.copy(); snapshots.append((ob,bm,mat,mat.inverted(),[(v,v.co.copy()) for v in vs]))
            if not snapshots: return {'CANCELLED'}
            transform=self.world_transform()
            if self.operation=='MOVE' and self.aligned_move:
                from . import MESH_OT_normal_align_edit
                names=('redo_source_kind','redo_bounds','redo_normal','redo_tangent','redo_basis','redo_target_point',
                       'redo_target_normal','redo_target_tangent','redo_target_basis','redo_vertex_position',
                       'alignment','lock_rotation','lock_rotation_axes','rotation_lock_basis','align_heading','flip','twist','offset','pitch','yaw','axis_flip','normal_axis','up_axis','world_axis')
                state=SimpleNamespace(**{name:getattr(self,name) for name in names},
                    redo_center=Vector(self.aligned_anchor),redo_snapped=True,free_delta=(0,0,0))
                transform=MESH_OT_normal_align_edit.alignment_transform(state)
            result=self.commit(snapshots,transform)
            if 'FINISHED' in result and self.operation=='MOVE' and self.aligned_move and not self.redo_vertex_position:
                for name in ('alignment','lock_rotation','lock_rotation_axes','twist','offset','pitch','yaw','axis_flip'):
                    setattr(c.scene,'normal_align_edit_'+name,getattr(self,name))
                for scene_name, name in (('normal_align_v178_heading','align_heading'),
                    ('normal_align_v178_axis','normal_axis'),('normal_align_v180_up_axis','up_axis'),
                    ('normal_align_v181_world_axis','world_axis'),
                    ('normal_align_v178_flip' if self.redo_source_kind=='PIVOT' else 'normal_align_edit_flip','flip')):
                    setattr(c.scene,scene_name,getattr(self,name))
            if direct is not None and 'FINISHED' in result:
                from . import select_redo_direct_source
                select_redo_direct_source(c,*direct)
            return result
        except Exception as exc: self.report({'ERROR'},str(exc)); return {'CANCELLED'}
    def draw(self,c):
        self.layout.label(text='Fast '+self.operation.title()+(' — Surface Align' if self.operation=='MOVE' and self.aligned_move else ''))
        if self.operation=='MOVE' and self.aligned_move:
            from . import draw_alignment_redo
            if self.redo_vertex_position:
                self.layout.label(text='Source grab: Vertex')
                self.layout.label(text='Vertex to Vertex (preserve orientation)')
                self.layout.prop(self, 'redo_target_point', text='Target Position')
            else:
                label='Selection Pivot' if self.redo_source_kind=='PIVOT' else 'Bounding Box' if self.redo_source_kind=='BOUNDS' else self.redo_source_kind.title()
                draw_alignment_redo(self.layout, self, label)
        elif self.cage_grab and self.axes!='FREE':
            self.layout.prop(self,'factor',text=self.axes[0]+' Scale')
        else:
            self.layout.prop(self,{'MOVE':'delta','ROTATE':'angle','SCALE':'factor'}[self.operation])
        if self.cage_grab and self.axes in {'XY','XZ','YZ','XYZ'}: self.layout.prop(self,'factor_v',text=self.axes[1]+' Scale')
        if self.cage_grab and self.axes=='XYZ': self.layout.prop(self,'factor_w',text='Z Scale')
        if self.soft_enabled: self.layout.prop(self,'soft_radius'); self.layout.prop(self,'soft_falloff')



_component_cleanup = []

def register():
    global _handler
    if _component_cleanup:
        return
    try:
        bpy.utils.register_class(MESH_OT_normal_align_component_transform)
        _component_cleanup.append(lambda cls=MESH_OT_normal_align_component_transform: bpy.utils.unregister_class(cls))
        bpy.types.Scene.normal_align_component_step=BoolProperty(name='Step',description='Use transform increments instead of geometry snapping in Fast Transform; Ctrl temporarily disables, Shift uses finer steps',default=False)
        _component_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_component_step'))
        bpy.types.Scene.normal_align_component_radius=FloatProperty(name='Soft Selection Radius',subtype='DISTANCE',unit='LENGTH',default=1.,min=1e-5,max=5000.0)
        _component_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_component_radius'))
        bpy.types.Scene.normal_align_component_min_verts=IntProperty(name='Minimum Mesh Vertices',default=0,min=0,max=10000000)
        _component_cleanup.append(lambda: delattr(bpy.types.Scene, 'normal_align_component_min_verts'))
        _handler=bpy.types.SpaceView3D.draw_handler_add(draw_preview,(),'WINDOW','POST_VIEW')
        _component_cleanup.append(lambda handle=_handler: bpy.types.SpaceView3D.draw_handler_remove(handle,'WINDOW'))
    except Exception:
        unregister()
        raise


def cancel_active_previews():
    for owner in list(_active.values()):
        owner._preview_invalidated = True
        try:
            owner.cleanup()
        except Exception as exc:
            print('Normal Align component preview cleanup:', exc)
    _active.clear()


def unregister():
    global _handler,_shader,_slide_shader
    cancel_active_previews()
    while _component_cleanup:
        try:
            _component_cleanup.pop()()
        except Exception as exc:
            print('Normal Align component cleanup:', exc)
    _handler=None
    _shader=None
    _slide_shader=None
    _surface_shaders.clear()
