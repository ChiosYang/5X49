"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { Link } from "@/i18n/routing";
import { recordAchievementPath } from "@/lib/achievement-writes";
import { graphQuery, graphRelations, positions, sourceFallback, type Edge, type FilmNode, type Neighbourhood, type Paths } from "@/lib/global-graph";
import BatchPanel from "./BatchPanel";

import { Picker, control } from "./GraphControls";

const card = "min-w-0 border-t border-line-strong pt-5";

function Evidence({edge}:{edge:Edge}) {
  const t=useTranslations("GlobalGraph"), g=useTranslations("FilmGraph");
  const sources=edge.source_kinds.map(s=>g("sourceKinds."+s)).join(" · ");
  return <span className="text-sm text-ink-muted">{t(edge.tier==="reviewed"?"accepted":edge.tier)} · {sources || t(sourceFallback(edge.tier))} · {t("evidence",{count:edge.active_evidence_count})}
    {edge.active_evidence_count>0 && " · "+t("stances",edge.evidence_summary.stances)}</span>;
}

function FilmName({node}:{node:FilmNode}) {
  const title=node.display_label+(node.release_year ? " ("+node.release_year+")" : "");
  return node.href ? <Link href={node.href} className="focus-ring underline underline-offset-4">{title}</Link> : <span>{title}</span>;
}

function Atlas({graph,expand,onReady}:{graph:Neighbourhood;expand:(id:string)=>void;onReady:(el:HTMLElement|null,id:string)=>void}) {
  const t=useTranslations("GlobalGraph"), g=useTranslations("FilmGraph");
  const [zoom,setZoom]=useState(1);
  const title=useRef<HTMLHeadingElement>(null);
  useEffect(()=>onReady(title.current,graph.seed_id),[graph.seed_id,onReady]);
  const coords=positions(graph.nodes,graph.seed_id);
  const byId=new Map(graph.nodes.map(n=>[n.id,n]));
  return <section className={card} aria-label={t("atlas")}>
    <h2 ref={title} tabIndex={-1} className="type-section-title focus-ring">{byId.get(graph.seed_id)?.display_label}</h2>
    <p className="type-meta mt-2">{t("counts",{nodes:graph.nodes.length,edges:graph.edges.length})}</p>
    <div className="my-3 flex flex-wrap gap-2"><button className={control} onClick={()=>setZoom(Math.min(2,zoom+.25))}>{t("zoomIn")}</button>
      <button className={control} onClick={()=>setZoom(Math.max(.5,zoom-.25))}>{t("zoomOut")}</button>
      <button className={control} onClick={()=>setZoom(1)}>{t("reset")}</button></div>
    <svg viewBox={[(660-660/zoom)/2,(400-400/zoom)/2,660/zoom,400/zoom].join(" ")} className="w-full border border-line bg-surface" aria-label={t("atlas")}>
      {graph.edges.map(e=>{const a=coords.get(e.subject_id)!,b=coords.get(e.object_id)!;
        return <line key={e.id} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={e.tier==="reviewed"?"var(--color-ink)":"var(--color-ink-muted)"} strokeDasharray={e.tier==="proposal"?"5 4":undefined}/>;})}
      {graph.nodes.map(n=>{const p=coords.get(n.id)!, root=n.id===graph.seed_id;
        return <g key={n.id} transform={`translate(${p.x} ${p.y})`} role="button" tabIndex={0}
          aria-label={t("centerOn",{name:n.display_label})} className="group cursor-pointer focus:outline-none"
          onClick={()=>expand(n.id)} onKeyDown={e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();expand(n.id);}}}>
          <title>{n.display_label}</title><circle r={root?13:9} fill={n.entity_type==="film"?"var(--color-ink)":"var(--color-surface-raised)"}
            stroke="var(--color-ink-muted)" className="group-focus-visible:stroke-[5]"/><text y={root?30:24} textAnchor="middle" fontSize={13}
            fill="var(--color-ink)" stroke="var(--color-surface)" strokeWidth={3} paintOrder="stroke">{Array.from(n.display_label).slice(0,16).join("")}</text></g>;})}
    </svg>
    <h3 className="mt-5 font-semibold">{t("list")}</h3>
    {graph.edges.length===0 && <p>{t("insufficient_graph_data")}</p>}
    <ul className="divide-y divide-line">{graph.edges.map(e=><li className="flex flex-wrap items-center gap-2 py-3" key={e.id}>
      <FilmName node={byId.get(e.subject_id)!}/><span>→ {g("relationsMap."+e.relation)} →</span><FilmName node={byId.get(e.object_id)!}/>
      <Evidence edge={e}/>{[e.subject_id,e.object_id].filter(id=>id!==graph.seed_id).map(id=><button key={id} className={control}
        onClick={()=>expand(id)}>{t("centerOn",{name:byId.get(id)!.display_label})}</button>)}</li>)}</ul>
  </section>;
}

export default function GraphExplorer() {
  const t=useTranslations("GlobalGraph"), g=useTranslations("FilmGraph"), params=useSearchParams();
  const focusTarget=useRef("");
  const focusExpanded=useCallback((el:HTMLElement|null,id:string)=>{
    if(focusTarget.current===id){el?.focus({preventScroll:true});focusTarget.current="";}
  },[]);
  const pick=(key:string,fallback="")=>params.get(key)||fallback;
  const change=(values:Record<string,string>)=>{const u=new URL(window.location.href);for(const [k,v] of Object.entries(values)){
    if(v)u.searchParams.set(k,v);else u.searchParams.delete(k);} window.history.replaceState(null,"",u);};
  const a=pick("a"), b=pick("b"), seed=pick("seed",a), mode=pick("mode","reviewed"), relation=pick("relation"), hops=pick("hops","1");
  const graph=useSWR<Neighbourhood>(seed?"/api/graph/explore?"+graphQuery(mode,relation,{seed_id:seed,hops}):null);
  const queryKey="/api/graph/path?"+graphQuery(mode,relation,{from_film_id:a,to_film_id:b,max_hops:pick("depth","4")});
  const pathKey=a&&b&&a!==b&&pick("find")==="1"?queryKey:null;
  const path=useSWR<Paths>(pathKey);
  // Reading a shared URL, restoring Back or revalidating SWR never earns a badge.
  const requested=useRef<string | null>(null);
  const [recordFailed,setRecordFailed]=useState(false);
  const record=useCallback((result:Paths)=>{
    void recordAchievementPath(result).catch(()=>setRecordFailed(true));
  },[]);
  useEffect(()=>{
    if (!requested.current) return;
    if (requested.current!==pathKey) {requested.current=null;return;}
    // A manual retry retains the previous SWR error until the new response arrives.
    if (path.isValidating) return;
    if (path.error) {requested.current=null;return;}
    if (path.data) {
      requested.current=null;
      record(path.data);
    }
  },[pathKey,path.data,path.error,path.isValidating,record]);
  const find=()=>{
    setRecordFailed(false);
    if (pathKey && path.data && !path.error && !path.isValidating) {
      record(path.data);
      return;
    }
    requested.current=queryKey;
    if (pathKey) void path.mutate();
    else change({find:"1"});
  };
  const fallback=[graph.data,path.data].some(d=>d&&d.source_mode==="facts"&&d.requested_mode!=="facts");
  const loading=graph.isLoading||path.isLoading;
  return <main className="mx-auto grid max-w-6xl gap-8 px-5 pt-32 pb-16 text-ink sm:px-10">
    <header><Link href="/explore" className="focus-ring type-label underline">{t("back")}</Link>
      <h1 className="type-display-editorial mt-4">{t("title")}</h1><p className="mt-3 max-w-2xl text-ink-muted">{t("intro")}</p></header>
    <div className="grid gap-4 sm:grid-cols-2"><Picker label={t("from")} value={a} onChange={id=>change({a:id,seed:"",find:""})}/>
      <Picker label={t("to")} value={b} onChange={id=>change({b:id,find:""})}/></div>
    <div className="flex flex-wrap items-end gap-3">{[
      ["mode",t("sources"),mode,["facts","reviewed","preview"]],["relation",t("relation"),relation,["",...graphRelations]],
      ["hops",t("radius"),hops,["1","2"]],["depth",t("depth"),pick("depth","4"),["1","2","3","4","5","6"]]
    ].map(entry=>{const [key,label,value,items]=entry as [string,string,string,string[]];return <label key={key} className="grid min-w-0 gap-1 text-sm">{label}
      <select className={control} value={value} onChange={e=>change({[key]:e.target.value})}>{items.map(s=><option key={s} value={s}>
        {key==="mode"?t(s):key==="relation"?(s?g("relationsMap."+s):t("all")):s}</option>)}</select></label>;})}
      <button className={control} disabled={!a||!b||a===b} onClick={find}>{t("find")}</button></div>
    {recordFailed && <p role="status" className="text-warning">{t("recordFailed")}</p>}
    <div aria-live="polite">{loading&&t("loading")}{(graph.error||path.error)&&t("error")}
      {fallback&&<p>{t("noKey")}</p>}{(graph.data?.truncated||path.data?.truncated)&&<p>{t("truncated")}</p>}</div>
    {graph.data&&!graph.error&&<Atlas key={graph.data.seed_id} graph={graph.data} onReady={focusExpanded}
      expand={id=>{focusTarget.current=id;change({seed:id});}}/>}
    {path.data&&!path.error&&<section className={card} aria-label={t("paths")}><h2 className="type-section-title">{t("paths")}</h2>
      <p className="my-3 text-ink-muted">{t("scoring")}</p>{path.data.reason&&<p role="status">{t(path.data.reason)}</p>}
      <ol className="grid gap-4">{path.data.paths.map((p,i)=><li key={i} className="border border-line p-4">
        <h3 className="font-semibold">{t("rank",{rank:i+1,cost:p.cost})}</h3><ol className="mt-3 grid gap-3">{p.steps.map((s,j)=><li key={s.edge.id}>
          <p><FilmName node={p.nodes[j]}/> {s.forward?"→":"←"} {g("relationsMap."+s.edge.relation)} {s.forward?"→":"←"} <FilmName node={p.nodes[j+1]}/></p>
          <Evidence edge={s.edge}/><p className="type-meta">{t("factors",{length:s.factors.length,trust:s.factors.trust,hub:s.factors.hub,
            owned:s.factors.owned,watched:s.factors.watched,visible_degree:String(s.factors.visible_degree)+(s.factors.degree_capped?"+":""),cost:s.cost})}</p></li>)}</ol></li>)}</ol></section>}
    <BatchPanel key={pick("collection")+pick("kind")} collection={pick("collection")} kind={pick("kind")}/>
  </main>;
}
