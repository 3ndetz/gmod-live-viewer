#!/usr/bin/env python3
"""
agibox_viewer — принимает поток состояния мира от серверного Lua (POST /ingest) и
отдаёт кривожопый 3D-viewer (three.js, коробки по габаритам энтить). Без гмод-клиента.
  GET  /        -> страница-viewer
  GET  /state   -> последний кадр (JSON)
  POST /ingest  -> Lua шлёт сюда кадр
"""
import os
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("VIEWER_PORT", "8300"))

# Настоящая геометрия карты из BSP (стены/здания), а не плоский навмеш-пол.
# Том сервера примонтирован read-only, поэтому парсим ту карту, что реально
# загружена: srcds распаковывает воркшоп-карту в cache/map_pack.bsp.
BSP_CANDIDATES = ["/server/garrysmod/cache/map_pack.bsp"]
_world3d = None          # bytes: подряд float32 вершин треугольников
_world3d_lock = threading.Lock()


def _build_world3d():
    global _world3d
    with _world3d_lock:
        if _world3d is not None:
            return _world3d
        try:
            import bsp
        except Exception as e:
            print("[viewer] bsp-парсер недоступен: %r" % e, flush=True)
            _world3d = b""
            return _world3d
        for p in BSP_CANDIDATES:
            if not os.path.exists(p):
                continue
            try:
                buf, tris, nfaces, ver = bsp.world_triangles(p)
                print("[viewer] BSP v%d %s: faces=%d tris=%d (%.1f МБ)"
                      % (ver, p, nfaces, tris, len(buf) / 1048576.0), flush=True)
                _world3d = buf
                return _world3d
            except Exception as e:
                print("[viewer] BSP %s не разобрался: %r" % (p, e), flush=True)
        _world3d = b""
        return _world3d

latest = b'{"players":[],"ents":[],"map":"","t":0}'
world = b'null'   # геометрия карты (heightfield), приходит один раз от аддона

PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>AgiBox — кривожопый viewer</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 html,body{margin:0;height:100%;background:#0c0f14;color:#cfe;font-family:Consolas,monospace;overflow:hidden}
 #hud{position:fixed;top:10px;left:10px;z-index:5;background:rgba(10,14,20,.72);border:1px solid #2a3a4a;
   padding:10px 12px;border-radius:6px;font-size:13px;line-height:1.6;max-width:300px}
 #hud b{color:#8fd6ff} select,button{background:#111b26;color:#cfe;border:1px solid #2a3a4a;padding:4px 6px;border-radius:4px;font-family:inherit}
 .k{color:#6a8aa6} #err{color:#ff8a8a} .leg{margin-top:6px;line-height:2;font-size:12px;color:#9fb2c4}
</style></head><body>
<div id="hud">
 <div><b>AgiBox viewer</b> <span class="k" id="fps"></span></div>
 <div class="k">карта: <span id="map">—</span> · энтить: <span id="cnt">0</span> · игроки: <span id="np">0</span> · мир: <span id="cnt3d">—</span></div>
 <div>камера: <select id="cam"><option value="top">обзор сверху</option></select></div>
 <div class="k">ЛКМ — тащить карту · ПКМ — вертеть · колесо — зум<br>двойной клик — подлететь · N — на север</div>
 <div class="leg">
  <span style="color:#38d060">▮</span> игрок&nbsp; <span style="color:#4a7bd0">▮</span> бот&nbsp; <span style="color:#d05a4a">▮</span> взрывчатка<br>
  <span style="color:#8a5ad0">▮</span> NPC&nbsp; <span style="color:#9aa6b3">▮</span> пропы&nbsp; <span style="color:#ffe08a">▲</span> куда смотрит
 </div>
 <div id="err"></div>
</div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
<script>
const S=1/40;                       // Hammer-юниты -> сцена
function g2t(x,y,z){return new THREE.Vector3(x*S, z*S, -y*S);}   // GMod Z-up -> three Y-up
function fwd(pitch,yaw){const p=pitch*Math.PI/180,y=yaw*Math.PI/180;
  return new THREE.Vector3(Math.cos(p)*Math.cos(y), -Math.sin(p), -Math.cos(p)*Math.sin(y));} // уже в three-осях

let scene,cam,rend,grid,worldMesh=null;
let entMeshes=[],plMeshes=[],plLabels=[];
let camCenter=new THREE.Vector3(), camInit=false;
let state={players:[],ents:[]};

// УПРАВЛЕНИЕ КАМЕРОЙ — по мотивам BlueMap (веб-карта Minecraft).
// Камера не двигается напрямую: она чистая функция от четырёх чисел (точка-цель,
// поворот, наклон, дистанция). Ввод только КОПИТСЯ в аккумуляторах, а каждый
// кадр из них съедается доля и остаток затухает — отсюда инерция и «дорогое»
// ощущение. Суммарное перемещение при этом не теряется, просто размазывается.
const CAM={pos:new THREE.Vector3(),rot:0.7,angle:0.9,dist:60};
const acc={panX:0,panY:0,rot:0,ang:0,zoom:0};
let avgDt=16.7, camFollow=false;
const MIN_DIST=6, MAX_DIST=4000, FULL_DIST=900;   // FULL_DIST — «вся карта в кадре»

function damp(stiff,dt){return THREE.MathUtils.clamp(stiff*dt/16.666,0,1);}
function softMin(v,m,s){return v>=m?v:(m-v<1e-4?m:v+(m-v)*s);}
function softMax(v,m,s){return v<=m?v:(v-m<1e-4?m:v-(v-m)*s);}
function softClamp(v,a,b,s){return softMax(softMin(v,a,s),b,s);}
// Чем дальше отъехал — тем больше вид сверху; вблизи наклон свободный.
function maxAngleFor(d){
  const k=1/(FULL_DIST-MIN_DIST);
  return THREE.MathUtils.clamp((1-Math.sqrt(Math.max(d-MIN_DIST,1e-3)*k))*Math.PI/2,0,Math.PI/2);
}
let viewAnim=null;                                  // полёт к точке по двойному клику
function easeInOut(p){return p<0.5?2*p*p:1-Math.pow(-2*p+2,2)/2;}

function init(){
 scene=new THREE.Scene(); scene.background=new THREE.Color(0x0c0f14);
 scene.fog=new THREE.Fog(0x0c0f14, 120, 600);
 cam=new THREE.PerspectiveCamera(75, innerWidth/innerHeight, 0.1, 5000);
 rend=new THREE.WebGLRenderer({antialias:true}); rend.setSize(innerWidth,innerHeight);
 rend.setPixelRatio(Math.min(2,devicePixelRatio)); document.body.appendChild(rend.domElement);
 scene.add(new THREE.AmbientLight(0x8899aa,0.9));
 const dl=new THREE.DirectionalLight(0xffffff,0.7); dl.position.set(60,120,40); scene.add(dl);
 grid=new THREE.GridHelper(400,80,0x1e3a2e,0x162230); scene.add(grid);
 addEventListener('resize',()=>{cam.aspect=innerWidth/innerHeight;cam.updateProjectionMatrix();rend.setSize(innerWidth,innerHeight);});
 const el=rend.domElement;
 el.oncontextmenu=e=>e.preventDefault();       // ПКМ занят вращением

 // МЫШЬ. ЛКМ — тащить карту, ПКМ — вертеть и наклонять. Обработчики только
 // копят дельты, всё остальное делает tick().
 let drag=0,lx=0,ly=0,downX=0,downY=0;
 el.addEventListener('mousedown',e=>{drag=e.buttons;lx=e.clientX;ly=e.clientY;downX=e.clientX;downY=e.clientY;});
 addEventListener('mouseup',()=>{drag=0;});
 addEventListener('mousemove',e=>{
   if(!drag)return;
   const dx=e.clientX-lx, dy=e.clientY-ly; lx=e.clientX; ly=e.clientY;
   if(drag&1){acc.panX-=dx; acc.panY-=dy;}      // тащим полотно за собой
   else{acc.rot-=dx; acc.ang-=dy;}
   redraw();
 });
 el.addEventListener('wheel',e=>{
   e.preventDefault();
   acc.zoom += e.deltaMode===1 ? e.deltaY*0.33 : e.deltaY*0.01;   // строки/пиксели
   redraw();
 },{passive:false});

 // Двойной клик — плавно подлететь к точке под курсором
 el.addEventListener('dblclick',e=>{flyTo(e.clientX,e.clientY);});

 // ТАЧ: 1 палец — тащить, 2 пальца — щипок-зум + вращение + наклон.
 let pinchD=0,pinchA=0,cx0=0,cy0=0,lastTap=0,tapX=0,tapY=0;
 const tCenter=t=>[(t[0].clientX+t[1].clientX)/2,(t[0].clientY+t[1].clientY)/2];
 el.addEventListener('touchstart',e=>{
   const t=e.touches;
   if(t.length===1){drag=1;lx=t[0].clientX;ly=t[0].clientY;
     const now=performance.now();
     if(now-lastTap<500&&Math.abs(t[0].clientX-tapX)<20&&Math.abs(t[0].clientY-tapY)<20){flyTo(t[0].clientX,t[0].clientY);}
     lastTap=now;tapX=t[0].clientX;tapY=t[0].clientY;
   } else if(t.length>=2){
     drag=0;
     pinchD=Math.hypot(t[0].clientX-t[1].clientX,t[0].clientY-t[1].clientY);
     pinchA=Math.atan2(t[1].clientY-t[0].clientY,t[1].clientX-t[0].clientX);
     const c=tCenter(t); cx0=c[0]; cy0=c[1];
   }
 },{passive:false});
 el.addEventListener('touchmove',e=>{
   e.preventDefault();
   const t=e.touches;
   if(t.length===1&&drag){
     acc.panX-=t[0].clientX-lx; acc.panY-=t[0].clientY-ly;
     lx=t[0].clientX; ly=t[0].clientY;
   } else if(t.length>=2){
     const d=Math.hypot(t[0].clientX-t[1].clientX,t[0].clientY-t[1].clientY);
     // щипок применяем СРАЗУ, без инерции: иначе пальцы «плывут» и это раздражает
     if(pinchD>0&&d>0){CAM.dist*=pinchD/d; CAM.dist=softClamp(CAM.dist,MIN_DIST,MAX_DIST,0.8);}
     pinchD=d;
     const a=Math.atan2(t[1].clientY-t[0].clientY,t[1].clientX-t[0].clientX);
     let da=a-pinchA; if(da>Math.PI)da-=Math.PI*2; if(da<-Math.PI)da+=Math.PI*2;
     CAM.rot-=da; pinchA=a;
     const c=tCenter(t); acc.ang-=(c[1]-cy0)*0.7; cx0=c[0]; cy0=c[1];
   }
   redraw();
 },{passive:false});
 el.addEventListener('touchend',e=>{if(e.touches.length===0){drag=0;pinchD=0;}});

 addEventListener('keydown',e=>{
   if(e.key==='n'||e.key==='N'){acc.rot=0;CAM.rot=0;redraw();}          // «на север»
 });
 animate();
}

// Один шаг «физики» камеры: съедаем долю накопленного, остаток затухает.
function tick(dt){
 if(dt>50)dt=50;
 avgDt=avgDt*0.9+dt*0.1; dt=avgDt;
 const h=Math.max(1,rend.domElement.clientHeight);

 if(viewAnim){                                   // идёт полёт — ручной ввод не мешаем
   const p=Math.min(1,(performance.now()-viewAnim.t0)/viewAnim.dur), ep=easeInOut(p);
   CAM.pos.lerpVectors(viewAnim.fromPos,viewAnim.toPos,ep);
   CAM.dist=THREE.MathUtils.lerp(viewAnim.fromDist,viewAnim.toDist,ep);
   if(p>=1)viewAnim=null;
   redraw();
 } else {
   if(acc.panX||acc.panY){                       // скорость панорамирования ~ дистанции
     const s=damp(0.3,dt), k=s*CAM.dist*1.5/h;
     const cos=Math.cos(CAM.rot), sin=Math.sin(CAM.rot);
     CAM.pos.x+=(acc.panX*cos-acc.panY*sin)*k;
     CAM.pos.z+=(acc.panX*sin+acc.panY*cos)*k;
     acc.panX*=1-s; acc.panY*=1-s;
     if(Math.abs(acc.panX)<1e-3)acc.panX=0;
     if(Math.abs(acc.panY)<1e-3)acc.panY=0;
   }
   if(acc.zoom){                                  // щелчок колеса = ровно x1.5
     const s=damp(0.2,dt);
     CAM.dist*=Math.pow(1.5,acc.zoom*s);
     acc.zoom*=1-s; if(Math.abs(acc.zoom)<1e-4)acc.zoom=0;
   }
   if(acc.rot){
     const s=damp(0.3,dt);
     CAM.rot+=acc.rot*s*6/Math.max(1,rend.domElement.clientWidth);
     acc.rot*=1-s; if(Math.abs(acc.rot)<1e-4)acc.rot=0;
   }
   if(acc.ang){
     const s=damp(0.3,dt);
     CAM.angle+=acc.ang*s*3/h;
     acc.ang*=1-s; if(Math.abs(acc.ang)<1e-4)acc.ang=0;
   }
 }
 // Границы — «резинкой», а не стеной: за них можно заехать, вернёт плавно.
 CAM.dist=softClamp(CAM.dist,MIN_DIST,MAX_DIST,0.8);
 CAM.angle=softMax(CAM.angle,maxAngleFor(CAM.dist),0.8);
 CAM.angle=softClamp(CAM.angle,0.02,Math.PI/2,0.8);
 while(CAM.rot>Math.PI)CAM.rot-=Math.PI*2;
 while(CAM.rot<-Math.PI)CAM.rot+=Math.PI*2;
}

const _rv=new THREE.Vector3(),_ax=new THREE.Vector3(),_up=new THREE.Vector3(0,1,0);
function applyCamera(){
 const a=Math.max(1e-4,CAM.angle), d=Math.max(1e-4,CAM.dist);
 _rv.set(Math.sin(CAM.rot),0,-Math.cos(CAM.rot));
 _ax.copy(_up).cross(_rv);
 _rv.applyAxisAngle(_ax,Math.PI/2-a).multiplyScalar(d);
 cam.position.copy(CAM.pos).sub(_rv);
 cam.lookAt(CAM.pos);
 cam.near=THREE.MathUtils.clamp(d/1000,0.05,2);
 cam.far=THREE.MathUtils.clamp(d*4,2000,d+8000);
 cam.updateProjectionMatrix();
}

// Полёт к точке: луч в сцену, и плавно подъезжаем вчетверо ближе.
const _ray=new THREE.Raycaster(), _ndc=new THREE.Vector2();
function flyTo(px,py){
 const r=rend.domElement.getBoundingClientRect();
 _ndc.set(((px-r.left)/r.width)*2-1, -((py-r.top)/r.height)*2+1);
 _ray.setFromCamera(_ndc,cam);
 const hits=_ray.intersectObjects(scene.children.filter(o=>o.isMesh||o.isPoints),true);
 if(!hits.length)return;
 viewAnim={t0:performance.now(),dur:520,
   fromPos:CAM.pos.clone(),toPos:hits[0].point.clone(),
   fromDist:CAM.dist,toDist:Math.max(CAM.dist*0.25,MIN_DIST)};
 camFollow=false;
 redraw();
}
function buildWorld(w){
 if(worldMesh){scene.remove(worldMesh);worldMesh=null;}
 if(!w)return;
 // НОВЫЙ формат: треугольники навмеша -> сплошная 3D-поверхность пола
 if(w.tris&&w.tris.length){
   const t=w.tris,pos=[],col=[];
   let zmin=Infinity,zmax=-Infinity;
   for(let i=2;i<t.length;i+=3){if(t[i]<zmin)zmin=t[i];if(t[i]>zmax)zmax=t[i];}
   const span=Math.max(1,zmax-zmin);
   for(let i=0;i<t.length;i+=3){
     const v=g2t(t[i],t[i+1],t[i+2]);pos.push(v.x,v.y,v.z);
     const h=(t[i+2]-zmin)/span;                       // 0 низ .. 1 верх
     col.push(0.16+0.55*h, 0.40+0.5*h, 0.58-0.36*h);   // низ бирюза -> верх зелёно-золотой
   }
   const geo=new THREE.BufferGeometry();
   geo.setAttribute('position',new THREE.Float32BufferAttribute(pos,3));
   geo.setAttribute('color',new THREE.Float32BufferAttribute(col,3));
   geo.computeVertexNormals();
   worldMesh=new THREE.Mesh(geo,new THREE.MeshLambertMaterial({vertexColors:true,side:THREE.DoubleSide,flatShading:true,transparent:true,opacity:.92}));
   scene.add(worldMesh);
   return;
 }
 // СТАРЫЙ формат: облако точек (фолбэк)
 if(w.pts&&w.pts.length){
   const p=w.pts,pos=[];
   for(let i=0;i<p.length;i+=3){const v=g2t(p[i],p[i+1],p[i+2]);pos.push(v.x,v.y,v.z);}
   const geo=new THREE.BufferGeometry(); geo.setAttribute('position',new THREE.Float32BufferAttribute(pos,3));
   worldMesh=new THREE.Points(geo,new THREE.PointsMaterial({color:0x4d9c7a,size:1.7,sizeAttenuation:true,transparent:true,opacity:.6}));
   scene.add(worldMesh);
 }
}
// НАСТОЯЩАЯ геометрия карты из BSP: бинарь float32 x,y,z на вершину треугольника.
// Навмеш давал только пол (плоскую простыню) — здесь стены, здания, эстакады.
let world3dMesh=null;
async function loadWorld3D(){
 try{
  const r=await fetch('world3d',{cache:'default'});
  if(!r.ok)return false;
  const ab=await r.arrayBuffer(); const f=new Float32Array(ab);
  if(!f.length)return false;
  const pos=new Float32Array(f.length), col=new Float32Array(f.length);
  let zmin=Infinity,zmax=-Infinity;
  for(let i=2;i<f.length;i+=3){if(f[i]<zmin)zmin=f[i];if(f[i]>zmax)zmax=f[i];}
  const span=Math.max(1,zmax-zmin);
  for(let i=0;i<f.length;i+=3){
    const v=g2t(f[i],f[i+1],f[i+2]); pos[i]=v.x; pos[i+1]=v.y; pos[i+2]=v.z;
    const h=(f[i+2]-zmin)/span;
    col[i]=0.20+0.55*h; col[i+1]=0.34+0.44*h; col[i+2]=0.42-0.18*h;
  }
  const geo=new THREE.BufferGeometry();
  geo.setAttribute('position',new THREE.BufferAttribute(pos,3));
  geo.setAttribute('color',new THREE.BufferAttribute(col,3));
  geo.computeVertexNormals();
  world3dMesh=new THREE.Mesh(geo,new THREE.MeshLambertMaterial({vertexColors:true,side:THREE.DoubleSide,flatShading:true}));
  scene.add(world3dMesh);
  if(worldMesh){scene.remove(worldMesh);worldMesh=null;}   // навмеш больше не нужен
  if(grid){scene.remove(grid);grid=null;}
  document.getElementById('cnt3d').textContent=(f.length/9|0)+' тр.';
  return true;
 }catch(e){return false;}
}
let worldTries=0;
async function loadWorld(){
 if(await loadWorld3D())return;                 // сначала пробуем настоящий 3D-мир
 try{const r=await fetch('world',{cache:'no-store'});const w=await r.json();if(w&&((w.tris&&w.tris.length)||(w.pts&&w.pts.length))){buildWorld(w);return;}}catch(e){}
 if(worldTries++<60)setTimeout(loadWorld,4000);  // ретраим — аддон отдаёт навмеш когда он готов
}
function box(size,color){const g=new THREE.BoxGeometry(size.x||1,size.y||1,size.z||1);
 const m=new THREE.Mesh(g,new THREE.MeshLambertMaterial({color}));
 const e=new THREE.LineSegments(new THREE.EdgesGeometry(g),new THREE.LineBasicMaterial({color:0xdfe8f0,transparent:true,opacity:.55}));
 m.add(e); return m;}
function sync(pool,arr,make){while(pool.length<arr.length)pool.push(make());
 while(pool.length>arr.length){scene.remove(pool.pop());}}
// текстовая подпись-спрайт (ник игрока над головой)
function drawLabel(sp,text){const fs=44,c=document.createElement('canvas'),ctx=c.getContext('2d');
 ctx.font='bold '+fs+'px Consolas,monospace'; c.width=Math.ceil(ctx.measureText(text).width)+26; c.height=fs+18;
 ctx.font='bold '+fs+'px Consolas,monospace';
 ctx.fillStyle='rgba(8,12,18,0.82)'; ctx.fillRect(0,0,c.width,c.height);
 ctx.strokeStyle='rgba(170,205,240,0.55)'; ctx.lineWidth=2; ctx.strokeRect(1,1,c.width-2,c.height-2);
 ctx.fillStyle='#eaf3ff'; ctx.textBaseline='middle'; ctx.fillText(text,13,c.height/2+2);
 if(sp.material.map)sp.material.map.dispose();
 const tex=new THREE.CanvasTexture(c); tex.minFilter=THREE.LinearFilter;
 sp.material.map=tex; sp.material.needsUpdate=true; sp.scale.set(c.width/c.height*2.6,2.6,1); sp._text=text;}
function makeLabelSprite(t){const sp=new THREE.Sprite(new THREE.SpriteMaterial({transparent:true,depthTest:false,depthWrite:false}));drawLabel(sp,t);return sp;}

function render(){
 const es=state.ents||[], ps=state.players||[];
 sync(entMeshes,es,()=>{const m=box({x:1,y:1,z:1},0x6b7683);scene.add(m);return m;});
 for(let i=0;i<es.length;i++){const e=es[i],mh=entMeshes[i];
   const sx=Math.max(1,(e.mx[0]-e.mn[0]))*S, sy=Math.max(1,(e.mx[2]-e.mn[2]))*S, sz=Math.max(1,(e.mx[1]-e.mn[1]))*S;
   mh.scale.set(sx,sy,sz);
   const cx=(e.mn[0]+e.mx[0])/2, cy=(e.mn[1]+e.mx[1])/2, cz=(e.mn[2]+e.mx[2])/2;
   const yaw=e.ang[1]*Math.PI/180, cosy=Math.cos(yaw), siny=Math.sin(yaw);
   const wx=e.pos[0]+cx*cosy-cy*siny, wy=e.pos[1]+cx*siny+cy*cosy, wz=e.pos[2]+cz;
   mh.position.copy(g2t(wx,wy,wz)); mh.rotation.set(0,-yaw,0);
   const col=e.c.indexOf('m9k_')===0?0xd05a4a:(e.c.indexOf('npc_')===0?0x8a5ad0:0x6b7683);
   mh.material.color.setHex(col);
 }
 sync(plMeshes,ps,()=>{const m=box({x:1.2,y:2.0,z:1.2},0x38d060);const n=new THREE.Mesh(new THREE.ConeGeometry(0.4,1.4,8),new THREE.MeshLambertMaterial({color:0xffe08a}));n.rotation.x=Math.PI/2;n.position.z=1.2;m.add(n);scene.add(m);return m;});
 sync(plLabels,ps,()=>{const s=makeLabelSprite(' ');scene.add(s);return s;});
 for(let i=0;i<ps.length;i++){const p=ps[i],mh=plMeshes[i];
   mh.position.copy(g2t(p.pos[0],p.pos[1],p.pos[2]+34));
   mh.rotation.set(0,-p.ang[1]*Math.PI/180,0);
   mh.material.color.setHex(p.bot?0x4a7bd0:(p.alive?0x38d060:0x555b66));
   const nm=(p.bot?'[bot] ':'')+p.n+(p.alive?'':' †'), lb=plLabels[i];
   if(lb._text!==nm)drawLabel(lb,nm);
   lb.position.copy(mh.position); lb.position.y+=2.6;
 }
 // камера
 const sel=document.getElementById('cam').value;
 if(sel!=='top'){const p=ps.find(x=>x.n===sel);
   if(p){const eye=g2t(p.eye[0],p.eye[1],p.eye[2]);const f=fwd(p.ang[0],p.ang[1]);
     cam.position.copy(eye);cam.lookAt(eye.x+f.x,eye.y+f.y,eye.z+f.z);return;}}
 // Первый кадр: ставим цель камеры в центроид пропов, дальше цель двигает
 // только пользователь — иначе карта «уплывает» под руками, стоит кому-то
 // заспавнить проп в другом конце города.
 if(!camInit){
   let sx=0,sy=0,sz=0,sn=0;
   for(let i=0;i<es.length;i++){sx+=es[i].pos[0];sy+=es[i].pos[1];sz+=es[i].pos[2];sn++;}
   if(sn||ps.length){
     const tc = sn ? g2t(sx/sn,sy/sn,sz/sn) : g2t(ps[0].pos[0],ps[0].pos[1],ps[0].pos[2]);
     CAM.pos.copy(tc); camCenter.copy(tc); camInit=true; redraw();
   }
 }
 applyCamera();
}
let lastT=0,staleN=0,frames=0,fpsT=performance.now();
let lastFrame=performance.now(), lastChange=performance.now();
function redraw(){lastChange=performance.now();}

// Рендерим на полной частоте секунду после любого шевеления, дальше — раз в
// 50мс. Картинка живая, а телефон не греется.
function animate(){
 requestAnimationFrame(animate);
 const now=performance.now(), dt=now-lastFrame;
 tick(dt);
 if(dt<50 && now-lastChange>1000) return;
 lastFrame=now;
 render(); rend.render(scene,cam);
 frames++; if(now-fpsT>1000){document.getElementById('fps').textContent=frames+' fps';frames=0;fpsT=now;}
}

async function poll(){try{const r=await fetch('state',{cache:'no-store'});const s=await r.json();state=s;redraw();
   document.getElementById('map').textContent=s.map||'—';
   document.getElementById('cnt').textContent=(s.ents||[]).length;
   document.getElementById('np').textContent=(s.players||[]).length;
   if(s.t===lastT){staleN++;}else{staleN=0;} lastT=s.t;
   document.getElementById('err').textContent = (staleN>=4)?'поток молчит (сервер/аддон?)':'';
   const sel=document.getElementById('cam'),cur=sel.value;
   const opts=['<option value="top">обзор сверху</option>'].concat((s.players||[]).map(p=>`<option value="${p.n}">${p.bot?'[bot] ':''}${p.n} (глазами)</option>`));
   sel.innerHTML=opts.join('');sel.value=cur;
 }catch(e){document.getElementById('err').textContent='нет связи с /state';}}
init(); poll(); setInterval(poll,300); loadWorld();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        global latest, world
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(n)
            if body:
                if self.path.startswith("/world"):
                    world = body
                else:
                    latest = body
            self.send_response(204)
            self.end_headers()
        except Exception:
            self.send_response(500)
            self.end_headers()

    def do_GET(self):
        if self.path.startswith("/world3d"):
            buf = _build_world3d()
            self.send_response(200 if buf else 404)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "public, max-age=600")
            self.send_header("Content-Length", str(len(buf)))
            self.end_headers()
            if buf:
                self.wfile.write(buf)
            return
        if self.path.startswith("/state") or self.path.startswith("/world"):
            payload = world if self.path.startswith("/world") else latest
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("[agibox-viewer] :%d  (GET / viewer, GET /state, POST /ingest)" % PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
