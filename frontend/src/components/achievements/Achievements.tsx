"use client";

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ArrowRight, Bell, BellOff, Check, ChevronLeft, ChevronRight, LockKeyhole, Maximize2, Sparkles, X } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import { Dialog } from "@/components/ui/Dialog";
import { StateMessage } from "@/components/ui/Feedback";
import { Link } from "@/i18n/routing";
import { API } from "@/lib/api";
import { classicGroups, filterBadges, hallHref, hallQuery, progressGap, romanTier,
  type Badge, type Catalog, type HallQuery, type PreferenceChange } from "@/lib/achievements";
import { HISTORY_MESSAGE, dismissAwards, notifyAchievements, refreshAchievements, saveAchievement } from "@/lib/achievement-writes";
import { BadgeArt, Progress, Rarity } from "./BadgeArt";
import { useBadgeText, useTasteText } from "./badgeText";
import LibraryControls from "./LibraryControls";
import BadgeDetail, { ShelfAction } from "./BadgeDetail";
import { FeaturedPosters } from "./PosterWall";
import styles from "./achievements.module.css";

const options = { revalidateOnFocus: true, dedupingInterval: 500 };
const hallReturnKey = "5x49:achievement-return:v1";

// The browser may remount the hall after a round trip to Film Detail.
function rememberHall(id: string) {
  try {
    sessionStorage.setItem(hallReturnKey, JSON.stringify({
      id, href: location.pathname + location.search, y: window.scrollY, time: Date.now(),
    }));
  } catch { /* Back still has the complete filter URL. */ }
}

function restoreHall() {
  try {
    const entry = JSON.parse(sessionStorage.getItem(hallReturnKey) || "null");
    if (!entry || entry.href !== location.pathname + location.search) return;
    sessionStorage.removeItem(hallReturnKey);
    if (!/^(?:badge-(?:A\d\d|lib_[0-9a-f]{32})|featured-badge|atlas-detail)$/.test(entry.id)
      || !Number.isFinite(entry.y) || !Number.isFinite(entry.time) || Date.now() - entry.time > 1800000) return;
    const target = document.getElementById(entry.id);
    if (target) {
      target.focus({ preventScroll: true });
      window.scrollTo({ top: entry.y, behavior: "instant" });
    }
  } catch { /* Optional restoration must not block browsing. */ }
}

export function EquippedTitle() {
  const { data } = useSWR<Catalog>(API.achievements(), options);
  const describe = useBadgeText();
  const worn = data?.items.find(item => item.id === data.equipped);
  return worn ? (
    <Link href={hallHref({ badge: worn.id })} className={`focus-ring ${styles.equipped}`}>
      <BadgeArt badge={worn} />
      <span>{describe(worn).title}</span>
    </Link>
  ) : null;
}

export type HallActions = {
  query: HallQuery;
  catalog: Catalog;
  navigate: (changes: Partial<HallQuery>, replace?: boolean) => void;
  save: (changes: PreferenceChange) => Promise<void>;
  saving: boolean;
};

function Featured({ catalog, navigate }: HallActions) {
  const t = useTranslations("Achievements");
  const describe = useBadgeText();
  const tasteText = useTasteText();
  const [exploreId, setExploreId] = useState("");
  const alternative = catalog.alternative;
  const explore = alternative && exploreId === alternative.id;
  const reason = catalog.recommendation;
  const next = catalog.items.find(b => b.id === (explore ? alternative.id : catalog.recommended));
  const earned = catalog.items.filter(b => b.unlocked && !b.shelved).sort((a, b) => (b.awarded_at ?? "").localeCompare(a.awarded_at ?? ""));
  const featured = next || earned[0] || catalog.items[0];
  const empty = !catalog.watched && !next?.kind;
  const complete = catalog.items.every(b => b.hidden || b.shelved || b.unlocked);
  const { name, rule } = describe(featured);
  const close = progressGap(featured).total === 1;
  const heading = empty ? "begin" : !next ? "collected" :
    explore ? "curated.alternative" : reason?.reason === "tracked" ? "libraryPins.tracked" :
      reason?.reason === "preference" ? "curated.preference" : close ? "libraryPins.chooseOne" : "libraryPins.tonight";
  return (
    <section className={styles.feature} data-badge={featured.id}>
      <div>
        <p className={styles.kicker}><Sparkles size={16} />{t(heading)}</p>
        <h2>{empty && !catalog.available ? t("noFilms") : complete ? t("revisit") : name}</h2>
        <p className={styles.lead}>{empty ? t(catalog.available ? "firstViewing" : "import") : rule}</p>
        {explore ? <p className={styles.taste}>{t("curated.coverage", { available: alternative.available, watched: alternative.watched })}</p>
          : next && reason?.reason === "preference" && <details className={styles.taste}>
            <summary className="focus-ring">{tasteText(reason)}</summary><p>{t("curated.method")}</p>
          </details>}
        {next && !empty && <Progress badge={featured} />}
        {empty ? (
          <Link href="/library" className={`focus-ring ${styles.primaryButton}`}>{t("library")} <ArrowRight size={16} /></Link>
        ) : (
          <button id="featured-badge" className={`focus-ring ${styles.primaryButton}`} onClick={() => navigate(
            complete ? { shelf: "memories" } : { badge: featured.id, show: next ? "next" : "summary" }
          )}>{t(complete ? "memories" : next ? "choose" : "detail")} <ArrowRight size={16} /></button>
        )}
        {next && alternative && <button className={`focus-ring ${styles.textButton} ${styles.switchPick}`}
          onClick={() => setExploreId(explore ? "" : alternative.id)}>
          {t(explore ? "curated.back" : "curated.alternative")} <ArrowRight size={14} />
        </button>}
      </div>
      <FeaturedPosters key={featured.id} badge={featured} catalog={catalog} />
    </section>
  );
}

function BadgeTile({ badge, open, preview = false }: { badge: Badge; open: () => void; preview?: boolean }) {
  const t = useTranslations("Achievements");
  const describe = useBadgeText();
  return (
    <button id={`badge-${badge.id}`} className={`focus-ring ${styles.tile}`} onClick={open}
      data-muted={!preview && !badge.unlocked}>
      <BadgeArt badge={badge} />
      <strong>
        {describe(badge).name}
        {badge.unlocked ? <Check aria-hidden size={14} /> : preview && !badge.hidden && <LockKeyhole aria-hidden size={12} />}
      </strong>
      <span className="sr-only">{t(badge.unlocked ? "unlocked" : "locked")}</span>
      {badge.shelved || badge.waiting ? <span className={styles.hint}>{t(badge.shelved ? "libraryPins.shelved" :
        badge.needs_confirmation ? "libraryPins.directors" : "libraryPins.wait")}</span> :
        badge.hidden ? <span className={styles.hint}>{t("clue")}</span> :
        badge.milestone?.active_goal ? <Progress badge={badge} /> :
        badge.milestone && badge.milestone.level > 1 ?
          <span className={styles.tierTag}>{t("libraryPins.tierLabel", { tier: romanTier(badge.milestone.level) })}</span> :
        preview || badge.unlocked ? <Rarity badge={badge} /> : <Progress badge={badge} />}
    </button>
  );
}

function Atlas({ catalog, query, navigate }: HallActions) {
  const t = useTranslations("Achievements");
  const personal = query.scope === "personal" && catalog.enabled;
  const items = filterBadges(catalog.items, {
    ...query, scope: personal ? "personal" : "classic", category: "", status: personal ? query.status : "all",
  });
  return <>
    {catalog.enabled && <div className={styles.titleRow}>
      <div className={styles.groups} role="group" aria-label={t("collection")}>
        {(["classic", "personal"] as const).map(scope =>
          <button className="focus-ring" key={scope} aria-pressed={scope === "personal" ? personal : !personal}
            onClick={() => navigate({ scope, status: "all", category: "", pick: "" }, true)}>
            {t(scope === "personal" ? "libraryPins.personalTab" : "libraryPins.classic")}
          </button>)}
      </div>
      {personal && <select className={`focus-ring ${styles.select}`} aria-label={t("status")} value={query.status}
        onChange={e => navigate({ status: e.target.value as HallQuery["status"], pick: "" }, true)}>
        {(["all", "locked", "unlocked", "shelved"] as const).map(s =>
          <option key={s} value={s}>{t(s === "shelved" ? "libraryPins.shelved" : s)}</option>)}
      </select>}
    </div>}
    {items.length ? <AtlasPins key={query.scope + query.status} {...{ catalog, query, navigate, items }} /> :
      <StateMessage>{t(query.status === "shelved" ? "libraryPins.emptyArchive" : "libraryPins.noActive")}</StateMessage>}
  </>;
}

function AtlasPins({ catalog, query, navigate, items }: Pick<HallActions, "catalog" | "query" | "navigate"> & { items: Badge[] }) {
  const t = useTranslations("Achievements");
  const describe = useBadgeText();
  const [zoom, setZoom] = useState(false);
  const index = Math.max(0, items.findIndex(b => b.id === (query.pick || catalog.equipped || "A09")));
  const badge = items[index];
  const { name: title, art: caption } = describe(badge);
  const step = (n: number) => {
    let at = (index + n + items.length) % items.length;
    if (zoom && items[at].hidden) at = (at + n + items.length) % items.length;
    navigate({ pick: items[at].id }, true);
  };
  const art = <BadgeArt badge={badge} />;
  return (
    <>
      <section className={styles.atlas} data-badge={badge.id}>
        <button className={`focus-ring ${styles.circle}`} onClick={() => step(-1)} aria-label={t("previous")}><ChevronLeft /></button>
        <button className={`focus-ring ${styles.jewel}`} onClick={() => setZoom(true)} aria-label={t("magnify")} disabled={badge.hidden}>
          {art}{!badge.hidden && <Maximize2 size={16} />}
        </button>
        <div aria-live="polite">
          <p className={styles.kicker}>{badge.kind ? t("libraryPins.personalTab") : "Nº " + badge.id.slice(1)}　·　{t(`groups.${badge.group}`)}</p>
          <h2>{title}</h2>
          <p className={styles.lead}>{caption}</p>
          <div className={styles.actions}>
            <button id="atlas-detail" className={`focus-ring ${styles.subButton}`} onClick={() => navigate({ badge: badge.id })}>
              {t("detail")} <ArrowRight size={16} />
            </button>
            {badge.kind ? <ShelfAction key={badge.id} badge={badge}
              onChange={() => navigate({ status: badge.shelved ? "all" : "shelved", pick: badge.id }, true)} />
              : <Rarity badge={badge} />}
          </div>
          {badge.kind && <Progress badge={badge} />}
        </div>
        <button className={`focus-ring ${styles.circle}`} onClick={() => step(1)} aria-label={t("next")}><ChevronRight /></button>
      </section>
      <Dialog open={zoom && !badge.hidden} onClose={() => setZoom(false)} closeLabel={t("close")}
        ariaLabel={title} glass={false} panelClassName={styles.dialog}>
        <div className={styles.zoom} data-badge={badge.id}>
          <button onClick={() => setZoom(false)} aria-label={t("close")} className={`focus-ring ${styles.close}`}><X /></button>
          <button className={`focus-ring ${styles.circle}`} onClick={() => step(-1)} aria-label={t("previous")}><ChevronLeft /></button>
          <div>{art}<h2>{title}</h2></div>
          <button className={`focus-ring ${styles.circle}`} onClick={() => step(1)} aria-label={t("next")}><ChevronRight /></button>
        </div>
      </Dialog>
      <h2 className={styles.sectionTitle}>{t(badge.kind ? "libraryPins.personal" : "series")}</h2>
      <div className={styles.tiles}>
        {items.map(item => <BadgeTile badge={item} key={item.id} preview open={() => {
          navigate({ pick: item.id }, true);
          document.getElementById("achievement-hall")?.scrollIntoView({ block: "start" });
        }} />)}
      </div>
    </>
  );
}

function Moments({ catalog, navigate }: HallActions) {
  const t = useTranslations("Achievements");
  const locale = useLocale();
  const items = catalog.items.filter(b => b.unlocked);
  if (!items.length) return <StateMessage>{t("noAwards")}</StateMessage>;
  const dated = items.filter(b => b.awarded_at).sort((a, b) => b.awarded_at!.localeCompare(a.awarded_at!));
  const historical = items.filter(b => !b.awarded_at);
  return [dated, historical].map((set, i) => set.length > 0 && (
    <section key={i}>
      <h2 className={styles.sectionTitle}>{t(i === 0 ? "timeline" : "historical")}</h2>
      <div className={styles.tiles}>
        {set.map(item => <div key={item.id} className="text-center">
          <BadgeTile badge={item} open={() => navigate({ badge: item.id })} />
          {item.awarded_at && <time className="mt-2 block text-xs text-ink-muted" dateTime={item.awarded_at}>
            {new Date(item.awarded_at).toLocaleDateString(locale)}
          </time>}
        </div>)}
      </div>
    </section>
  ));
}

function Gallery(props: HallActions) {
  const { catalog, query, navigate } = props;
  const t = useTranslations("Achievements");
  const classic = catalog.items.filter(b => !b.kind);
  const items = filterBadges(classic, { ...query, scope: "classic", status: query.status === "shelved" ? "all" : query.status });
  const personal = catalog.items.filter(b => b.kind && !b.shelved);
  const active = personal.filter(b => !b.unlocked).sort((a, b) => Number(!!a.waiting) - Number(!!b.waiting)
    || Number(b.id === catalog.tracked) - Number(a.id === catalog.tracked));
  const earned = personal.filter(b => b.unlocked).sort((a, b) => (b.awarded_at ?? "").localeCompare(a.awarded_at ?? ""));
  const visible = [...active.slice(0, 6), ...earned.slice(0, 3)];
  return (
    <>
      <Featured {...props} />
      <LibraryControls {...props}>
        {visible.length > 0 && <div className={styles.tiles}>
          {visible.map(b => <BadgeTile key={b.id} badge={b} open={() => navigate({ badge: b.id })} />)}
        </div>}
      </LibraryControls>
      <div className={styles.titleRow}>
        <h2 className={styles.sectionTitle}>{t("libraryPins.classic")} <span>{classic.filter(b => b.unlocked).length} / {classic.length}</span></h2>
        <select className={`focus-ring ${styles.select}`} aria-label={t("status")} value={query.status}
          onChange={e => navigate({ status: e.target.value as HallQuery["status"] }, true)}>
          {(["all", "unlocked", "locked"] as const).map(s => <option key={s} value={s}>{t(s)}</option>)}
        </select>
      </div>
      <div className={styles.groups} role="group" aria-label={t("category")}>
        {["", ...classicGroups].map(g => (
          <button key={g} className="focus-ring" aria-pressed={query.category === g} onClick={() => navigate({ category: g }, true)}>
            {g ? t(`groups.${g}`) : t("allGroups")}
          </button>
        ))}
      </div>
      {items.length ? <div className={styles.tiles}>
        {items.map(item => <BadgeTile key={item.id} badge={item} open={() => navigate({ badge: item.id })} />)}
      </div> : <StateMessage>
        {t("noMatches")} <button className="focus-ring underline" onClick={() => navigate({ status: "all", category: "" }, true)}>{t("allGroups")}</button>
      </StateMessage>}
    </>
  );
}

export function Achievements() {
  const t = useTranslations("Achievements");
  const params = useSearchParams();
  const query = hallQuery(params);
  const { data, error, mutate, isValidating } = useSWR<Catalog>(API.achievements(), options);
  // SSE can publish before the initial request arrives or the stream connects.
  // Start a fallback only after a pending snapshot and stop as soon as it settles.
  useEffect(() => {
    if (!data?.syncing || error || isValidating) return;
    const timer = window.setTimeout(() => void mutate(), 2500);
    return () => window.clearTimeout(timer);
  }, [data?.syncing, error, isValidating, mutate]);
  // This key is written locally by AchievementNotices. Override the app-wide HTTP fetcher.
  const { data: historical, mutate: clearHistorical } = useSWR<string[]>(HISTORY_MESSAGE, { fetcher: undefined });
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  // A direct link to a poster wall cannot display the one-time gallery summary.
  const checked = useRef("");
  const earned = data?.items.filter(item => item.unlocked).map(item => item.id).join(",");
  useEffect(() => {
    if (query.badge || error || !earned || checked.current === earned) return;
    checked.current = earned;
    notifyAchievements(true);
  }, [query.badge, error, earned]);

  useEffect(() => {
    if (!query.badge && data && !error) restoreHall();
  }, [data, error, query.badge]);

  function navigate(changes: Partial<HallQuery>, replace = false) {
    if (changes.badge && !query.badge) {
      const active = document.activeElement;
      rememberHall(active?.id || `badge-${changes.badge}`);
    }
    const url = new URL(window.location.href);
    const base = changes.badge !== undefined || changes.show ? { ...query, country: "", decade: "" } : query;
    url.search = hallHref({ ...base, ...changes }).split("?")[1];
    if (replace) window.history.replaceState(null, "", url);
    else window.history.pushState(null, "", url);
    if (changes.badge || changes.show || changes.offset !== undefined) {
      document.getElementById("achievement-hall")?.scrollIntoView({ block: "start" });
    }
  }

  async function save(changes: PreferenceChange) {
    setSaving(true);
    setFailed(false);
    try {
      await saveAchievement(API.achievementPreferences(), changes);
      if (changes.notifications === false) dismissAwards();
      await refreshAchievements();
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  }

  if (error || !data) return <StateMessage state={error ? "error" : "loading"}>
    {error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button> : t("loading")}
  </StateMessage>;

  const props = { query, navigate, catalog: data, save, saving };
  const badge = data.items.find(item => item.id === (data.aliases?.[query.badge] ?? query.badge));
  const past = data.items.filter(item => item.unlocked && historical?.includes(item.id)).length;
  return (
    <section id="achievement-hall" className={styles.hall} aria-label={t("title")}>
      {failed && <StateMessage state="error">{t("writeError")}</StateMessage>}
      {badge ? <BadgeDetail key={badge.id} badge={badge} {...props} /> : <>
        <div className={styles.toolbar}>
          <div role="group" aria-label={t("sections")}>
            {(["hall", "atlas", "memories"] as const).map(s =>
              <button key={s} className="focus-ring" aria-pressed={query.shelf === s}
                onClick={() => navigate({ shelf: s, scope: "classic", category: "", status: "all", pick: "" })}>{t(s)}</button>)}
          </div>
          <button className={`focus-ring ${styles.toggle}`} disabled={saving} aria-pressed={data.notifications}
            aria-label={t("alerts")} onClick={() => void save({ notifications: !data.notifications })}>
            {data.notifications ? <Bell size={16} /> : <BellOff size={16} />}<span>{t(data.notifications ? "alerts" : "muted")}</span>
          </button>
        </div>
        {past > 0 && data.notifications && <div role="status" className={styles.historyNote}>
          <button className="focus-ring" onClick={() => { void clearHistorical([], false); navigate({ shelf: "memories" }); }}>
            {t("retro", { count: past })} ↗
          </button>
          <button className="focus-ring p-3" onClick={() => void clearHistorical([], false)} aria-label={t("dismissHistory")}><X size={16} /></button>
        </div>}
        {query.shelf === "atlas" ? <Atlas {...props} /> : query.shelf === "memories" ? <Moments {...props} /> : <Gallery {...props} />}
      </>}
    </section>
  );
}
