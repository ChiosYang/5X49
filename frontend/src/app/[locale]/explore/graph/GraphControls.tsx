"use client";
import { useState } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import type { FilmNode } from "@/lib/global-graph";

export const control = "focus-ring min-h-11 max-w-full rounded-control border border-line-strong bg-surface-raised px-3 py-2 text-sm text-ink";

export function Picker({ label, value, onChange }: {label:string; value:string; onChange:(id:string,name:string)=>void}) {
  const t = useTranslations("GlobalGraph");
  const [query,setQuery] = useState("");
  const {data,error} = useSWR<{films:FilmNode[]}>("/api/graph/films?"+new URLSearchParams({q:query}));
  return <fieldset className="grid min-w-0 gap-2"><legend className="mb-2 font-semibold">{label}</legend>
    <input className={control} aria-label={t("searchFor",{label})} maxLength={80} value={query} placeholder={t("search")} onChange={e=>setQuery(e.target.value)}/>
    <select className={control} aria-label={label} value={value} onChange={e=>onChange(e.target.value,e.target.selectedOptions[0].text)}>
      <option value="">{t("choose")}</option>
      {value && !data?.films.some(f=>f.id===value) && <option value={value}>{value}</option>}
      {data?.films.map(f=><option key={f.id} value={f.id}>{f.display_label}{f.release_year ? " ("+f.release_year+")" : ""}</option>)}
    </select>{error && <span role="alert">{t("error")}</span>}</fieldset>;
}
