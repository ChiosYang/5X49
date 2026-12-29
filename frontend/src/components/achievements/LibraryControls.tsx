"use client";

import { useState, type ReactNode } from "react";
import { ArrowRight, SlidersHorizontal, X } from "lucide-react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { Link } from "@/i18n/routing";
import { needsSlot, type Coverage, type LocalDirector, type Suggestion } from "@/lib/achievements";
import { refreshAchievements, saveAchievement } from "@/lib/achievement-writes";
import { API } from "@/lib/api";
import { Dialog } from "@/components/ui/Dialog";
import { StateMessage } from "@/components/ui/Feedback";
import type { HallActions } from "./Achievements";
import { useBadgeText } from "./badgeText";
import { Poster } from "./PosterWall";
import { Pages, Replacement, ScreeningBrowser, TripleBill } from "./SelectionBrowser";
import styles from "./achievements.module.css";

type Section = "suggestions" | "directors" | "series" | "personal";
type Choices = { items: (LocalDirector | Suggestion)[]; total: number; revision?: string };

function CoverageBanner({ coverage, onOpenDirectors, onOpenSeries, partialScreenings, onClose }: {
  coverage?: Coverage;
  onOpenDirectors: () => void;
  onOpenSeries: () => void;
  partialScreenings?: number;
  onClose?: () => void;
}) {
  const t = useTranslations("Achievements.libraryPins");
  if (!coverage) return null;
  const gaps: string[] = [];
  if (coverage.unmatched > 0) gaps.push(t("coverageUnmatched", { count: coverage.unmatched }));
  if (coverage.open_identity_reviews > 0) gaps.push(t("coverageIdentityReviews", { count: coverage.open_identity_reviews }));
  if (coverage.unverified_directors > 0) gaps.push(t("coverageDirectors", { count: coverage.unverified_directors }));
  if (coverage.missing_year > 0) gaps.push(t("coverageYear", { count: coverage.missing_year }));
  if (coverage.missing_country > 0) gaps.push(t("coverageCountry", { count: coverage.missing_country }));
  if (coverage.missing_genre > 0) gaps.push(t("coverageGenre", { count: coverage.missing_genre }));
  if (partialScreenings && partialScreenings > 0) gaps.push(t("coveragePartialSeries", { count: partialScreenings }));
  if (!gaps.length) return null;
  return <aside className={styles.coverage} aria-label={t("coverageTitle")}>
    <p><strong>{t("coverageTitle")}</strong> {gaps.join(" · ")}</p>
    <div className={styles.themeActions}>
      {coverage.unverified_directors > 0 && (
        <button type="button" className={`focus-ring ${styles.textButton}`} onClick={onOpenDirectors}>
          {t("coverageConfirmDirectors")} <ArrowRight size={14} />
        </button>
      )}
      {(coverage.open_identity_reviews > 0 || coverage.unmatched > 0) && (
        <Link className={`focus-ring ${styles.textButton}`} href="/library/identity-review" onClick={onClose}>
          {t("coverageReview")} <ArrowRight size={14} />
        </Link>
      )}
      {!!partialScreenings && (
        <button type="button" className={`focus-ring ${styles.textButton}`} onClick={onOpenSeries}>
          {t("coverageSeries")} <ArrowRight size={14} />
        </button>
      )}
    </div>
  </aside>;
}

function Discover({ catalog, navigate, close, save, saving, initial }: HallActions & { close: () => void; initial: Section }) {
  const t = useTranslations("Achievements");
  const describe = useBadgeText();
  const [tab, setTab] = useState<Section>(initial);
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false);
  const [pendingEnabled, setPendingEnabled] = useState<boolean | null>(null);
  const [errorKey, setErrorKey] = useState("");
  const [replace, setReplace] = useState("");
  const directors = tab === "directors";
  const { data, error, mutate } = useSWR<Choices>(
    directors ? API.libraryDirectors(offset) : tab === "suggestions" ? API.achievementSuggestions(offset) : null,
    { dedupingInterval: 0 }
  );
  const current = catalog.items.filter(b => b.kind && !b.shelved && !b.waiting && !b.unlocked);
  const replaceRequired = current.length >= 6 && data?.items.some(item => "goal" in item && needsSlot(item));

  function switchTab(key: Section) {
    setOffset(0); setReplace(""); setTab(key); setErrorKey("");
  }
  function open(id: string) {
    close();
    navigate({ badge: id });
  }
  async function join(url: string, body: object) {
    setBusy(true);
    setErrorKey("");
    try {
      const response = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (!response.ok) {
        if (response.status === 409 || response.status === 404) {
          setErrorKey("libraryPins.stale");
          setReplace("");
          await refreshAchievements();
          return true;
        }
        throw new Error("Could not add theme");
      }
      const { id } = await response.json();
      await refreshAchievements();
      open(id);
    } catch {
      setErrorKey("writeError");
    } finally {
      setBusy(false);
    }
    return false;
  }

  async function choose(item: LocalDirector | Suggestion) {
    if (!("confirmed" in item)) {
      return join(API.adoptAchievement(item.id), { revision: data?.revision,
        replace: needsSlot(item) && replaceRequired ? replace : null });
    }
    setBusy(true);
    setErrorKey("");
    try {
      await saveAchievement(API.libraryDirector(item.id), { confirmed: !item.confirmed });
      await refreshAchievements();
    } catch {
      setErrorKey("writeError");
    } finally {
      setBusy(false);
    }
  }

  return <div className={styles.finder}>
    <div className={styles.manageHead}>
      <button className={`focus-ring ${styles.close}`} onClick={close} aria-label={t("close")}><X /></button>
      <h2>{t("libraryPins.manage")}</h2>
    </div>
    <div className={styles.groups} role="group" aria-label={t("libraryPins.more")}>
      {(["suggestions", "series", "personal", "directors"] as const).map(key =>
        <button key={key} className="focus-ring" aria-pressed={tab === key} disabled={busy} onClick={() => switchTab(key)}>
          {t(key === "series" || key === "personal" ? `curated.${key}` : `libraryPins.${key}`)}
        </button>)}
    </div>
    {tab === "suggestions" && (
      <CoverageBanner coverage={catalog.coverage} partialScreenings={catalog.partial_screenings}
        onOpenDirectors={() => switchTab("directors")} onOpenSeries={() => switchTab("series")} onClose={close} />
    )}
    {directors && <p>{t("libraryPins.directorHint")}</p>}
    {replaceRequired && <Replacement {...{ current, replace, setReplace }} />}
    {errorKey && <p role="alert">{t(errorKey)}</p>}
    {(tab === "series" || tab === "personal") && catalog.incomplete ? <p>{t("libraryPins.incomplete")}</p> :
    tab === "series" ? <ScreeningBrowser open={open} syncing={catalog.syncing} {...{ current, replace, setReplace, busy }}
      adopt={(id, revision, replace) => void join(API.adoptAchievement(id), { revision, replace })} /> :
    tab === "personal" ? <TripleBill {...{ current, replace, setReplace, busy }} revision={catalog.revision}
      confirm={(film_ids, revision, replace) => join(API.screenings(), { film_ids, revision, replace })} /> :
    error ? <button className="focus-ring underline" onClick={() => void mutate()}>{t("loadError")}</button>
      : !data ? <StateMessage state="loading">{t("loading")}</StateMessage> : <>
        {!data.items.length && <StateMessage>{t(directors ? "libraryPins.noDirectors" :
          catalog.incomplete ? "libraryPins.incomplete" : catalog.syncing ? "libraryPins.syncing" : "libraryPins.noSuggestions")}</StateMessage>}
        {data.items.map(item => {
          const local = "confirmed" in item;
          const name = local ? item.label : describe(item).name;
          const action = local ? (item.confirmed ? "unconfirm" : "confirm") : "adopt";
          return <div className={styles.suggestion} key={item.id}>
            <div className={styles.suggestionPosters} aria-hidden="true">
              {item.examples.map(film => <Poster key={film.film_id} film={film} />)}
            </div>
            <div>
              <strong>{name}</strong>
              <span className={styles.hint}>{local ? t("libraryPins.availableDirectors", { count: item.count }) :
                item.kind === "signature" ? t("curated.signatureMeta", { count: item.count, goal: item.goal,
                  decades: item.covered?.length ?? 0, eras: item.era_goal ?? 5 }) :
                t(item.kind === "eras" ? "libraryPins.eraMeta" : "libraryPins.suggestionMeta",
                  { size: item.initial_size, count: item.count, goal: item.goal })}</span>
              <small>{item.examples.map(film => film.title).join(" · ")}</small>
            </div>
            <button className={`focus-ring ${styles.subButton}`} onClick={() => void choose(item)}
              aria-label={t(`libraryPins.${action}`) + " · " + name}
              disabled={busy || (!local && needsSlot(item) && replaceRequired && !replace)}>
              {t(`libraryPins.${action}`)}
            </button>
          </div>;
        })}
        <Pages total={data.total} offset={offset} change={setOffset} />
      </>}
    <label className={styles.automatic}>
      <input type="checkbox" checked={pendingEnabled ?? catalog.enabled} disabled={busy || saving}
        onChange={event => {
          const enabled = event.target.checked;
          setPendingEnabled(enabled);
          void save({ enabled }).finally(() => setPendingEnabled(null));
        }} />
      {t("libraryPins.enabled")}
    </label>
  </div>;
}

export default function LibraryControls({ children, ...props }: HallActions & { children: ReactNode }) {
  const t = useTranslations("Achievements.libraryPins");
  const actions = useTranslations("Achievements");
  const { catalog, navigate, save, saving } = props;
  const [open, setOpen] = useState<Section | null>(null);
  const personal = catalog.items.filter(b => b.kind);
  const count = personal.filter(b => b.unlocked).length;
  if (!catalog.enabled) return <div className={styles.titleRow}>
    <span className={styles.hint}>{t("paused")}</span>
    <button className={`focus-ring ${styles.textButton}`} disabled={saving}
      onClick={() => { setOpen(null); void save({ enabled: true }); }}>{t("enable")}</button>
  </div>;

  return <section aria-label={t("personal")}>
    <div className={styles.titleRow}>
      <h2 className={styles.sectionTitle}>{t("personal")} {count > 0 && <span>{t("count", { count })}</span>}</h2>
      <button className={`focus-ring ${styles.textButton}`} onClick={() => setOpen("suggestions")}>
        <SlidersHorizontal size={15} />{t("more")}
      </button>
    </div>
    {catalog.incomplete && <p className={styles.hint}>{t("incomplete")}</p>}
    {!personal.length && !catalog.incomplete && !catalog.partial_screenings && <p className={styles.hint} role="status">
      {catalog.syncing ? t("syncing") : !catalog.available ? t("emptyLibrary") :
        catalog.unmatched ? t("unmatched", { count: catalog.unmatched }) : t("noTopics")}
    </p>}
    {children}
    <div className={styles.themeActions}>
      {personal.length > 0 && <button className={`focus-ring ${styles.textButton}`}
        onClick={() => navigate({ shelf: "atlas", scope: "personal", status: personal.every(b => b.shelved) ? "shelved" : "all",
          category: "", pick: "" })}>{t("browse")} <ArrowRight size={15} /></button>}
      {!!catalog.partial_screenings && <button className={`focus-ring ${styles.textButton}`} onClick={() => setOpen("series")}>
        {actions("curated.partial", { count: catalog.partial_screenings })} <ArrowRight size={15} />
      </button>}
      {!!catalog.coverage?.unverified_directors && <button className={`focus-ring ${styles.textButton}`} onClick={() => setOpen("directors")}>
        {t("coverageDirectors", { count: catalog.coverage.unverified_directors })} <ArrowRight size={15} />
      </button>}
    </div>
    <Dialog open={!!open} onClose={() => setOpen(null)} ariaLabel={t("manage")} closeLabel={actions("close")}
      size="lg" glass={false} panelClassName={styles.dialog}>
      {open && <Discover {...props} initial={open} close={() => setOpen(null)} />}
    </Dialog>
  </section>;
}
