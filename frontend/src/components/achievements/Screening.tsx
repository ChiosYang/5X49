"use client";

import { ArrowUpRight, Check, Sparkles } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import { Link } from "@/i18n/routing";
import { API } from "@/lib/api";
import { screeningSource, type Badge, type BadgePage, type Screening } from "@/lib/achievements";
import { rememberFilmReturn } from "@/lib/navigation-context";
import { StateMessage } from "@/components/ui/Feedback";
import type { HallActions } from "./Achievements";
import { Poster, usePosterMemory } from "./PosterWall";
import styles from "./achievements.module.css";

type LineupProps = {
  item: Screening;
  openMemory?: (id: string) => void;
  trigger?: string;
};

export function Lineup({ item, openMemory, trigger }: LineupProps) {
  const t = useTranslations("Achievements.curated");
  const common = useTranslations("Achievements");
  const language = useLocale() === "zh" ? "zh" : "en";
  const url = screeningSource(item.source_url);
  return <>
    <ol className={styles.lineup} aria-label={t("lineup")}>
      {item.members.map(({ name, year, film, status }, index) => {
        const title = name[language], earned = film && trigger === film.film_id;
        const content = <>
          {film ? <Poster film={film} /> :
            <span className={styles.absent} aria-hidden="true">0{index + 1}</span>}
          <strong>{title}</strong>
          <span className={styles.byline} data-status={status}>
            {year && <span>{year}</span>}
            <span>{status === "watched" && <Check size={13} />}{t(status)}</span>
          </span>
          {earned && <span className={styles.trigger}><Sparkles size={12} />{common("trigger")}</span>}
        </>;
        const id = film && openMemory ? "film-link-" + film.film_id : undefined;
        return <li key={index}>
          {film && status === "watched" && openMemory
            ? <button id={id} className="focus-ring" onClick={() => openMemory(film.film_id)}
              aria-label={common("openMemory", { title }) + (earned ? " · " + common("trigger") : "")}>{content}</button>
            : film && status === "available" && film.in_library
              ? <Link id={id} className="focus-ring" href={`/library/${film.film_id}`} prefetch={false}
                onClick={() => rememberFilmReturn(film.film_id)}>{content}</Link>
              : <div>{content}</div>}
        </li>;
      })}
    </ol>
    {item.members.some(m => m.status === "conflict") && <p className={styles.hint}>{t("conflictNote")}</p>}
    <div className={styles.credits}>
      {item.kind === "personal" ? t("chosen", { date: item.reviewed_on }) : <>
        <span>{t("source")} · {url
          ? <a href={url} className="focus-ring" rel="noopener noreferrer" target="_blank">{item.source}<ArrowUpRight size={13} /></a>
          : item.source}</span>
        <span>{t("version", { version: item.version, date: item.reviewed_on })}</span>
      </>}
    </div>
  </>;
}

export function ScreeningDetail({ badge, navigate }: Pick<HallActions, "navigate"> & { badge: Badge }) {
  const t = useTranslations("Achievements");
  const { data, error, mutate } = useSWR<Badge>(API.achievement(badge.id));
  const earned = useSWR<BadgePage>(badge.count ? API.achievementFilms(badge.id, "earned", 3, 0, "", true) : null);
  const items = earned.data?.items ?? [];
  const { openMemory, dialog } = usePosterMemory(items);
  const failed = error || earned.error;
  if (failed || !data?.screening || (badge.count && !earned.data)) {
    return <StateMessage state={failed ? "error" : "loading"}>
      {failed ? <button className="focus-ring underline" onClick={() => {
        void mutate(); void earned.mutate();
      }}>{t("loadError")}</button> : t("loading")}
    </StateMessage>;
  }
  return <section className={styles.programme} aria-label={t("curated.lineup")}>
    <div className={styles.titleRow}>
      <h3>{t("curated.lineup")}</h3>
      {!!badge.candidate_count && <button className={`focus-ring ${styles.textButton}`}
        onClick={() => navigate({ show: "next", offset: 0 })}>{t("choose")}</button>}
    </div>
    <Lineup item={data.screening} openMemory={openMemory} trigger={items.find(f => f.trigger_viewing_id)?.film_id} />
    {dialog}
  </section>;
}
