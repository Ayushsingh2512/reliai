import { lazy, Suspense, useCallback, useEffect, useState } from 'react'
import { RotateCcw, Gauge } from 'lucide-react'
import { request } from '../api'
import { targetStatus, type Service, type TargetHealth, type TopologyEdge, type MetricPoint } from '../types'
import { Button, Skeleton } from './UI'

const Scene=lazy(()=>import('./Scene'))
const Flat=lazy(()=>import('./TopologyView'))
const motion=matchMedia('(prefers-reduced-motion: reduce)')
function useLite(){
  const [lite,set]=useState(()=>motion.matches||localStorage.getItem('lite')==='1')
  useEffect(()=>{
    const update=()=>set(motion.matches||localStorage.getItem('lite')==='1')
    window.addEventListener('quality',update)
    motion.addEventListener('change',update)
    return ()=>{window.removeEventListener('quality',update);motion.removeEventListener('change',update)}
  },[])
  return lite
}

export function Performance(){
  const lite=useLite()
  useEffect(()=>{document.documentElement.classList.toggle('lite',lite)},[lite])
  return <Button variant="quiet" disabled={motion.matches} aria-pressed={lite} title="Performance mode disables 3D and animation" onClick={()=>{
    localStorage.setItem('lite',lite?'0':'1')
    window.dispatchEvent(new Event('quality'))
  }}><Gauge size={16}/> {lite?'Performance on':'Performance mode'}</Button>
}

export function Hero(){
  const lite=useLite()
  const [failed,set]=useState(false)
  const fail=useCallback(()=>set(true),[])
  const chips=['#58cbff','#7878ff','#37c9ff','#8265fa','#45adff','#9c77ff','#438afa'].map((color,i)=>({name:String(i),color}))
  return <div className="hero-orbit" aria-hidden="true">
    <div className="still"><i/><i/><i/><i/><i/><i/></div>
    {!lite&&!failed&&<Suspense><Scene hero fail={fail} chips={chips} links={chips.slice(1).map(({color},i)=>({from:i+1,to:0,color}))}/></Suspense>}
  </div>
}

type Graph={nodes:Service[];edges:TopologyEdge[]}
export function IncidentMap({token,affected}:{token:string;affected:string[]}){
  const [graph,setGraph]=useState<Graph>()
  const [error,setError]=useState(false)
  useEffect(()=>{
    let active=true
    request<Graph>('/dependencies',token).then(g=>{if(active)setGraph(g)},()=>{if(active)setError(true)})
    return ()=>{active=false}
  },[token])
  return error?<p>Dependency data unavailable.</p>:graph?.nodes.length?<Infrastructure services={graph.nodes} edges={graph.edges} targets={[]} token={token} affected={affected}/>:graph?<p>No mapped services.</p>:<Skeleton/>
}

export default function Infrastructure({services,edges,targets,token,affected=[],alerts={}}:{
  services:Service[];edges:TopologyEdge[];targets:TargetHealth[];token:string;affected?:string[];alerts?:Record<string,string>
}){
  const lite=useLite()
  const [flat,setFlat]=useState(false),[failed,setFailed]=useState(false),[reset,recenter]=useState(0)
  const fail=useCallback(()=>setFailed(true),[])
  const [id,choose]=useState('')
  const selected=services.find(s=>s.id===id)??services.find(s=>affected.includes(s.name))
  const [point,setPoint]=useState<{id:string;row?:MetricPoint}>()
  useEffect(()=>{
    if(!selected)return
    let active=true
    request<{items:MetricPoint[]}>('/services/'+selected.id+'/metrics?limit=1',token)
      .then(r=>{if(active)setPoint({id:selected.id,row:r.items[0]})},()=>{if(active)setPoint({id:selected.id})})
    return ()=>{active=false}
  },[selected,token])
  const row=point?.id===selected?.id?point?.row:undefined
  const chips=services.map(s=>{
    const health=targetStatus(s,targets),level=alerts[s.id],linked=affected.includes(s.name)
    const dim=health==='Down'
    return {name:s.name,selected:s===selected,dim,pulse:!!level&&!dim,color:dim?'#475569':level?['CRITICAL','HIGH'].includes(level)?'#ff4868':'#ffb742':linked?'#bb88ff':health==='Up'?'#22e7ae':'#8794ad'}
  })
  const links=edges.map(e=>{
    const from=services.findIndex(s=>s.id===e.source_service_id),to=services.findIndex(s=>s.id===e.target_service_id)
    return {from,to,idle:chips[from]?.dim||chips[to]?.dim,color:selected?.id===e.source_service_id?'#43e6ff':selected?.id===e.target_service_id?'#ba90ff':alerts[e.source_service_id]||alerts[e.target_service_id]?'#ff738a':e.is_critical?'#fcb863':'#527dd9'}
  })
  const two=flat||lite||failed
  return <div className="atlas">
    <div className="atlas-bar">
      <Button aria-pressed={two} onClick={()=>setFlat(true)}>2D</Button>
      <Button aria-pressed={!two} disabled={lite||failed} onClick={()=>setFlat(false)}>3D</Button>
      <Button aria-label="Reset camera" onClick={()=>recenter(reset+1)}><RotateCcw size={15}/></Button>
      <select aria-label="Inspect service" value={selected?.id??''} onChange={e=>choose(e.target.value)}><option value="">Inspect service</option>{services.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select>
    </div>
    <Suspense fallback={<Skeleton label="Loading topology"/>}>
      {two?<Flat key={reset} services={services} edges={edges} targets={targets} highlighted={services.filter(s=>affected.includes(s.name)||alerts[s.id]||s===selected).map(s=>s.id)}/>:<Scene key={reset} chips={chips} links={links} fail={fail} select={i=>choose(services[i].id)}/>}
    </Suspense>
    <small>{failed?'WebGL unavailable · 2D view':two?'Drag to pan · Scroll to zoom':'Drag to orbit · Right-drag to pan · Illustrative flow'}</small>
    {selected&&<div className="inspection"><a href={'/services/'+selected.id}>{selected.name} ↗</a> {alerts[selected.id]|| (affected.includes(selected.name)?'Linked evidence':targetStatus(selected,targets))}
      <p>Latest p99 {row?.p99_ms==null?'—':row.p99_ms.toFixed(1)+' ms'} · Errors {row?.error_rate==null?'—':(100*row.error_rate).toFixed(2)+'%'}</p>
      {edges.filter(e=>[e.source_service_id,e.target_service_id].includes(selected.id)).map(e=><div key={e.source_service_id+e.target_service_id+e.dependency_type} style={{color:e.source_service_id===selected.id?'#65deff':'#c6adff'}}>{services.find(s=>s.id===e.source_service_id)?.name} → {services.find(s=>s.id===e.target_service_id)?.name} · {e.dependency_type}{e.last_observed_at?' · Traced '+e.last_observed_at:''}</div>)}
    </div>}
  </div>
}
