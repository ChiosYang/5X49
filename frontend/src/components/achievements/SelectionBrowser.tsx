"use client";

import { useDeferredValue, useState } from "react";
import { ArrowRight, Check, ChevronLeft, ChevronRight, Search, X } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import { API } from "@/lib/api";
import type { Badge, Screening, SelectableFilm } from "@/lib/achievements";
import { StateMessage } from "@/components/ui/Feedback";
import { useBadgeText } from "./badgeText";
import { Poster } from "./PosterWall";
import { Lineup } from "./Screening";
import styles from "./achievements.module.css";

type Page<T> = { items: T[]; total: number };
type ReplacementProps = { current: Badge[]; replace: string; setReplace: (id: string) => void };

export function Replacement({ current, replace, setReplace }: ReplacementProps) {
  const t = useTranslations("Achievements.libraryPins");
  const describe = useBadgeText();
  return <>
    <p>{t("replaceNote")}</p>
    <select className={`focus-ring ${styles.select}`} aria-label={t("replace")}
      value={replace} onChange={event => setReplace(event.target.value)}>
      <option value="">{t("replace")}</option>
      {current.map(b => <option key={b.id} value={b.id}>{describe(b).name}</option>)}
    </select>
  </>;
}

export function Pages({ offset, total, size = 6, change }: {
  offset: number; total: number; size?: number; change: (value: number) => void;
}) {
  const t = useTranslations("Achievements");
  if (!offset && total <= size) return null;
  return <div className={styles.actions}>
    <button className={`focus-ring ${styles.circle}`} disabled={!offset} aria-label={t("prevPage")}
      onClick={() => change(offset >= total ? 0 : offset - size)}><ChevronLeft /></button>
    <span className={styles.hint}>{total > offset ? offset + 1 : 0}–{Math.min(total, offset + size)} / {total}</span>
    <button className={`focus-ring ${styles.circle}`} disabled={offset + size >= total} aria-label={t("nextPage")}
      onClick={() => change(offset + size)}><ChevronRight /></button>
  </div>;
}

export function ScreeningBrowser({ open, adopt, syncing, busy, ...replacement }: ReplacementProps & {
  open: (id: string) => void; adopt: (id: string, revision: string, replace: string | null) => void;
  syncing: boolean; busy: boolean;
}) {
  const t = useTranslations("Achievements");
  const language = useLocale() === "zh" ? "zh" : "en";
  const [offset, setOffset] = useState(0);
  const { data, error, mutate } = useSWR<Page<Screening> & { revision: string }>(API.screenings(offset));
  if (error || !data) return <StateMessage state={error ? "error" : "loading"}>
    {error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> : t("loading")}
  </StateMessage>;
  return <>
    <p>{t(data.total ? "curated.intro" : "curated.noLists")}</p>
    {replacement.current.length >= 6 && data.items.some(item => item.suggestion_id && item.count < item.goal) &&
      <Replacement {...replacement} />}
    {data.items.map(item => {
      const title = item.name[language];
      const swap = replacement.current.length >= 6 && item.count < item.goal;
      return <section className={styles.programme} key={item.badge_id ?? title} aria-label={title}>
        <div className={styles.titleRow}>
          <h3>{title} <span>{item.count} / {item.goal}</span></h3>
          {item.badge_id && <button className={`focus-ring ${styles.textButton}`}
            onClick={() => open(item.badge_id!)}>{t("curated.open")} <ArrowRight size={14} /></button>}
        </div>
        <Lineup item={item} />
        {syncing && !item.badge_id && item.members.every(m => m.film) && <p>{t("libraryPins.syncing")}</p>}
        {item.suggestion_id && <button className={`focus-ring ${styles.textButton}`}
          disabled={busy || (swap && !replacement.replace)}
          onClick={() => adopt(item.suggestion_id!, data.revision, swap ? replacement.replace : null)}>
          {t("libraryPins.adopt")} <ArrowRight size={14} />
        </button>}
      </section>;
    })}
    <Pages offset={offset} total={data.total} size={3} change={setOffset} />
  </>;
}

export function TripleBill({ busy, confirm, revision, ...replacement }: ReplacementProps & {
  busy: boolean; revision: string; confirm: (ids: string[], revision: string, replace: string | null) => Promise<boolean>;
}) {
  const t = useTranslations("Achievements");
  const [text, setText] = useState("");
  const query = useDeferredValue(text.trim());
  const [offset, setOffset] = useState(0);
  const [chosen, setChosen] = useState<SelectableFilm[]>([]);
  const [basedOn, setBasedOn] = useState(revision);
  const { data, error, mutate } = useSWR<Page<SelectableFilm>>(API.screeningFilms(query, offset));
  const full = chosen.length === 3;
  const mustReplace = full && replacement.current.length >= 6 && !chosen.every(f => f.watched);
  function toggle(film: SelectableFilm) {
    if (!chosen.length) setBasedOn(revision);
    setChosen(previous => previous.some(f => f.film_id === film.film_id)
      ? previous.filter(f => f.film_id !== film.film_id) : [...previous, film].slice(0, 3));
  }

  return <div className={styles.builder}>
    <p>{t("curated.choice")}</p>
    <label className={styles.filmSearch}>
      <Search size={16} />
      <input className="focus-ring" type="search" value={text} maxLength={80} aria-label={t("curated.search")}
        placeholder={t("curated.search")} onChange={event => { setOffset(0); setText(event.target.value); }} />
    </label>
    {!!chosen.length && <div className={styles.selected}>
      {chosen.map(film => <button key={film.film_id} disabled={busy} className="focus-ring"
        aria-label={t("curated.remove", { name: film.title })} onClick={() => toggle(film)}>
        <span>{film.title}</span><X size={14} /></button>)}
    </div>}
    {error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button>
      : !data || query !== text.trim() ? <StateMessage state="loading">{t("loading")}</StateMessage> :
      <>
        {!data.total && <StateMessage>{t("curated.none")}</StateMessage>}
        <div className={styles.picker}>
          {data.items.map(film => {
            const active = chosen.some(f => f.film_id === film.film_id);
            return <button className="focus-ring" type="button" key={film.film_id} onClick={() => toggle(film)}
              aria-label={t("curated.select", { name: film.title })} aria-pressed={active} disabled={busy || (full && !active)}>
              <Poster film={film} />
              <span>
                <strong>{film.title}</strong>
                <small>{[film.year, film.watched && t("curated.watched")].filter(Boolean).join(" · ")}</small>
              </span>
              {active && <Check size={17} />}
            </button>;
          })}
        </div>
        <Pages total={data.total} offset={offset} change={setOffset} />
      </>}
    {mustReplace && <Replacement {...replacement} />}
    <div className={styles.confirmBill}>
      {full && <p>{t("curated.confirmation")}</p>}
      <button className={`focus-ring ${styles.primaryButton}`} disabled={!full || busy || (mustReplace && !replacement.replace)}
        onClick={async () => {
          const stale = await confirm(chosen.map(f => f.film_id), basedOn, mustReplace ? replacement.replace : null);
          if (stale) setChosen([]);
        }}>{t("curated.submit", { count: chosen.length })}</button>
    </div>
  </div>;
}
