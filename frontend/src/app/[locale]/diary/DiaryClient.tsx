"use client";
import ViewingReview from "@/components/viewings/ViewingReview";

import { CalendarDays, CalendarPlus, Edit3, Heart, Info, Search, Star, X } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useMemo, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";

import DiaryQuickLogDialog from "@/components/viewings/DiaryQuickLogDialog";
import ViewingInlineEditor, { ViewingQuickAdd } from "@/components/viewings/ViewingInlineEditor";
import { Button } from "@/components/ui/Button";
import { StateMessage } from "@/components/ui/Feedback";
import { useProfileViewings } from "@/hooks/useFilm";
import { Link, useRouter } from "@/i18n/routing";
import { rememberFilmReturn } from "@/lib/navigation-context";
import { API } from "@/lib/api";
import {
  buildDiaryHref,
  diaryEditorFilmId,
  diaryFilterCount,
  diaryFiltersFromQuery,
  diaryViewFromQuery,
  EMPTY_DIARY_FILTERS,
  groupViewingEntries,
  type DiaryFilterState,
} from "@/lib/diary";
import { isFilmResourceId } from "@/lib/resource-id";
import type { ViewingPage, ViewingTimelineEntry, ViewingView } from "@/types/movie";

import CinemaDnaClient from "./CinemaDnaClient";
import { Achievements, EquippedTitle } from "@/components/achievements/Achievements";

const PAGE_SIZE = 30;

function formatViewingDate(entry: ViewingTimelineEntry, locale: string, unknown: string) {
  const { watched_at: value, watched_at_precision: precision } = entry.viewing;
  if (!value || precision === "unknown") return unknown;
  if (precision === "year") return value;
  const parts = value.slice(0, 10).split("-").map(Number);
  const date = new Date(parts[0], parts[1] - 1, parts[2]);
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "long",
    day: "numeric",
  }).format(date);
}

function formatDayStamp(entry: ViewingTimelineEntry) {
  const { watched_at: value, watched_at_precision: precision } = entry.viewing;
  if (!value || precision === "unknown") return "—";
  if (precision === "year") return value.slice(0, 4);
  return value.slice(8, 10) || "—";
}

function ViewingDiaryClient() {
  const t = useTranslations("Diary");
  const locale = useLocale();
  const router = useRouter();
  const searchParams = useSearchParams();
  const requestedFilmId = searchParams.get("film");
  const validFilmFilter = !requestedFilmId || isFilmResourceId(requestedFilmId);
  const filmId = requestedFilmId && validFilmFilter ? requestedFilmId : undefined;
  const view = diaryViewFromQuery(searchParams.get("view"), filmId) === "recent" ? "recent" : "timeline";
  const filters = useMemo(
    () => (filmId ? EMPTY_DIARY_FILTERS : diaryFiltersFromQuery(searchParams)),
    [filmId, searchParams],
  );
  const activeFilterCount = diaryFilterCount(filters);
  const { data, error, isLoading } = useProfileViewings(
    PAGE_SIZE,
    0,
    filmId,
    validFilmFilter,
    view,
    filmId ? undefined : filters,
  );
  const scopeKey = `${filmId || "all"}:${view}:${filters.q}:${filters.year ?? ""}:${filters.minRating ?? ""}:${filters.hasNotes}:${filters.rewatchOnly}`;
  const [continuation, setContinuation] = useState<{
    scopeKey: string;
    items: ViewingTimelineEntry[];
    nextOffset: number | null;
  } | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState("");
  const [editorBusy, setEditorBusy] = useState(false);
  const [selectedViewing, setSelectedViewing] = useState<ViewingView | null>(null);
  const [quickLogOpen, setQuickLogOpen] = useState(false);
  const [queryDraft, setQueryDraft] = useState<{ committed: string; value: string }>({
    committed: filters.q,
    value: filters.q,
  });
  const searchValue = queryDraft.committed === filters.q ? queryDraft.value : filters.q;

  const applyFilters = (patch: Partial<DiaryFilterState>) => {
    const next: DiaryFilterState = { ...filters, ...patch };
    setContinuation(null);
    router.replace(buildDiaryHref(view, next), { scroll: false });
  };

  const handleSearchSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    applyFilters({ q: searchValue.trim().slice(0, 200) });
  };

  const entries = useMemo(() => {
    const baseEntries = data?.items || [];
    const extraEntries = continuation?.scopeKey === scopeKey ? continuation.items : [];
    return [
      ...baseEntries,
      ...extraEntries.filter((item) => !baseEntries.some((entry) => entry.viewing.id === item.viewing.id)),
    ];
  }, [continuation, data, scopeKey]);
  const nextOffset = continuation?.scopeKey === scopeKey
    ? continuation.nextOffset
    : data?.next_offset ?? null;
  const groups = useMemo(() => groupViewingEntries(entries), [entries]);
  const filteredFilm = entries[0]?.film;
  const editorFilmId = diaryEditorFilmId(filmId, selectedViewing);
  const flattened = useMemo(() => {
    const rows: Array<{
      key: string;
      entry: ViewingTimelineEntry | null;
      group: (typeof groups)[number] | null;
      isGroupStart: boolean;
    }> = [];
    groups.forEach((group) => {
      group.entries.forEach((entry, index) => {
        rows.push({
          key: entry.viewing.id,
          entry,
          group,
          isGroupStart: index === 0,
        });
      });
    });
    if (selectedViewing && editorFilmId && !rows.some((row) => row.key === selectedViewing.id)) {
      rows.unshift({
        key: selectedViewing.id,
        entry: null,
        group: null,
        isGroupStart: false,
      });
    }
    return rows;
  }, [editorFilmId, groups, selectedViewing]);
  const yearOptions = useMemo(() => {
    const set = new Set<number>(data?.available_years ?? []);
    if (filters.year !== null) set.add(filters.year);
    return Array.from(set).sort((a, b) => b - a);
  }, [data?.available_years, filters.year]);

  const loadMore = async () => {
    if (nextOffset === null) return;
    setLoadingMore(true);
    setLoadMoreError("");
    try {
      const response = await fetch(API.profileViewings({
        limit: PAGE_SIZE,
        offset: nextOffset,
        filmId,
        view,
        ...(filmId ? {} : filters),
      }));
      if (!response.ok) throw new Error(t("loadMoreFailed"));
      const page = await response.json() as ViewingPage;
      setContinuation((current) => {
        const currentItems = current?.scopeKey === scopeKey ? current.items : [];
        return {
          scopeKey,
          items: [
            ...currentItems,
            ...page.items.filter((item) => !currentItems.some((entry) => entry.viewing.id === item.viewing.id)),
          ],
          nextOffset: page.next_offset ?? null,
        };
      });
    } catch (loadError) {
      setLoadMoreError(loadError instanceof Error ? loadError.message : t("loadMoreFailed"));
    } finally {
      setLoadingMore(false);
    }
  };

  if (!validFilmFilter) {
    return <StateMessage state="error">{t("invalidFilm")}</StateMessage>;
  }

  return (
    <div className="space-y-8">
      {error ? <StateMessage state="error">{t("error")}</StateMessage> : null}

      {filmId ? (
        <div className="flex flex-col gap-4 border-y border-line py-5 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <p className="type-label text-ink-subtle">{t("filtered")}</p>
            <p className="mt-1 truncate text-lg font-bold text-ink">{filteredFilm?.title || t("filmFallback")}</p>
          </div>
          <ViewingQuickAdd
            filmId={filmId}
            onSaved={() => setContinuation(null)}
          />
        </div>
      ) : (
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <form
            role="search"
            aria-label={t("filterBarLabel")}
            onSubmit={handleSearchSubmit}
            className="flex min-w-0 flex-1 flex-wrap items-center gap-2.5"
          >
            <div className="relative min-w-[11rem] flex-1 sm:max-w-xs">
              <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-ink-subtle" />
              <input
                type="search"
                maxLength={200}
                value={searchValue}
                onChange={(event) => {
                  const nextVal = event.target.value;
                  setQueryDraft({ committed: filters.q, value: nextVal });
                  if (!nextVal && filters.q) applyFilters({ q: "" });
                }}
                placeholder={t("filterSearchPlaceholder")}
                aria-label={t("filterSearchLabel")}
                className="focus-ring h-10 w-full border border-line bg-surface-raised/60 pr-3 pl-9 text-sm text-ink placeholder:text-ink-subtle"
              />
            </div>

            {yearOptions.length > 0 ? (
              <select
                aria-label={t("filterYearLabel")}
                value={filters.year ?? ""}
                onChange={(event) => applyFilters({ year: event.target.value ? Number(event.target.value) : null })}
                className="focus-ring h-10 border border-line bg-surface-raised/60 px-3 text-xs text-ink"
              >
                <option value="">{t("filterAllYears")}</option>
                {yearOptions.map((y) => <option key={y} value={y}>{y}</option>)}
              </select>
            ) : null}

            <select
              aria-label={t("filterRatingLabel")}
              value={filters.minRating ?? ""}
              onChange={(event) => applyFilters({ minRating: event.target.value ? Number(event.target.value) : null })}
              className="focus-ring h-10 border border-line bg-surface-raised/60 px-3 text-xs text-ink"
            >
              <option value="">{t("filterAllRatings")}</option>
              {[5, 4, 3, 2, 1].map((stars) => (
                <option key={stars} value={stars}>{t("filterMinStars", { stars })}</option>
              ))}
            </select>

            <button
              type="button"
              aria-pressed={filters.hasNotes}
              onClick={() => applyFilters({ hasNotes: !filters.hasNotes })}
              className={`focus-ring duration-fast inline-flex min-h-10 items-center rounded-pill border px-3.5 text-xs transition-colors ${
                filters.hasNotes ? "border-ink bg-inverse text-inverse-ink" : "border-line text-ink-muted hover:border-line-strong hover:text-ink"
              }`}
            >
              {t("filterHasNotes")}
            </button>

            <button
              type="button"
              aria-pressed={filters.rewatchOnly}
              onClick={() => applyFilters({ rewatchOnly: !filters.rewatchOnly })}
              className={`focus-ring duration-fast inline-flex min-h-10 items-center rounded-pill border px-3.5 text-xs transition-colors ${
                filters.rewatchOnly ? "border-ink bg-inverse text-inverse-ink" : "border-line text-ink-muted hover:border-line-strong hover:text-ink"
              }`}
            >
              {t("filterRewatch")}
            </button>

            {activeFilterCount > 0 ? (
              <button
                type="button"
                onClick={() => {
                  setQueryDraft({ committed: "", value: "" });
                  applyFilters(EMPTY_DIARY_FILTERS);
                }}
                className="focus-ring inline-flex min-h-10 items-center gap-1 px-2 text-xs text-ink-subtle hover:text-ink"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
                {t("filterClear")}
              </button>
            ) : null}
          </form>

          <div className="flex shrink-0 items-center gap-3">
            {activeFilterCount > 0 && data ? (
              <span role="status" className="text-xs tabular-nums text-ink-subtle">
                {t("filteredCount", { count: data.total })}
              </span>
            ) : null}
            <Button
              size="sm"
              variant="primary"
              className="rounded-pill px-4"
              icon={<CalendarPlus className="h-4 w-4 shrink-0" />}
              onClick={() => setQuickLogOpen(true)}
            >
              {t("quickLog")}
            </Button>
          </div>
        </div>
      )}

      {isLoading ? (
        <StateMessage state="loading">{t("loading")}</StateMessage>
      ) : !error && entries.length === 0 ? (
        <StateMessage>{filmId ? t("emptyFilm") : activeFilterCount > 0 ? t("filteredEmpty") : t("empty")}</StateMessage>
      ) : null}

      <div id="diary-entries">
        {flattened.map(({ key, entry, group, isGroupStart }, rowIndex) => {
          const isEditing = selectedViewing?.id === key && Boolean(editorFilmId);
          return (
            <article
              key={key}
              className={
                entry
                  ? `grid min-w-0 lg:grid-cols-[200px_minmax(0,1fr)] lg:gap-10 ${
                      isGroupStart
                        ? `${rowIndex > 0 ? "mt-7 " : ""}gap-5 border-t border-line pt-7`
                        : "gap-0"
                    }`
                  : "mb-8 min-w-0"
              }
            >
              {entry && isGroupStart && group ? (
                <div className="flex items-start gap-2.5 pt-0.5 text-sm font-medium tracking-wide text-ink-muted">
                  <CalendarDays className="mt-0.5 h-4 w-4 shrink-0 text-ink-subtle" />
                  <span>
                    {group.kind === "month"
                      ? new Intl.DateTimeFormat(locale, { year: "numeric", month: "long" }).format(
                          new Date(Number(group.year), Number(group.month) - 1, 1),
                        )
                      : group.kind === "year"
                        ? t("yearUnknownDate", { year: group.year || "" })
                        : t("unknownDate")}
                  </span>
                </div>
              ) : (
                <div className="hidden lg:block" aria-hidden="true" />
              )}
              <div
                className={
                  entry
                    ? `min-w-0 py-4 ${isGroupStart ? "border-t border-line lg:border-t-0 lg:pt-0" : "border-t border-line"}`
                    : "min-w-0"
                }
              >
                {entry ? (
                  <div className="flex items-start justify-between gap-4">
                    <div className="flex min-w-0 flex-1 items-start gap-4 sm:gap-6">
                      <span aria-hidden="true" className="w-10 shrink-0 pt-0.5 font-mono text-xl font-light leading-none tabular-nums text-ink-subtle">
                        {formatDayStamp(entry)}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
                          {entry.film.in_library ? (
                            <Link href={`/library/${entry.film.id}`} id={`viewing-link-${entry.viewing.id}`} onClick={() => rememberFilmReturn(entry.film.id, `viewing-link-${entry.viewing.id}`)} className="focus-ring max-w-full truncate text-base font-semibold tracking-tight text-ink transition-colors hover:text-ink-muted sm:text-lg">
                              {entry.film.title}
                            </Link>
                          ) : (
                            <p className="max-w-full truncate text-base font-semibold tracking-tight text-ink sm:text-lg">{entry.film.title}</p>
                          )}
                          <span className="shrink-0 font-serif text-sm italic text-ink-subtle">
                            {entry.film.year || t("yearUnknown")}
                          </span>
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 type-meta text-ink-subtle">
                          <span className="tabular-nums">{formatViewingDate(entry, locale, t("unknownDate"))}</span>
                          <span>·</span>
                          <span>{t("sourceLabel", {
                            source: entry.viewing.source === "manual"
                              ? t("sources.manual")
                              : entry.viewing.source === "diary"
                                ? t("sources.diary")
                                : t("sources.external", { source: entry.viewing.source }),
                          })}</span>
                          {!entry.viewing.editable ? <span className="text-warning">{t("readOnly")}</span> : null}
                          {entry.profile_state.favorite ? <Heart className="h-3.5 w-3.5 fill-current text-ink" aria-label={t("favorite")} /> : null}
                          {entry.profile_state.rating ? (
                            <span className="inline-flex items-center gap-1 tabular-nums text-ink">
                              <Star className="h-3.5 w-3.5 fill-current" /> {t("filmRating")}: {entry.profile_state.rating}/5
                            </span>
                          ) : null}
                        </div>
                        <ViewingReview viewing={entry.viewing} />
                        {view === "recent" ? (
                          <Link
                            href={`/diary?film=${entry.film.id}`}
                            className="focus-ring duration-fast mt-3 inline-flex min-h-9 items-center rounded-pill border border-line px-3.5 type-badge text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                          >
                            {t("viewAll")}
                          </Link>
                        ) : null}
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={editorBusy}
                      className="focus-ring duration-fast flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                      aria-label={entry.viewing.editable ? t("editViewing") : t("viewViewing")}
                      title={entry.viewing.editable ? t("editViewing") : t("viewViewing")}
                      aria-expanded={isEditing}
                      onClick={() => {
                        setSelectedViewing((current) => current?.id === entry.viewing.id ? null : entry.viewing);
                      }}
                    >
                      {entry.viewing.editable ? <Edit3 className="h-3.5 w-3.5" /> : <Info className="h-3.5 w-3.5" />}
                    </button>
                  </div>
                ) : (
                  <div className="mb-2">
                    <p className="font-semibold text-ink">{t("filmFallback")}</p>
                    <p className="mt-1 font-mono text-xs tabular-nums text-ink-subtle">{selectedViewing?.watched_at || t("unknownDate")}</p>
                  </div>
                )}
                {isEditing && selectedViewing && editorFilmId ? (
                  <div id="viewing-editor" className={entry ? "mt-4 max-w-2xl rounded-media border border-line bg-surface/60 p-5 sm:ml-14" : "max-w-2xl rounded-media border border-line bg-surface/60 p-5"}>
                    <ViewingInlineEditor
                      key={selectedViewing.id}
                      filmId={editorFilmId}
                      viewing={selectedViewing}
                      onBusyChange={setEditorBusy}
                      onCancel={() => setSelectedViewing(null)}
                      onSaved={() => setContinuation(null)}
                    />
                  </div>
                ) : null}
              </div>
            </article>
          );
        })}
      </div>

      {nextOffset !== null ? (
        <div className="flex flex-col items-center gap-3 border-t border-line pt-8">
          <Button size="sm" className="rounded-pill px-6" busy={loadingMore} onClick={loadMore}>{t("loadMore")}</Button>
          <div aria-live="polite" className="min-h-5 text-sm text-danger">{loadMoreError}</div>
        </div>
      ) : null}

      {!filmId ? (
        <DiaryQuickLogDialog
          open={quickLogOpen}
          onClose={() => setQuickLogOpen(false)}
          onSaved={() => setContinuation(null)}
        />
      ) : null}
    </div>
  );
}

export default function DiaryClient() {
  const t = useTranslations("Diary");
  const dna = useTranslations("CinemaDna");
  const awards = useTranslations("Achievements");
  const params = useSearchParams();
  const film = params.get("film") || undefined;
  const view = diaryViewFromQuery(params.get("view"), film);
  const showingAwards = view === "achievements";
  return <div className={showingAwards ? "-mt-10 space-y-4 md:-mt-12" : "space-y-10"}>
    <div className={showingAwards ? "flex flex-wrap items-center gap-x-8 gap-y-3" : "space-y-10"}>
    <header className={showingAwards ? "contents" : "flex flex-wrap items-center justify-between gap-4"}>
      <h1 className={showingAwards ? "text-2xl font-semibold tracking-tight text-ink sm:text-4xl" : "type-display-editorial text-ink"}>
        {showingAwards ? awards("title") : view === "dna" ? dna("title") : t("title")}
      </h1>
      {!film && !showingAwards && <EquippedTitle />}
    </header>
    {!film ? <nav aria-label={t("viewMode")} className="flex flex-wrap items-center gap-x-4 border-b border-line sm:gap-x-6 max-lg:order-last">
      {(["timeline", "recent", "dna", "achievements"] as const).map((mode) => <Link
        key={mode}
        href={mode === "timeline" ? "/diary" : `/diary?view=${mode}`}
        aria-current={view === mode ? "page" : undefined}
        scroll={false}
        className={`focus-ring duration-fast -mb-px inline-flex min-h-11 shrink-0 items-center border-b-2 type-label transition-colors ${showingAwards ? "" : "pb-3"} ${view === mode ? "border-ink text-ink" : "border-transparent text-ink-subtle hover:text-ink"}`}
      >{mode === "achievements" ? awards("title") : mode === "dna" ? dna("title") : t(mode === "recent" ? "recentView" : "timelineView")}</Link>)}
    </nav> : null}
    {showingAwards && <EquippedTitle />}
    </div>
    {showingAwards ? <Achievements /> : view === "dna" ? <CinemaDnaClient /> : <ViewingDiaryClient />}
  </div>;
}
