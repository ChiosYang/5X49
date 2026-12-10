"use client";
import { useState } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import type { WorkflowRunView } from "@/types/movie";
export default function BatchProgress({id}:{id:string}) {
  const t=useTranslations("GlobalGraph");
  const {data,error,mutate}=useSWR<WorkflowRunView>("/api/workflows/"+encodeURIComponent(id),{refreshInterval:d=>
    d&&["queued","running"].includes(d.status)?1500:0});
  const [busy,setBusy]=useState(false),[issue,setIssue]=useState(false);
  async function act(action:string) {
    setBusy(true);setIssue(false);
    try{const r=await fetch("/api/workflows/"+encodeURIComponent(id)+"/"+action,{method:"POST"});
      if(!r.ok)throw Error(); await mutate();}catch{setIssue(true);}finally{setBusy(false);}
  }
  if(error||issue)return <p role="alert">{t("error")} <button onClick={()=>{setIssue(false);void mutate();}}>{t("refresh")}</button></p>;
  if(!data)return <p role="status">{t("loading")}</p>;
  if(data.type!=="analysis.genealogy_batch")return null;
  return <section aria-label={t("activity")} className="space-y-3 border border-line p-5"><h2 className="type-section-title">{t("batch")}</h2>
    <p role="status">{t(data.status)} · {data.steps.filter(s=>s.step_key!=="finalize"&&["succeeded","failed"].includes(s.status)).length} / {data.steps.length-1}</p>
    <ul>{data.steps.filter(s=>s.step_key!=="finalize").map(s=><li key={s.id} className="break-words">{s.film_label||s.step_key} · {t(s.status)}
      {s.result_summary&&<span> · {t.has(s.result_summary)?t(s.result_summary):s.result_summary}</span>}</li>)}</ul>
    {["queued","running"].includes(data.status)&&<button className="focus-ring underline" disabled={busy||data.cancel_requested} onClick={()=>act("cancel")}>{t("cancelBatch")}</button>}
    {["failed","cancelled"].includes(data.status)&&<button className="focus-ring underline" disabled={busy} onClick={()=>act("retry")}>{t("retry")}</button>}</section>;
}
