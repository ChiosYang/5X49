"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import { ArrowLeft, Check, ChevronLeft, ChevronRight, Clapperboard, LockKeyhole, RotateCcw, Sparkles, X } from "lucide-react";
import { Link } from "@/i18n/routing";
import { API } from "@/lib/api";
import { refreshAchievements, saveAchievement } from "@/lib/achievement-writes";
import type { Artwork, Badge, BadgePath, DirectorOption } from "@/lib/achievements";
import { rememberFilmReturn } from "@/lib/navigation-context";
import { Dialog } from "@/components/ui/Dialog";
import { StateMessage } from "@/components/ui/Feedback";
import type { HallActions } from "./Achievements";
import { BadgeArt, Progress, Rarity } from "./BadgeArt";
import PosterWall, { Poster } from "./PosterWall";
import styles from "./achievements.module.css";

function DirectorPicker({ badge }: { badge: Badge }) {
  const t = useTranslations("Achievements");
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [candidate, setCandidate] = useState<DirectorOption>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const { data, error, mutate } = useSWR<{ items: DirectorOption[]; next_offset: number | null }>(
    open ? API.achievementDirectors(query, offset) : null
  );
  const label = t(`pins.${badge.id}.director`);
  if (badge.director?.source === "provider") return null;
  const close = () => { if (!busy) { setOpen(false); setFailed(false); setCandidate(undefined); } };
  const bind = async (personId: string | null) => {
    setBusy(true);
    setFailed(false);
    try {
      await saveAchievement(API.achievementDirector(badge.id), { person_id: personId });
      setOpen(false);
      setCandidate(undefined);
      void refreshAchievements();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className={styles.director}>
      <div>
        <h3>{badge.director ? t("bound", { name: badge.director.label }) : t("confirmDirector", { name: label })}</h3>
        {!badge.director && <p>{t("whyBind")}</p>}
      </div>
      <button className={`focus-ring ${styles.subButton}`} onClick={() => setOpen(true)}>
        {t(badge.director ? "change" : "selectDirector")}
      </button>
      <Dialog open={open} onClose={close} ariaLabel={t("selectDirector")} closeLabel={t("close")} glass={false} panelClassName={styles.dialog}>
        <div className={styles.finder}>
          <button className={`focus-ring ${styles.close}`} onClick={close} aria-label={t("close")} disabled={busy}><X /></button>
          <h2>{t("confirmDirector", { name: label })}</h2>
          <p>{t("whyBind")}</p>
          <form onSubmit={e => { e.preventDefault(); setQuery(text.trim()); setOffset(0); setCandidate(undefined); }}>
            <input className="focus-ring" aria-label={t("searchDirector")} placeholder={t("searchDirector")}
              maxLength={80} value={text} onChange={e => setText(e.target.value)} />
            <button className={`focus-ring ${styles.subButton}`}>{t("search")}</button>
          </form>
          {error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> :
            !data ? <StateMessage state="loading">{t("loading")}</StateMessage> :
              <>
                {!data.items.length && <StateMessage>{t("noDirectors")}</StateMessage>}
                {data.items.map(person => (
                  <button className={`focus-ring ${styles.option}`} key={person.id} aria-pressed={candidate?.id === person.id}
                    onClick={() => setCandidate(person)} disabled={busy}>
                    <span>{person.label}<small>{t("representative", { title: person.example, count: person.count })}</small></span>
                    {candidate?.id === person.id && <Check size={18} />}
                  </button>
                ))}
                {(offset > 0 || data.next_offset != null) && <div className={styles.actions}>
                  <button disabled={!offset} className={`focus-ring ${styles.circle}`} aria-label={t("prevPage")}
                    onClick={() => { setOffset(Math.max(0, offset - 12)); setCandidate(undefined); }}><ChevronLeft /></button>
                  <button disabled={data.next_offset == null} className={`focus-ring ${styles.circle}`} aria-label={t("nextPage")}
                    onClick={() => { setOffset(data.next_offset ?? 0); setCandidate(undefined); }}><ChevronRight /></button>
                </div>}
              </>}
          {failed && <p role="alert">{t("directorError")}</p>}
          <div className={styles.actions}>
            <button className={`focus-ring ${styles.primaryButton}`} disabled={!candidate || busy}
              onClick={() => candidate && void bind(candidate.id)}>{t("confirm")}</button>
            {badge.director && <button className={`focus-ring ${styles.subButton}`} disabled={busy} onClick={() => void bind(null)}>{t("unbind")}</button>}
          </div>
        </div>
      </Dialog>
    </section>
  );
}

function PathMemory({ badge }: { badge: Badge }) {
  const t = useTranslations("Achievements");
  const graph = useTranslations("FilmGraph");
  const [verified, setVerified] = useState(false);
  const { data, error, mutate, isValidating } = useSWR<Badge & { path: BadgePath | null }>(
    badge.unlocked ? API.achievement(badge.id) : null, {
      revalidateOnMount: true, revalidateOnFocus: true, dedupingInterval: 0,
      // A previous response may predate a hide on either endpoint.
      onSuccess: () => setVerified(true),
    }
  );
  const path = data?.path;
  return (
    <section className={styles.wall}>
      <div className={styles.titleRow}>
        <h3>{t("connections")}</h3>
        <Link className={`focus-ring ${styles.subButton}`} href="/explore/graph">{t("findPath")}</Link>
      </div>
      {!badge.unlocked ? <p className={styles.lead}>{t("pathRule")}</p> :
        error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> :
          !verified || isValidating || !data ? <StateMessage state="loading">{t("loading")}</StateMessage> :
          !path ? <StateMessage>{t("pathHidden")}</StateMessage> :
          <div className={styles.route}>
            {[path.nodes[0], path.nodes[path.nodes.length - 1]].map((node, i) => {
              const artwork = node.film && <><Poster film={node.film} /><span className={styles.caption}>{node.label}</span></>;
              return node.film?.in_library ?
                <Link key={node.id} style={{ order: 2 * i }} className={`focus-ring ${styles.ticket}`} href={`/library/${node.id}`}
                  id={`film-link-${node.id}`} onClick={() => rememberFilmReturn(node.id)}>{artwork}</Link> :
                <div key={node.id} style={{ order: 2 * i }}>{artwork || node.label}</div>;
            })}
            <ol>
              {path.steps.map((step, i) => <li key={i}>
                {path.nodes[i].label} {step.forward ? "→" : "←"} {graph(`relationsMap.${step.relation}`)} {step.forward ? "→" : "←"} {path.nodes[i+1].label}
              </li>)}
            </ol>
          </div>}
    </section>
  );
}

function HiddenClue() {
  const t = useTranslations("Achievements");
  const [revealed, setRevealed] = useState(false);
  const { data } = useSWR<{ hint_film?: Artwork }>(revealed ? API.achievement("A12") : null);
  const film = data?.hint_film;
  return <section className={styles.clue}>
    <LockKeyhole size={24} />
    {revealed && <p>{t("secretHint")}</p>}
    {revealed && film && <Link href={`/library/${film.film_id}`} prefetch={false}
      className={`focus-ring max-w-40 ${styles.ticket}`} id={`film-link-${film.film_id}`} onClick={() => rememberFilmReturn(film.film_id)}>
      <Poster film={film} /><span className={styles.caption}>{film.title}</span>
    </Link>}
    {revealed ? <Link href="/diary" className={`focus-ring ${styles.subButton}`}>{t("revisit")}</Link> :
      <button className={`focus-ring ${styles.subButton}`} onClick={() => setRevealed(true)}>{t("clue")} <Sparkles size={15} /></button>}
  </section>;
}

export default function BadgeDetail({ badge, ...props }: HallActions & { badge: Badge }) {
  const t = useTranslations("Achievements");
  const locale = useLocale();
  const { query, navigate, catalog, save, saving } = props;
  const [replay, setReplay] = useState(false);
  const title = badge.hidden ? t("secret") : t(`pins.${badge.id}.name`);
  const rule = badge.hidden ? t("lockedHint") : t(`pins.${badge.id}.rule`);
  const worn = catalog.selected === badge.id;
  const date = badge.awarded_at ? new Date(badge.awarded_at).toLocaleDateString(locale) : t("historical");
  const step = (n: number) => {
    const items = catalog.items;
    const index = items.findIndex(b => b.id === badge.id);
    navigate({ badge: items[(index + n + items.length) % items.length].id, show: "summary", offset: 0 }, true);
  };
  const wear = (
    <button className={`focus-ring ${styles.subButton}`} onClick={() => void save({ equipped: worn ? null : badge.id })} disabled={saving}>
      {worn && <Check size={15} />} {t(worn ? "remove" : "wear")}
    </button>
  );
  return <>
    <div className={styles.toolbar}>
      <button className={`focus-ring ${styles.textButton}`} onClick={() => navigate({ badge: "", show: "summary", offset: 0 })}>
        <ArrowLeft size={16} /> {t(query.shelf)}
      </button>
      <div>
        <button aria-label={t("previous")} className={`focus-ring ${styles.circle}`} onClick={() => step(-1)}><ChevronLeft /></button>
        <button aria-label={t("next")} className={`focus-ring ${styles.circle}`} onClick={() => step(1)}><ChevronRight /></button>
      </div>
    </div>
    <section className={styles.banner} data-badge={badge.id} data-earned={badge.unlocked}>
      <BadgeArt id={badge.id} hidden={badge.hidden} />
      <div>
        <p className={styles.kicker}>{t(`groups.${badge.group}`)} <Rarity badge={badge} /></p>
        <h2>{title}</h2>
        <p className={styles.lead}>{rule}</p>
        {badge.unlocked ? <p className={styles.date}><Check size={15} />{t("unlocked")} · {date}</p> :
          !badge.hidden && <Progress badge={badge} />}
      </div>
      <span className={styles.serial} aria-hidden="true">Nº {badge.id.slice(1)}</span>
    </section>
    {badge.group === "directors" && <DirectorPicker badge={badge} />}
    {badge.hidden ? <HiddenClue /> : badge.id === "A11" ? <PathMemory badge={badge} /> :
      badge.group !== "directors" || badge.director ?
        <PosterWall key={query.show + query.offset + query.country} badge={badge} query={query} navigate={navigate} /> : null}
    {(badge.unlocked || worn) && <div className={styles.actions}>
      {badge.unlocked && <button className={`focus-ring ${styles.primaryButton}`} onClick={() => setReplay(true)}>
        <RotateCcw size={16} />{t("replay")}
      </button>}
      {wear}
    </div>}
    <Dialog open={replay && badge.unlocked} ariaLabel={t("replay")} onClose={() => setReplay(false)} closeLabel={t("close")}
      size="lg" glass={false} panelClassName={styles.dialog}>
      <div className={styles.ceremony} data-badge={badge.id}>
        <button aria-label={t("close")} className={`focus-ring ${styles.close}`} onClick={() => setReplay(false)}><X /></button>
        <p className={styles.kicker}><Clapperboard size={17} />{t("celebrate")}</p>
        <BadgeArt id={badge.id} />
        <h2>{title}</h2>
        <Rarity badge={badge} />
        <p>{rule}</p><span className={styles.hint}>{date}</span>
        <div className={styles.actions}>
          <button className={`focus-ring ${styles.primaryButton}`} onClick={() => {
            setReplay(false); navigate({ show: "summary", offset: 0 }, true);
          }}>{t(badge.id === "A11" ? "connections" : "fullCollection")}</button>
          {wear}
        </div>
      </div>
    </Dialog>
  </>;
}
