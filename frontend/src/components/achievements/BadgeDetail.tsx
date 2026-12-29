"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import { ArrowLeft, ArrowUpRight, Check, ChevronLeft, ChevronRight, Clapperboard, LockKeyhole, RotateCcw, Sparkles, X } from "lucide-react";
import { Link } from "@/i18n/routing";
import { API } from "@/lib/api";
import { formatExploreFacetLabel } from "@/lib/explore";
import { refreshAchievements, saveAchievement } from "@/lib/achievement-writes";
import { isScreening, romanTier, type Artwork, type Badge, type BadgePath, type DirectorOption } from "@/lib/achievements";
import { rememberFilmReturn } from "@/lib/navigation-context";
import { Dialog } from "@/components/ui/Dialog";
import { StateMessage } from "@/components/ui/Feedback";
import type { HallActions } from "./Achievements";
import { BadgeArt, Progress, Rarity } from "./BadgeArt";
import { useBadgeText } from "./badgeText";
import PosterWall, { Poster } from "./PosterWall";
import { ScreeningDetail } from "./Screening";
import styles from "./achievements.module.css";

function isFixedDirectorBadge(id: string) {
  return id === "A03" || id === "A04" || id === "A05";
}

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
  const echo = badge.id === "A19";
  return (
    <section className={styles.wall}>
      <div className={styles.titleRow}>
        <h3>{t("connections")}</h3>
        <Link className={`focus-ring ${styles.subButton}`} href="/explore/graph">{t("findPath")}</Link>
      </div>
      {!badge.unlocked ? <p className={styles.lead}>{t(echo ? "echoRule" : "pathRule")}</p> :
        error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> :
          !verified || isValidating || !data ? <StateMessage state="loading">{t("loading")}</StateMessage> :
          !path ? <StateMessage>{t("pathHidden")}</StateMessage> :
          <div className={styles.route}>
            {[path.nodes[0], path.nodes[path.nodes.length - 1]].map((node, i) => {
              const artwork = node.film && <><Poster film={node.film} /><span className={styles.caption}>{node.label}</span></>;
              const linkId = echo ? `path-film-link-${node.id}` : `film-link-${node.id}`;
              return node.film?.in_library ?
                <Link key={node.id} style={{ order: 2 * i }} className={`focus-ring ${styles.ticket}`} href={`/library/${node.id}`}
                  id={linkId} onClick={() => rememberFilmReturn(node.id, linkId)}>{artwork}</Link> :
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

export function ShelfAction({ badge, saving, onChange }: { badge: Badge; saving?: boolean; onChange?: () => void }) {
  const t = useTranslations("Achievements.libraryPins");
  const generic = useTranslations("Achievements");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  async function toggle() {
    setBusy(true);
    setFailed(false);
    try {
      await saveAchievement(API.achievementVisibility(badge.id), { shelved: !badge.shelved });
      await refreshAchievements();
      onChange?.();
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }
  return <>
    <button className={`focus-ring ${styles.textButton}`} onClick={() => void toggle()} disabled={saving || busy}>
      {t(badge.shelved ? "restore" : "shelve")}
    </button>
    {failed && <p role="alert">{generic("writeError")}</p>}
  </>;
}

function MilestoneControls({ badge, navigate, saving }: Pick<HallActions, "navigate" | "saving"> & { badge: Badge }) {
  const t = useTranslations("Achievements.libraryPins");
  const generic = useTranslations("Achievements");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const milestone = badge.milestone;
  if (!milestone) return null;
  const eras = badge.kind === "eras";
  const hasContent = milestone.active_goal !== null || milestone.can_advance || milestone.achieved_goals.length > 0;
  if (!hasContent) return null;

  async function run(action: "advance" | "cancel") {
    setBusy(true);
    setFailed(false);
    try {
      await saveAchievement(API.achievementMilestone(badge.id), { action });
      await refreshAchievements();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return <section className={styles.milestone} aria-label={t("milestoneTitle")}>
    <div className={styles.titleRow}>
      <div>
        <h3>
          {t("milestoneTitle")}
          {milestone.level > 1 && <span className={styles.tierTag}>{t("tierLabel", { tier: romanTier(milestone.level) })}</span>}
        </h3>
        {milestone.active_goal ? (
          <p>{milestone.waiting
            ? t(eras ? "milestoneWaitingEras" : "milestoneWaiting", { goal: milestone.active_goal })
            : t(eras ? "milestoneActiveEras" : "milestoneActive", { count: badge.count ?? 0, goal: milestone.active_goal })}</p>
        ) : milestone.can_advance && milestone.next_goal ? (
          <p>{t(eras ? "milestoneOfferEras" : "milestoneOffer", { goal: milestone.next_goal })}</p>
        ) : (
          <p>{t(eras ? "milestoneReachedEras" : "milestoneReached", { goals: milestone.achieved_goals.join(" · ") })}</p>
        )}
      </div>
      <div className={styles.themeActions}>
        {milestone.active_goal && !milestone.waiting && !!badge.candidate_count && (
          <button className={`focus-ring ${styles.subButton}`} onClick={() => navigate({ show: "next", offset: 0 })}>
            {generic("choose")} <ArrowUpRight size={15} />
          </button>
        )}
        {milestone.active_goal && (
          <button className={`focus-ring ${styles.textButton}`} disabled={busy || saving} onClick={() => void run("cancel")}>
            {t("milestoneCancel")}
          </button>
        )}
        {!milestone.active_goal && milestone.can_advance && milestone.next_goal && (
          <button className={`focus-ring ${styles.subButton}`} disabled={busy || saving} onClick={() => void run("advance")}>
            {t(eras ? "milestoneAdvanceEras" : "milestoneAdvance", { goal: milestone.next_goal })}
          </button>
        )}
      </div>
    </div>
    {milestone.active_goal && <Progress badge={badge} />}
    {failed && <p role="alert">{generic("writeError")}</p>}
  </section>;
}

function ThemeControls({ badge, catalog, save, saving, navigate, query }: HallActions & { badge: Badge }) {
  const locale = useLocale();
  const t = useTranslations("Achievements.libraryPins");
  const tracking = catalog.tracked === badge.id;
  const eras = badge.kind === "eras";
  const signature = badge.kind === "signature";
  const curated = useTranslations("Achievements.curated");
  const goal = badge.goal ?? 0;
  const missing = Math.max(0, goal - (badge.count ?? 0));
  return <div className={styles.theme}>
    {badge.needs_confirmation ? <p>{t("needsConfirmation")}</p> :
      badge.waiting && !isScreening(badge.kind) && <p>{signature ? curated("signatureWait")
        : t(eras ? "waitEras" : "waitReason", { missing, available: badge.option_count ?? 0 })}</p>}
    <div className={styles.titleRow}>
      <details className={styles.reason}>
        <summary className="focus-ring">{t("explain")}</summary>
        <p>{isScreening(badge.kind) ? curated("frozen") : signature ? curated("signatureNote") :
          badge.kind === "combo" ? curated("comboNote", { initial: badge.initial_size ?? 0, goal }) :
            t(eras ? "eraReason" : "reason", { initial: badge.initial_size ?? 0, goal })}</p>
        {!!badge.outside && <p>{t("outside", { count: badge.outside })}</p>}
      </details>
      <div className={styles.themeActions}>
        {!badge.unlocked && !badge.shelved && (!badge.waiting || tracking) &&
          <button className={`focus-ring ${styles.subButton}`} disabled={saving}
            onClick={() => void save({ tracked: tracking ? null : badge.id })}>
            {t(tracking ? "untrack" : "track")}
          </button>}
        <ShelfAction badge={badge} saving={saving} />
      </div>
    </div>
    <MilestoneControls badge={badge} navigate={navigate} saving={saving} />
    {(eras || signature) && !!badge.covered?.length && <div className={styles.groups} role="group" aria-label={t("eraList")}>
      {badge.covered.map(year => <button key={year} className="focus-ring" aria-pressed={query.decade === year}
        onClick={() => navigate({ show: "earned", offset: 0, decade: query.decade === year ? "" : year })}>
        {formatExploreFacetLabel("decade", year, year, locale)}</button>)}
    </div>}
  </div>;
}

export default function BadgeDetail({ badge, ...props }: HallActions & { badge: Badge }) {
  const t = useTranslations("Achievements");
  const locale = useLocale();
  const { query, navigate, catalog, save, saving } = props;
  const [replay, setReplay] = useState(false);
  const describe = useBadgeText();
  const { name: title, rule } = describe(badge);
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
  const fixedDirector = !badge.kind && isFixedDirectorBadge(badge.id);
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
      <BadgeArt badge={badge} />
      <div>
        <p className={styles.kicker}>
          {badge.kind ? t("libraryPins.personalTab") : t(`groups.${badge.group}`)} <Rarity badge={badge} />
          {badge.milestone && badge.milestone.level > 1 && (
            <span className={styles.tierTag}>{t("libraryPins.tierLabel", { tier: romanTier(badge.milestone.level) })}</span>
          )}
        </p>
        <h2>{title}</h2>
        <p className={styles.lead}>{rule}</p>
        {badge.id === "A15" && badge.director && (
          <p className={styles.hint}>{t("curated.director", { name: badge.director.label })}</p>
        )}
        {badge.unlocked ? <p className={styles.date}><Check size={15} />{t("unlocked")} · {date}
          {badge.kind && " · " + t("libraryPins.totalWatched", { count: badge.film_count ?? 0 })}</p> :
          !badge.hidden && <Progress badge={badge} />}
        {badge.unlocked && badge.kind === "signature" && <Progress badge={badge} />}
      </div>
      {!badge.kind && <span className={styles.serial} aria-hidden="true">Nº {badge.id.slice(1)}</span>}
    </section>
    {badge.kind && <ThemeControls {...props} badge={badge} />}
    {fixedDirector && <DirectorPicker badge={badge} />}
    {badge.hidden ? <HiddenClue /> : badge.id === "A11" ? <PathMemory badge={badge} /> :
      badge.id === "A19" ? <>
        <PathMemory badge={badge} />
        {(!badge.unlocked || query.show !== "summary") && (
          <PosterWall key={query.show + query.offset + query.country + query.decade} badge={badge} {...props} />
        )}
      </> :
      isScreening(badge.kind) && query.show === "summary" ? <ScreeningDetail badge={badge} navigate={navigate} /> :
      badge.kind || !fixedDirector || badge.director ?
        <PosterWall key={query.show + query.offset + query.country + query.decade} badge={badge} {...props} /> : null}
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
        <BadgeArt badge={badge} />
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
