"use client";
import { useState } from "react";
import { useTranslations } from "next-intl";
import { Dialog } from "@/components/ui/Dialog";
import { Link } from "@/i18n/routing";
import { Picker, control } from "./GraphControls";
import { metadataRequestKey } from "@/lib/film-metadata";

type Selection = {max_films:number; film_ids?:string[]; collection?:{kind:string;key:string}};
type Preview = {film_ids:string[]; labels:Record<string,string>; skipped:string[]; count:number; to_analyze:number;
  model:string|null; provider:string|null; restriction:string|null; preview_hash:string};
export default function BatchPanel({collection,kind}:{collection:string;kind:string}) {
  const t=useTranslations("GlobalGraph");
  const [film,setFilm]=useState(""), [films,setFilms]=useState<Record<string,string>>({});
  const [filmName,setFilmName]=useState("");
  const [budget,setBudget]=useState(8), [busy,setBusy]=useState(false), [error,setError]=useState("");
  const [workflow,setWorkflow]=useState("");
  const [review,setReview]=useState<{data:Preview; selection:Selection; id:string}|null>(null);
  const ids=Object.keys(films), shelf=!!collection&&!!kind;
  async function submit(confirm:boolean) {
    setBusy(true);setError("");
    const selection:Selection=shelf?{max_films:budget,collection:{kind,key:collection}}:{max_films:budget,film_ids:ids};
    try {
      const body=confirm&&review?{...review.selection,preview_hash:review.data.preview_hash,request_id:review.id}:selection;
      const r=await fetch("/api/graph/analysis-batches"+(confirm?"":"/preview"),{
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      const data=await r.json();
      if(!r.ok){const code=data.detail?.code;setError(["analysis_key_missing","batch_preview_changed","batch_budget_exceeded","empty_selection","film_not_in_library"].includes(code)?code:"error");return;}
      if(confirm){setWorkflow(data.workflow_id);setReview(null);}
      else setReview({data,selection,id:metadataRequestKey()});
    }catch{setError("error");}finally{setBusy(false);}
  }
  return <section className="space-y-4 border-t border-line-strong pt-6" aria-label={t("batch")}>
    <h2 className="type-section-title">{t("batch")}</h2><p className="text-ink-muted">{t("batchIntro")}</p>
    {shelf?<p>{t("shelf",{kind,key:collection})}</p>:<>
      <Picker label={t("addFilm")} value={film} onChange={(id,name)=>{setFilm(id);setFilmName(name);}}/>
      <button className={control} disabled={!film||ids.includes(film)||ids.length>=8}
        onClick={()=>{setFilms({...films,[film]:filmName});setFilm("");}}>{t("add")}</button>
      <ul className="space-y-2">{ids.map(id=><li className="break-all" key={id}>{films[id]} <button className={control} aria-label={t("removeFilm",{name:films[id]})}
        onClick={()=>{const next={...films};delete next[id];setFilms(next);}}>{t("remove")}</button></li>)}</ul></>}
    <label className="flex flex-wrap items-center gap-2">{t("budget")} <select className={control} value={budget} onChange={e=>setBudget(Number(e.target.value))}>
      {[1,2,3,4,5,6,7,8].map(n=><option key={n}>{n}</option>)}</select></label>
    <button disabled={busy||(!shelf&&(!ids.length||ids.length>budget))} className={control} onClick={()=>submit(false)}>{t("previewBatch")}</button>
    {error&&!review&&<p role="alert">{t(error)}</p>}
    {workflow&&<Link className="focus-ring block underline" href={"/library/activity?workflow="+encodeURIComponent(workflow)}>{t("activity")}</Link>}
    <Dialog open={!!review} onClose={()=>{if(!busy)setReview(null);}} ariaLabel={t("previewBatch")} closeLabel={t("close")}>
      {review&&<div className="grid gap-4 p-5"><h3 className="type-section-title">{t("previewBatch")}</h3>
        <p>{t("summary",{count:review.data.count,skip:review.data.skipped.length,run:review.data.to_analyze})}</p>
        <p>{t("cost",{model:review.data.model||"—",provider:review.data.provider||"—"})}</p>
        <ul>{review.data.film_ids.map(id=><li key={id}>{review.data.labels[id]||id}{review.data.skipped.includes(id)?" · "+t("skip"):""}</li>)}</ul>
        {review.data.restriction&&<p role="status">{t("analysis_key_missing")}</p>}
        {error&&<p role="alert">{t(error)}</p>}
        <button className={control} disabled={busy||!!review.data.restriction||!review.data.to_analyze} onClick={()=>submit(true)}>{t("confirm")}</button>
        <button className={control} disabled={busy} onClick={()=>setReview(null)}>{t("close")}</button></div>}
    </Dialog></section>;
}
