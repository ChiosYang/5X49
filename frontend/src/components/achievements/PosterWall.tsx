"use client";

import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import Image from "next/image";
import useSWR, { mutate as mutateViewing } from "swr";
import { ArrowUpRight, BookOpen, ChevronLeft, ChevronRight, Clapperboard, Plus, Sparkles, Star, X } from "lucide-react";
import { Dialog } from "@/components/ui/Dialog";
import { StateMessage } from "@/components/ui/Feedback";
import { useFilmViewings } from "@/hooks/useFilm";
import { Link } from "@/i18n/routing";
import { API } from "@/lib/api";
import { progressGap, viewingLabel, type Artwork, type Badge, type BadgeFilm, type BadgePage, type Catalog } from "@/lib/achievements";
import { collectionHref } from "@/lib/collections";
import { formatExploreFacetLabel } from "@/lib/explore";
import { rememberFilmReturn } from "@/lib/navigation-context";
import type { HallActions } from "./Achievements";
import { BadgeArt } from "./BadgeArt";
import { useBadgeText, useTasteText } from "./badgeText";
import styles from "./achievements.module.css";

function Rating({ value }: { value: number | null }) {
  const t = useTranslations("Achievements");
  return value ? (
    <span className={styles.stars} aria-label={t("rating", { value })} role="img">
      {[1, 2, 3, 4, 5].map(i => <Star key={i} size={13} fill="currentColor" data-active={i <= value} aria-hidden />)}
    </span>
  ) : <span className={styles.hint}>{t("unrated")}</span>;
}

function PosterImage({ film, large }: { film: Artwork; large: boolean }) {
  const [failed, setFailed] = useState<string[]>([]);
  const sources = large ? [film.poster, film.poster_thumb] : [film.poster_thumb, film.poster];
  const src = sources.find(url => url && !failed.includes(url));
  return src ? (
    <Image unoptimized fill alt="" src={API.baseUrl + src} onError={() => setFailed(old => [...old, src])} />
  ) : (
    <span className={styles.typePoster}>
      <Clapperboard aria-hidden />
      <strong>{film.title}</strong>
      {film.year && <span>{film.year}</span>}
    </span>
  );
}

export function Poster({ film, large = false }: { film: Artwork; large?: boolean }) {
  return <span className={styles.poster} data-swatch={parseInt(film.film_id.slice(-2), 16) % 5}>
    <PosterImage key={film.film_id + film.poster + film.poster_thumb} film={film} large={large} />
  </span>;
}

function ViewingMemory({ film }: { film: BadgeFilm }) {
  const { data, error, mutate } = useFilmViewings(film.film_id);
  const t = useTranslations("Achievements");
  const [chosen, setChosen] = useState(film.viewing?.id);
  if (error || !data) return <StateMessage state={error ? "error" : "loading"}>
    {error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> : t("loading")}
  </StateMessage>;
  const shown = data.find(v => v.id === chosen);
  if (!shown) return <StateMessage>{t("recordGone")}</StateMessage>;
  return <>
    <div className={styles.viewDate}>
      {data.length > 1 ?
        <select className={`focus-ring ${styles.select}`} aria-label={t("occasion")} value={shown.id} onChange={e => setChosen(e.target.value)}>
          {data.map((v, i) => <option key={v.id} value={v.id}>
            {viewingLabel(v.watched_at, v.watched_at_precision, t("unknownDate"))} · {t("entry", { index: i + 1 })}
            {v.id === film.trigger_viewing_id ? " · " + t("trigger") : ""}
          </option>)}
        </select> : <span>{viewingLabel(shown.watched_at, shown.watched_at_precision, t("unknownDate"))}</span>}
      <Rating value={shown.rating ?? null} />
    </div>
    {shown.id === film.trigger_viewing_id && <p className={styles.kicker}><Sparkles size={15} />{t("trigger")}</p>}
    {shown.notes && <blockquote className={styles.quote}>{shown.notes}</blockquote>}
    <div className={styles.actions}>
      <Link className={`focus-ring ${styles.subButton}`} href={`/diary?film=${film.film_id}`}>
        <BookOpen size={15} />{t("diary")}
      </Link>
      {film.in_library && <Link className={`focus-ring ${styles.subButton}`} href={`/library/${film.film_id}`}
        onClick={() => rememberFilmReturn(film.film_id)}>
        {t("film")} <ArrowUpRight size={15} />
      </Link>}
    </div>
  </>;
}

function MemoryDialog({ items, current, setCurrent }: {
  items: BadgeFilm[]; current: number; setCurrent: (n: number) => void;
}) {
  const t = useTranslations("Achievements");
  const film = items[current];
  const close = () => setCurrent(-1);
  return <Dialog open onClose={close} size="lg" glass={false} panelClassName={styles.dialog}
    ariaLabel={t("recall")} closeLabel={t("close")}>
    {!film && <div className="p-10"><p>{t("recordGone")}</p>
      <button className={`focus-ring ${styles.close}`} onClick={close} aria-label={t("close")}><X /></button></div>}
    {film && <div className={styles.memory}>
      <button className={`focus-ring ${styles.close}`} onClick={close} aria-label={t("close")}><X /></button>
      <Poster film={film} large />
      <div className="min-w-0">
        <p className={styles.kicker}><BookOpen size={15}/>{t("recall")}</p>
        <h2>{film.title}</h2>
        <p className={styles.hint}>{film.year} {film.in_library ? "" : t("archive")}</p>
        <ViewingMemory film={film} key={film.film_id}/>
        {items.length > 1 && <div className={styles.actions}>
          <button className={`focus-ring ${styles.circle}`} onClick={() => setCurrent((current + items.length - 1) % items.length)} aria-label={t("prevPoster")}><ChevronLeft /></button>
          <span className={styles.hint}>{current + 1} / {items.length}</span>
          <button className={`focus-ring ${styles.circle}`} onClick={() => setCurrent((current + 1) % items.length)} aria-label={t("nextPoster")}><ChevronRight /></button>
        </div>}
      </div>
    </div>}
  </Dialog>;
}

export function usePosterMemory(items: BadgeFilm[]) {
  const [selected, setSelected] = useState<string>();
  // Keep the open record bound to its Film when a backdated entry reorders the wall.
  useEffect(() => {
    if (!selected) return;
    const refresh = () => { void mutateViewing(API.filmViewings(selected)); };
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [selected]);

  return {
    openMemory: setSelected,
    dialog: selected && <MemoryDialog items={items} current={items.findIndex(item => item.film_id === selected)}
      setCurrent={index => setSelected(items[index]?.film_id)} />,
  };
}

function AlsoAdvances({ film, catalog }: { film: BadgeFilm; catalog: Catalog }) {
  const describe = useBadgeText();
  const t = useTranslations("Achievements.libraryPins");
  const other = catalog.items.find(b => !b.hidden && !b.shelved && !b.unlocked && film.also_advances?.includes(b.id));
  return other ? <span className={styles.also}>{t("also", { name: describe(other).name })}</span> : null;
}

export function FeaturedPosters({ badge, catalog }: { badge: Badge; catalog: Catalog }) {
  const t = useTranslations("Achievements");
  const earned = badge.unlocked;
  // Use just the featured collection. Graph endpoints and locked hints stay in their own detail views.
  const count = badge.hidden || badge.id === "A11" ? 0 : (earned ? badge.film_count : badge.candidate_count) ?? 0;
  const { data, error, isLoading } = useSWR<BadgePage>(
    count ? API.achievementFilms(badge.id, earned ? "earned" : "next", 3, 0, "", earned,
      catalog.has_preferences || catalog.items.some(b => b.kind)) : null,
    { revalidateOnFocus: true }
  );
  const films = data?.items ?? [];
  const { openMemory, dialog } = usePosterMemory(films);
  if (!data && isLoading) {
    return <div className={styles.showcase} aria-hidden="true">
      {Array.from({ length: Math.min(3, count) }, (_, i) => (
        <span key={i}><span className={styles.poster} /><span className={styles.showcaseTitle}>&nbsp;</span></span>
      ))}
    </div>;
  }
  if (error || !films.length) return <BadgeArt badge={badge} />;

  return <>
    <div className={styles.showcase} role="group" aria-label={t(earned ? "watched" : "choose")}>
      {films.map(film => {
        const card = <><Poster film={film} /><span className={styles.showcaseTitle}>{film.title}</span>
          {!earned && <AlsoAdvances film={film} catalog={catalog} />}</>;
        return earned ?
          <button className="focus-ring" key={film.film_id} aria-label={t("openMemory", { title: film.title })}
            onClick={() => openMemory(film.film_id)}>{card}</button> :
          <Link className="focus-ring" key={film.film_id} href={`/library/${film.film_id}`} prefetch={false}
            id={`film-link-${film.film_id}`} aria-label={film.title} onClick={() => rememberFilmReturn(film.film_id)}>{card}</Link>;
      })}
    </div>
    {dialog}
  </>;
}

function Regions({ film, badge }: { film: BadgeFilm; badge: Badge }) {
  const locale = useLocale();
  if (badge.group !== "world") return null;
  return <span className={styles.regions}>
    {film.countries.map(code => formatExploreFacetLabel("country", code, code, locale)).join(" · ")}
  </span>;
}

export default function PosterWall({ badge, query, navigate, catalog }: Pick<HallActions, "query" | "navigate" | "catalog"> & { badge: Badge }) {
  const t = useTranslations("Achievements");
  const locale = useLocale();
  const taste = useTasteText();
  const choosing = query.show === "next";
  const byDecade = badge.kind === "eras" || badge.kind === "signature";
  const advancing = Boolean(badge.milestone?.active_goal && !badge.milestone.waiting);
  const gap = (!badge.unlocked || advancing) && !!badge.candidate_count;
  const limit = query.show === "summary" ? (gap ? 4 : 5) : choosing ? 3 : 20;
  const { data, error, mutate } = useSWR<BadgePage>(
    API.achievementFilms(badge.id, choosing ? "next" : "earned", limit, query.offset, query.country,
      query.show === "summary", catalog.has_preferences || catalog.items.some(b => b.kind), byDecade ? query.decade : ""),
    { revalidateOnFocus: true }
  );
  const { openMemory, dialog } = usePosterMemory(data?.items ?? []);

  if (error || !data) return <StateMessage state={error ? "error" : "loading"}>
    {error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> : t("loading")}
  </StateMessage>;
  const slot = gap && query.show === "summary";
  const { films: missing, eras } = progressGap(badge);
  const left = eras ? (missing ? t("curated.eraAndFilms", { films: missing, eras }) : t("curated.eraOnly", { count: eras }))
    : advancing && badge.milestone?.active_goal
      ? t(badge.kind === "eras" ? "libraryPins.milestoneRemainingEras" : "libraryPins.milestoneRemaining", {
        count: missing, goal: badge.milestone.active_goal,
      })
    : badge.id === "A19" ? t("echoRemaining")
    : t(badge.kind === "eras" ? "libraryPins.remainingEras"
      : badge.id === "A06" || badge.id === "A16" ? "countriesLeft"
      : badge.id === "A17" ? "reviewsLeft"
      : badge.id === "A18" ? "rewatchGapLeft"
      : "remaining", { count: missing });
  const toDetail = () => navigate({ show: "summary", offset: 0 });
  const browse = badge.director ? collectionHref({ kind: "director", key: badge.director.id }) : "/explore";
  return (
    <section className={styles.wall} aria-label={t(choosing ? "choose" : "watched")}>
      <div className={styles.titleRow}>
        <h3>{t(choosing ? "choose" : badge.id === "A12" || badge.id === "A18" ? "rewatch" : "watched")}
          {byDecade && query.decade && " · " + formatExploreFacetLabel("decade", query.decade, query.decade, locale)}</h3>
        {query.show !== "summary" ? <button onClick={toDetail} className={`focus-ring ${styles.textButton}`}>{t("detail")}</button>
          : <span className={styles.hint}>{badge.unlocked && !advancing ? t("watchOrder") : left}</span>}
      </div>
      {choosing && !!eras && <p className={styles.hint}>{left}</p>}
      {!choosing && (query.country || Object.keys(data.regions).length > 1) && (
        <select className={`focus-ring mb-4 ${styles.select}`} aria-label={t("filterCountry")} value={query.country}
          onChange={e => navigate({ show: "earned", country: e.target.value, offset: 0 })}>
          <option value="">{t("allCountries")}</option>
          {Object.entries(data.regions).map(([code, count]) => <option key={code} value={code}>
            {formatExploreFacetLabel("country", code, code, locale)} · {count}
          </option>)}
        </select>
      )}
      <div className={choosing ? styles.choices : styles.films}>
        {data.items.map(film => choosing ?
          <Link key={film.film_id} href={`/library/${film.film_id}`} prefetch={false}
            id={`film-link-${film.film_id}`} onClick={() => rememberFilmReturn(film.film_id)}
            className={`focus-ring ${styles.ticket}`}>
            <Poster film={film} />
            <span className={styles.caption}>{film.title} <ArrowUpRight size={16} /></span>
            <AlsoAdvances film={film} catalog={catalog} />
            {film.preference && <span className={styles.also}>{taste(film.preference)}</span>}
            <Regions film={film} badge={badge} />
          </Link> :
          <button key={film.film_id} id={`film-link-${film.film_id}`} className={`focus-ring ${styles.ticket}`}
            onClick={() => openMemory(film.film_id)}
            aria-label={t("openMemory", { title: film.title }) + (film.trigger_viewing_id ? " · " + t("trigger") : "")}>
            <span className={styles.print} data-trigger={!!film.trigger_viewing_id}>
              <Poster film={film} />
            </span>
            <span className={styles.caption}>
              {film.title}
              {film.trigger_viewing_id && <span className={styles.trigger}><Sparkles size={12} />{t("trigger")}</span>}
            </span>
            {film.viewing && <span className={styles.stub}>
              {viewingLabel(film.viewing.watched_at, film.viewing.precision, t("unknownDate"))}
              <Rating value={film.viewing.rating} />
            </span>}
            {film.viewing_count > 1 && <span className={styles.hint}>{t("times", { count: film.viewing_count })}</span>}
            <Regions film={film} badge={badge} />
          </button>
        )}
        {slot && <button className={`focus-ring ${styles.emptySlot}`} onClick={() => navigate({ show: "next", offset: 0 })}>
          <Plus size={28} /><strong>{t("choose")}</strong><span>{t("options", { count: badge.candidate_count ?? 0 })}</span>
        </button>}
      </div>
      {query.show === "summary" && data.next_offset !== null &&
        <button className={`focus-ring ${styles.textButton}`} onClick={() => navigate({ show: "earned", offset: 0 })}>{t("showAll", { count: data.total })}</button>}
      {query.show !== "summary" && (query.offset > 0 || data.next_offset !== null) &&
        <div className={styles.actions}>
          <button className={`focus-ring ${styles.circle}`} aria-label={t("prevPage")} disabled={!query.offset}
            onClick={() => navigate({ offset: query.offset >= data.total ? 0 : Math.max(0, query.offset - limit) }, true)}><ChevronLeft /></button>
          <span className={styles.hint}>{data.items.length ? query.offset + 1 : 0}–{query.offset + data.items.length} / {data.total}</span>
          <button className={`focus-ring ${styles.circle}`} aria-label={t("nextPage")} disabled={data.next_offset == null}
            onClick={() => navigate({ offset: data.next_offset ?? 0 }, true)}><ChevronRight /></button>
        </div>}
      {!badge.unlocked && !gap && <p className={styles.empty}>
        {t("noCandidate")} <Link href={browse} className="focus-ring underline">{t(badge.director ? "directorCollection" : "explore")}</Link>
      </p>}
      {choosing && data.total === 0 && badge.unlocked &&
        <button className={`focus-ring ${styles.textButton}`} onClick={toDetail}>{t("fullCollection")}</button>}
      {dialog}
    </section>
  );
}
