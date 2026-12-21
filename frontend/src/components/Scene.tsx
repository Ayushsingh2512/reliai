import { useEffect, useRef } from 'react'
import * as T from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js'

export type Chip = {name:string; color:string; dim?:boolean; pulse?:boolean; selected?:boolean}
export type Link = {from:number; to:number; color:string; idle?:boolean}
export default function Scene({chips,links,select,fail,hero=false}:{
  chips:Chip[]; links:Link[]; select?:(i:number)=>void; fail:()=>void; hero?:boolean
}) {
  const host = useRef<HTMLDivElement>(null)
  const callback = useRef(select)
  callback.current = select
  const data = JSON.stringify({chips,links})
  useEffect(()=>{
    const root=host.current!
    const {chips,links}: {chips:Chip[];links:Link[]}=JSON.parse(data)
    const low=navigator.hardwareConcurrency<=4
    const canvas=document.createElement('canvas')
    const context=canvas.getContext('webgl2',{alpha:true,antialias:!low})
    if(!context){fail();return}
    let renderer:T.WebGLRenderer
    try {renderer=new T.WebGLRenderer({canvas,context,alpha:true})} catch {fail();return}
    root.prepend(canvas)
    canvas.addEventListener('webglcontextlost',fail)
    const scene=new T.Scene(), camera=new T.PerspectiveCamera(34,1,.1,120)
    const controls=new OrbitControls(camera,canvas)
    controls.enabled=!hero
    controls.maxPolarAngle=1.43
    controls.minDistance=3
    controls.maxDistance=48
    const grid=new T.GridHelper(45,60,0x487cca,0x4266ad)
    grid.position.y=-.63
    grid.material.transparent=true
    grid.material.opacity=.17
    scene.add(grid,new T.HemisphereLight(0xc1eaff,0x303796,2))
    const sun=new T.DirectionalLight(0xe0faff,3)
    sun.position.set(-4,6,2)
    scene.add(sun)
    const glow=document.createElement('canvas')
    glow.width=glow.height=128
    const ctx=glow.getContext('2d')!, gradient=ctx.createRadialGradient(64,64,0,64,64,64)
    gradient.addColorStop(0,'white')
    gradient.addColorStop(.34,'#ffffff60')
    gradient.addColorStop(1,'#ffffff00')
    ctx.fillStyle=gradient
    ctx.fillRect(0,0,128,128)
    const texture=new T.CanvasTexture(glow)
    const radius=Math.max(3.65,chips.length*.49)
    const positions=chips.map((_,i)=>{
      if(hero&&!i)return new T.Vector3()
      const a=(i-(hero?1:0))*Math.PI*2/(chips.length-(hero?1:0))-.32
      return new T.Vector3(radius*Math.cos(a),0,radius*.78*Math.sin(a))
    })
    const labels=Array.from(root.querySelectorAll('button'))
    const nodes=chips.map(({color,dim,selected},i)=>{
      const group=new T.Group(), core=hero&&!i
      scene.add(group)
      group.position.copy(positions[i])
      group.rotation.y=Math.PI/4
      group.scale.setScalar(core?1.68:selected?1.12:1)
      const halo=new T.Sprite(new T.SpriteMaterial({map:texture,color,transparent:true,depthWrite:false,blending:T.AdditiveBlending}))
      halo.scale.setScalar(core?4.8:3)
      group.add(halo)
      for(let j=0;j<3;j++){
        const box=new T.Mesh(new RoundedBoxGeometry(1.24-j*.09,.2,1.24-j*.09,2,.065),
          new T.MeshStandardMaterial({color:j===2?color:0x16284a,metalness:.52,roughness:.26,emissive:color,emissiveIntensity:j===2?.32:.06}))
        box.position.y=j*.29-.31
        group.add(box)
        const band=new T.Mesh(new T.BoxGeometry(1.11-j*.09,.065,1.11-j*.09),new T.MeshBasicMaterial({color}))
        band.position.y=box.position.y+.13
        group.add(band)
      }
      if(selected||core){
        const ring=new T.Mesh(new T.TorusGeometry(1.19,.014,6,80),new T.MeshBasicMaterial({color}))
        ring.rotation.x=Math.PI/2
        ring.position.y=-.35
        group.add(ring)
      }
      halo.material.opacity=dim?.06:.5
      return {group,halo}
    })
    const core=new T.Mesh(new T.IcosahedronGeometry(.76,1),new T.MeshBasicMaterial({color:0xb3faff,wireframe:true}))
    if(hero){
      core.position.y=1.52
      core.add(new T.Mesh(new T.OctahedronGeometry(.55),new T.MeshStandardMaterial({color:0x61ddff,emissive:0x246bfa,flatShading:true})))
      scene.add(core)
      const dust=new T.BufferGeometry().setFromPoints(Array.from({length:low?50:220},()=>new T.Vector3(Math.random()*15-7.5,Math.random()*5-1,Math.random()*10-5)))
      scene.add(new T.Points(dust,new T.PointsMaterial({color:0x95ceff,size:.026})))
    }
    const packets=links.flatMap(({from,to,color,idle})=>{
      const a=positions[from],b=positions[to]
      if(!a||!b||from===to)return []
      const mid=a.clone().lerp(b,.5)
      mid.y=.58
      const curve=new T.QuadraticBezierCurve3(a,mid,b)
      scene.add(new T.Mesh(new T.TubeGeometry(curve,28,.017,5,false),new T.MeshBasicMaterial({color,transparent:true,opacity:idle?.14:.85})))
      if(idle)return []
      const dot=new T.Mesh(new T.SphereGeometry(.061,8,6),new T.MeshBasicMaterial({color:0xecffff}))
      scene.add(dot)
      return [{dot,curve}]
    })
    const mouse=new T.Vector2(),start=new T.Vector2(),ray=new T.Raycaster()
    function move(e:PointerEvent){
      const rect=canvas.getBoundingClientRect()
      mouse.set((e.clientX-rect.left)/rect.width*2-1,1-(e.clientY-rect.top)/rect.height*2)
    }
    function down(e:PointerEvent){start.set(e.clientX,e.clientY)}
    function pick(e:PointerEvent){
      if(hero||start.distanceTo(new T.Vector2(e.clientX,e.clientY))>5)return
      move(e)
      ray.setFromCamera(mouse,camera)
      const hit=ray.intersectObjects(nodes.map(n=>n.group),true).find(h=>h.object instanceof T.Mesh)
      if(hit)callback.current?.(nodes.findIndex(n=>n.group===hit.object.parent))
    }
    canvas.onpointermove=move
    canvas.onpointerdown=down
    canvas.onpointerup=pick
    let distance=14,quality=low?1:Math.min(devicePixelRatio,1.5)
    function resize(){
      const w=root.clientWidth,h=root.clientHeight
      if(!w||!h)return
      renderer.setPixelRatio(quality)
      renderer.setSize(w,h)
      camera.aspect=w/h
      camera.updateProjectionMatrix()
      distance=radius*Math.max(3.45,4.48/camera.aspect)
      camera.position.set(0,distance*.59,distance*.81)
      controls.update()
    }
    const size=new ResizeObserver(resize)
    size.observe(root)
    resize()
    let last=0,frame=0,visible=false,slow=0
    function draw(now:number){
      if(!visible||document.hidden)return
      frame=requestAnimationFrame(draw)
      if(now-last<(low?49:32))return
      if(now-last>70&&++slow===12){quality=.85;resize()}
      last=now
      const t=now*.001
      if(hero){
        camera.position.x+=(mouse.x*1.25-camera.position.x)*.055
        camera.position.y+=((.59-mouse.y*.066)*distance-camera.position.y)*.055
        camera.lookAt(0,0,0)
        core.rotation.y=t*.46
        core.position.y=1.52+.08*Math.sin(t*2)
      }
      packets.forEach(({dot,curve},i)=>curve.getPoint((t*.36+i*.21)%1,dot.position))
      nodes.forEach(({group,halo},i)=>{
        if(hero&&i)group.position.y=.1*Math.sin(t+i)
        if(chips[i].pulse)halo.material.opacity=.58+.35*Math.sin(t*3)
      })
      renderer.render(scene,camera)
      labels.forEach((el,i)=>{
        const p=nodes[i].group.position.clone()
        p.y-=.72
        p.project(camera)
        el.hidden=Math.abs(p.z)>1
        el.style.left=(p.x+1)*50+'%'
        el.style.top=(1-p.y)*50+'%'
      })
    }
    function schedule(){cancelAnimationFrame(frame);frame=requestAnimationFrame(draw)}
    const watcher=new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;schedule()})
    watcher.observe(root)
    document.addEventListener('visibilitychange',schedule)
    return ()=>{
      cancelAnimationFrame(frame)
      watcher.disconnect()
      size.disconnect()
      document.removeEventListener('visibilitychange',schedule)
      canvas.removeEventListener('webglcontextlost',fail)
      controls.dispose()
      scene.traverse(obj=>{
        if(obj instanceof T.Mesh||obj instanceof T.Points||obj instanceof T.Sprite||obj instanceof T.GridHelper){
          obj.geometry.dispose()
          obj.material.dispose()
        }
      })
      texture.dispose()
      renderer.dispose()
      canvas.remove()
    }
  },[data,hero,fail])
  return <div className="scene" ref={host}>{!hero&&chips.map((c,i)=><button type="button" key={c.name} aria-pressed={!!c.selected} style={{borderColor:c.color}} onClick={()=>select?.(i)}>{c.name}</button>)}</div>
}
