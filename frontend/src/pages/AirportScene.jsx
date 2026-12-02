import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import './AirportScene.css';

export default function AirportScene() {
  const host = useRef(null);
  useEffect(() => {
    const el = host.current;
    let renderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); } catch { return; }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.75));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.0;
    el.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    scene.fog = new THREE.FogExp2(0xc3cfe0, .001);
    const camera = new THREE.PerspectiveCamera(42, 1, .1, 1000);
    camera.position.set(0, 12, 72); camera.lookAt(0, 16, 0);
    scene.add(new THREE.HemisphereLight(0xc9e5ff, 0x69707c, 1.1));
    const sun = new THREE.DirectionalLight(0xffe5cc, 2.4);
    sun.position.set(-45, 35, 30); sun.castShadow = true;
    Object.assign(sun.shadow.camera, {left:-100,right:100,top:70,bottom:-70,far:220});
    sun.shadow.mapSize.set(2048,2048); sun.shadow.bias=-.0003; scene.add(sun);
    const mat=(color,roughness=.5,metalness=0)=>new THREE.MeshStandardMaterial({color,roughness,metalness});
    const white=mat(0xf4f7fb,.35,.08), blue=mat(0x075ca8,.3,.3), metal=mat(0xaab7c5,.35,.25), dark=mat(0x172b3d,.25,.3), rubber=mat(0x20252b,.9), glass=mat(0x315b7c,.32,.12);
    function mesh(parent,geo,material,x=0,y=0,z=0){const m=new THREE.Mesh(geo,material);m.position.set(x,y,z);m.castShadow=true;m.receiveShadow=true;parent.add(m);return m;}
    function box(parent,w,h,d,material,x,y,z){return mesh(parent,new THREE.BoxGeometry(w,h,d),material,x,y,z);}
    function wing(parent,points,material){const s=new THREE.Shape();points.forEach(([x,y],i)=>i?s.lineTo(x,y):s.moveTo(x,y));s.closePath();const m=mesh(parent,new THREE.ExtrudeGeometry(s,{depth:.13,bevelEnabled:true,bevelSize:.08,bevelThickness:.05,bevelSegments:2,steps:1}),material);m.rotation.x=Math.PI/2;return m;}
    function jet(){const g=new THREE.Group();
      const profile=[[0,-18],[.45,-17],[1.25,-15],[1.85,-12],[2,-8],[2,9],[1.8,13],[1.35,15],[.7,16.7],[0,17.5]].map(([r,y])=>new THREE.Vector2(r,y));
      const body=mesh(g,new THREE.LatheGeometry(profile,64),white);body.rotation.z=-Math.PI/2;
      for(const side of [-1,1]){
        for(let i=0;i<30;i++){const w=box(g,.37,.48,.07,dark,-11+i*.77,.65,side*1.91);w.rotation.x=side*-.28;}
        const cockpit=box(g,1.65,.58,.12,dark,13.2,.82,side*1.38);cockpit.rotation.y=side*.35;
        const main=wing(g,[[5,0],[-1,0],[-10,17*side],[-7,17*side],[-3,10*side]],metal);main.position.y=-.65;
        const tip=box(g,.3,1.4,.65,blue,-8.4,.05,side*16.7);tip.rotation.x=side*.25;
        wing(g,[[-12,0],[-16,0],[-18,6*side],[-15,6*side]],metal).position.y=.4;
        box(g,2,.9,.65,metal,0,-1.1,side*5.5);
        const nacelle=mesh(g,new THREE.CylinderGeometry(1.15,.95,4.2,48),white,.8,-2,side*5.5);nacelle.rotation.z=-Math.PI/2;
        const intake=mesh(g,new THREE.CircleGeometry(.94,48),dark,2.92,-2,side*5.5);intake.rotation.y=Math.PI/2;
        const rim=mesh(g,new THREE.TorusGeometry(1.04,.12,12,48),metal,2.95,-2,side*5.5);rim.rotation.y=Math.PI/2;
        for(let i=0;i<18;i++){const blade=box(g,.08,.72,.12,metal,2.97,-2,side*5.5);blade.rotation.x=i*Math.PI/9;blade.translateY(.43);}
      }
      const fin=wing(g,[[-16,0],[-9,0],[-15,7],[-18,7]],blue);fin.rotation.set(0,0,0);fin.position.y=1;
      return g;
    }
    const apron=mesh(scene,new THREE.PlaneGeometry(600,500),mat(0x65778a,.75,.12),0,-.04,-70);apron.rotation.x=-Math.PI/2;
    const yellow=mat(0xe9b74d); for(let i=0;i<12;i++)box(scene,10,.015,.15,yellow,-65+i*12,.01,22);
    const terminal=new THREE.Group();scene.add(terminal);terminal.position.set(-49,0,-25);terminal.rotation.y=-.16;
    box(terminal,70,12,13,glass,0,6,0);box(terminal,72,.7,15,metal,0,12.4,0);
    const glow=new THREE.MeshStandardMaterial({color:0xffdb9b,emissive:0xffb55c,emissiveIntensity:.8});
    for(let i=0;i<28;i++){box(terminal,.16,12,.22,metal,-34+i*2.5,6,6.6);for(let j=0;j<3;j++)if((i+j)%4!==0)box(terminal,1.7,.75,.1,glow,-33+i*2.5,2+j*3.3,6.72);}
    for(let j=0;j<4;j++)box(terminal,70,.18,.3,metal,0,j*3.8,6.8);
    const tower=new THREE.Group();scene.add(tower);tower.position.set(5,0,-32);
    mesh(tower,new THREE.CylinderGeometry(1.5,2.5,23,24),mat(0xb0bac6),0,11.5,0);
    mesh(tower,new THREE.CylinderGeometry(4.3,2.3,2,8),metal,0,23,0);
    mesh(tower,new THREE.CylinderGeometry(4.1,4.3,2.7,8),glass,0,25.2,0);
    mesh(tower,new THREE.CylinderGeometry(3.5,4.6,.65,8),metal,0,26.9,0);
    mesh(tower,new THREE.CylinderGeometry(.08,.08,3,12),metal,0,28.5,0);
    function parked(x,z,scale,angle){const g=jet();g.scale.setScalar(scale);g.position.set(x,3.1*scale,z);g.rotation.y=angle;scene.add(g);for(const [a,b] of [[-2,-2],[-2,2],[11,0]]){box(g,.18,1.7,.18,metal,a,-2.2,b);const wheel=mesh(g,new THREE.CylinderGeometry(.48,.48,.35,24),rubber,a,-2.8,b);wheel.rotation.x=Math.PI/2;}return g;}
    parked(-23,8,.68,-.18);parked(-1,-13,.48,.3);
    const flying=jet();flying.scale.setScalar(.42);flying.position.set(-15,30,-6);flying.rotation.set(.12,-.35,.25);scene.add(flying);
    const lights=new THREE.MeshBasicMaterial({color:0xffdf9b});for(let i=0;i<24;i++)mesh(scene,new THREE.SphereGeometry(.11,12,8),lights,-90+i*8,.12,27);
    function resize(){const w=el.clientWidth,h=el.clientHeight;if(!w||!h)return;renderer.setSize(w,h,false);camera.aspect=w/h;camera.updateProjectionMatrix();renderer.render(scene,camera);}
    const observer=new ResizeObserver(resize);observer.observe(el);resize();
    return ()=>{observer.disconnect();scene.traverse(o=>{if(o.isMesh){o.geometry.dispose();if(Array.isArray(o.material))o.material.forEach(m=>m.dispose());else o.material.dispose();}});renderer.dispose();renderer.domElement.remove();};
  },[]);
  return <div className="aoce-scene aoce-three-scene" ref={host} aria-hidden="true"/>;
}
