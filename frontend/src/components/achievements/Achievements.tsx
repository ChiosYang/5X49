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
import { filterBadges, groups, hallHref, hallQuery, type Badge, type Catalog, type HallQuery } from "@/lib/achievements";
import { HISTORY_MESSAGE, dismissAwards, notifyAchievements, saveAchievement } from "@/lib/achievement-writes";
import { BadgeArt, Progress, Rarity } from "./BadgeArt";
import BadgeDetail from "./BadgeDetail";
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
    if (!/^(?:badge-A\d\d|featured-badge|atlas-detail)$/.test(entry.id)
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
  const t = useTranslations("Achievements");
  return data?.equipped ? (
    <Link href={hallHref({ badge: data.equipped })} className={`focus-ring ${styles.equipped}`}>
      <BadgeArt id={data.equipped} />
      <span>{t(`pins.${data.equipped}.name`)}</span>
    </Link>
  ) : null;
}

export type HallActions = {
  query: HallQuery;
  catalog: Catalog;
  navigate: (changes: Partial<HallQuery>, replace?: boolean) => void;
  save: (changes: { equipped?: string | null; notifications?: boolean }) => Promise<void>;
  saving: boolean;
};

function Featured({ catalog, navigate }: HallActions) {
  const t = useTranslations("Achievements");
  const next = catalog.items.find(b => b.id === catalog.recommended);
  const earned = catalog.items.filter(b => b.unlocked).sort((a, b) => (b.awarded_at ?? "").localeCompare(a.awarded_at ?? ""));
  const featured = next || earned[0] || catalog.items[0];
  const empty = !catalog.watched;
  const complete = catalog.items.every(b => b.hidden || b.unlocked);
  return (
    <section className={styles.feature} data-badge={featured.id}>
      <div>
        <p className={styles.kicker}><Sparkles size={16} />{t(empty ? "begin" : next ? "almost" : "collected")}</p>
        <h2>{empty && !catalog.available ? t("noFilms") : complete ? t("revisit") : t(`pins.${featured.id}.name`)}</h2>
        <p className={styles.lead}>{empty ? t(catalog.available ? "firstViewing" : "import") : t(`pins.${featured.id}.rule`)}</p>
        {next && !empty && <Progress badge={featured} />}
        {empty ? (
          <Link href="/library" className={`focus-ring ${styles.primaryButton}`}>{t("library")} <ArrowRight size={16} /></Link>
        ) : (
          <button id="featured-badge" className={`focus-ring ${styles.primaryButton}`} onClick={() => navigate(
            complete ? { shelf: "memories" } : { badge: featured.id, show: next ? "next" : "summary" }
          )}>{t(complete ? "memories" : next ? "choose" : "detail")} <ArrowRight size={16} /></button>
        )}
      </div>
      <FeaturedPosters key={featured.id} badge={featured} />
    </section>
  );
}

function BadgeTile({ badge, open, preview = false }: { badge: Badge; open: () => void; preview?: boolean }) {
  const t = useTranslations("Achievements");
  return (
    <button id={`badge-${badge.id}`} className={`focus-ring ${styles.tile}`} onClick={open}
      data-muted={!preview && !badge.unlocked}>
      <BadgeArt id={badge.id} hidden={badge.hidden} />
      <strong>
        {badge.hidden ? t("secret") : t(`pins.${badge.id}.name`)}
        {badge.unlocked ? <Check aria-hidden size={14} /> : preview && !badge.hidden && <LockKeyhole aria-hidden size={12} />}
      </strong>
      <span className="sr-only">{t(badge.unlocked ? "unlocked" : "locked")}</span>
      {badge.hidden ? <span className={styles.hint}>{t("clue")}</span> :
        preview || badge.unlocked ? <Rarity badge={badge} /> : <Progress badge={badge} />}
    </button>
  );
}

function Atlas({ catalog, query, navigate }: HallActions) {
  const t = useTranslations("Achievements");
  const [zoom, setZoom] = useState(false);
  const items = catalog.items;
  const index = Math.max(0, items.findIndex(b => b.id === (query.pick || catalog.equipped || "A09")));
  const badge = items[index];
  const title = badge.hidden ? t("secret") : t(`pins.${badge.id}.name`);
  const step = (n: number) => {
    let at = (index + n + items.length) % items.length;
    if (zoom && items[at].hidden) at = (at + n + items.length) % items.length;
    navigate({ pick: items[at].id }, true);
  };
  const art = <BadgeArt id={badge.id} hidden={badge.hidden} />;
  return (
    <>
      <section className={styles.atlas} data-badge={badge.id}>
        <button className={`focus-ring ${styles.circle}`} onClick={() => step(-1)} aria-label={t("previous")}><ChevronLeft /></button>
        <button className={`focus-ring ${styles.jewel}`} onClick={() => setZoom(true)} aria-label={t("magnify")} disabled={badge.hidden}>
          {art}{!badge.hidden && <Maximize2 size={16} />}
        </button>
        <div aria-live="polite">
          <p className={styles.kicker}>Nº {badge.id.slice(1)}　·　{t(`groups.${badge.group}`)}</p>
          <h2>{title}</h2>
          <p className={styles.lead}>{badge.hidden ? t("secretHint") : t(`pins.${badge.id}.art`)}</p>
          <div className={styles.actions}>
            <button id="atlas-detail" className={`focus-ring ${styles.subButton}`} onClick={() => navigate({ badge: badge.id })}>
              {t("detail")} <ArrowRight size={16} />
            </button>
            <Rarity badge={badge} />
          </div>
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
      <h2 className={styles.sectionTitle}>{t("series")}</h2>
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
  const items = filterBadges(catalog.items, query);
  return (
    <>
      <Featured {...props} />
      <div className={styles.titleRow}>
        <h2 className={styles.sectionTitle}>{t("collection")} <span>{catalog.items.filter(b => b.unlocked).length} / {catalog.items.length}</span></h2>
        <select className={`focus-ring ${styles.select}`} aria-label={t("status")} value={query.status}
          onChange={e => navigate({ status: e.target.value as HallQuery["status"] }, true)}>
          {(["all", "unlocked", "locked"] as const).map(s => <option key={s} value={s}>{t(s)}</option>)}
        </select>
      </div>
      <div className={styles.groups} role="group" aria-label={t("category")}>
        {["", ...groups].map(g => (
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
  const { data, error, mutate } = useSWR<Catalog>(API.achievements(), options);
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
    const base = changes.badge !== undefined || changes.show ? { ...query, country: "" } : query;
    url.search = hallHref({ ...base, ...changes }).split("?")[1];
    if (replace) window.history.replaceState(null, "", url);
    else window.history.pushState(null, "", url);
    if (changes.badge || changes.show || changes.offset !== undefined) {
      document.getElementById("achievement-hall")?.scrollIntoView({ block: "start" });
    }
  }

  async function save(changes: { equipped?: string | null; notifications?: boolean }) {
    setSaving(true);
    setFailed(false);
    try {
      await saveAchievement(API.achievementPreferences(), changes);
      if (changes.notifications === false) dismissAwards();
      await mutate();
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
  const badge = data.items.find(item => item.id === query.badge);
  const past = data.items.filter(item => item.unlocked && historical?.includes(item.id)).length;
  return (
    <section id="achievement-hall" className={styles.hall} aria-label={t("title")}>
      {failed && <StateMessage state="error">{t("writeError")}</StateMessage>}
      {badge ? <BadgeDetail key={badge.id} badge={badge} {...props} /> : <>
        <div className={styles.toolbar}>
          <div role="group" aria-label={t("sections")}>
            {(["hall", "atlas", "memories"] as const).map(s =>
              <button key={s} className="focus-ring" aria-pressed={query.shelf === s} onClick={() => navigate({ shelf: s })}>{t(s)}</button>)}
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
