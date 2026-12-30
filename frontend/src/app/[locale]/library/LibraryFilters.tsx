"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Check, ChevronDown, Heart, Info, ListFilter, SlidersHorizontal, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button, ButtonLink, IconButton } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { TextInput } from "@/components/ui/FormControls";
import { Link } from "@/i18n/routing";
import { buildLibraryHref, type LibraryQueryState } from "@/lib/library-care";
import {
  clearLibraryFilters,
  hasAnyLibraryRange,
  invalidLibraryRanges,
  LIBRARY_RANGE_PRESETS,
  LIBRARY_RANGES,
  libraryFilterCount,
  matchesRangePreset,
  readLibraryRanges,
  removeLibraryFilter,
  type LibraryFilterTarget,
  type LibraryRange,
  type LibraryRangePreset,
  type LibraryRanges,
} from "@/lib/library-filters";

type WatchedOption = "all" | "watched" | "unwatched";

const WATCHED_OPTIONS: readonly { value: WatchedOption; labelKey: "filterAll" | "filterUnwatched" | "filterWatched" }[] = [
  { value: "all", labelKey: "filterAll" },
  { value: "unwatched", labelKey: "filterUnwatched" },
  { value: "watched", labelKey: "filterWatched" },
];

const PRESET_GROUPS: readonly LibraryRange[] = ["rating", "duration", "year"];

function formatRangeChip(
  key: LibraryRange,
  min: string,
  max: string,
  t: ReturnType<typeof useTranslations<"LibraryFilters">>,
): string {
  if (key === "rating") {
    if (min === "5" && (!max || max === "5")) return t("presets.rating.5");
    if (min && !max) return t("chipRatingMin", { min });
    if (!min && max) return t("chipRatingMax", { max });
    return min === max ? t("chipRatingExact", { value: min }) : t("chipRatingRange", { min, max });
  }
  if (key === "duration") {
    if (!min && max) return t("chipDurationMax", { max });
    if (min && !max) return t("chipDurationMin", { min });
    return min === max ? t("chipDurationExact", { value: min }) : t("chipDurationRange", { min, max });
  }
  if (!min && max) return t("chipYearMax", { max });
  if (min && !max) return t("chipYearMin", { min });
  return min === max ? t("chipYearExact", { value: min }) : t("chipYearRange", { min, max });
}

/** Individually removable chips for all currently committed filter conditions. */
export function LibraryFilterSummary({ state }: { state: LibraryQueryState }) {
  const t = useTranslations("LibraryFilters");
  const libraryT = useTranslations("Library");
  const chips: Array<{ target: LibraryFilterTarget; label: string }> = [];

  if (state.query) {
    chips.push({ target: "query", label: `“${state.query}”` });
  }
  if (state.filter === "watched") {
    chips.push({ target: "watched", label: libraryT("filterWatched") });
  } else if (state.filter === "unwatched") {
    chips.push({ target: "watched", label: libraryT("filterUnwatched") });
  }
  if (state.favorite || state.filter === "favorite") {
    chips.push({ target: "favorite", label: t("favorite") });
  }
  for (const { key } of LIBRARY_RANGES) {
    const min = state[`${key}_min`] || "";
    const max = state[`${key}_max`] || "";
    if (min || max) {
      chips.push({ target: key, label: formatRangeChip(key, min, max, t) });
    }
  }

  if (!chips.length) return null;

  return (
    <div
      role="group"
      className="mt-4 flex min-w-0 flex-wrap items-center gap-2 text-sm"
      aria-label={t("applied")}
    >
      {chips.map(({ target, label }) => (
        <span
          key={target}
          className="inline-flex max-w-full items-center gap-1 rounded-pill border border-line bg-surface-raised/70 py-1 pr-1.5 pl-3 text-ink-muted"
        >
          <span className="max-w-[18rem] truncate [overflow-wrap:anywhere]">{label}</span>
          <Link
            href={buildLibraryHref(removeLibraryFilter(state, target), "all")}
            aria-label={t("removeChip", { condition: label })}
            className="focus-ring duration-fast inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-ink-subtle transition-colors hover:bg-surface-hover hover:text-ink"
          >
            <X className="h-3 w-3" aria-hidden="true" />
          </Link>
        </span>
      ))}
      <ButtonLink href={buildLibraryHref(clearLibraryFilters(state), "all")} size="sm" variant="ghost">
        {t("clear")}
      </ButtonLink>
    </div>
  );
}

function LibraryFiltersDrawerForm({
  state,
  locale,
  onClose,
}: {
  state: LibraryQueryState;
  locale: string;
  onClose: () => void;
}) {
  const t = useTranslations("LibraryFilters");
  const libraryT = useTranslations("Library");
  const committedWatched: WatchedOption = state.filter === "watched" || state.filter === "unwatched" ? state.filter : "all";
  const committedFavorite = Boolean(state.favorite || state.filter === "favorite");
  const committedRanges: LibraryRanges = {
    duration_min: state.duration_min ?? "",
    duration_max: state.duration_max ?? "",
    rating_min: state.rating_min ?? "",
    rating_max: state.rating_max ?? "",
    year_min: state.year_min ?? "",
    year_max: state.year_max ?? "",
  };
  const committedErrors = invalidLibraryRanges(state);
  const initialCustomOpen = hasAnyLibraryRange(committedRanges) || committedErrors.length > 0;

  const [draftQuery, setDraftQuery] = useState(state.query ?? "");
  const [draftWatched, setDraftWatched] = useState<WatchedOption>(committedWatched);
  const [draftFavorite, setDraftFavorite] = useState(committedFavorite);
  const [draftRanges, setDraftRanges] = useState<LibraryRanges>(committedRanges);
  const [customOpen, setCustomOpen] = useState(initialCustomOpen);
  const [errors, setErrors] = useState<LibraryRange[]>(committedErrors);

  const formRef = useRef<HTMLFormElement>(null);
  const lastSubmit = useRef<{ query: string; at: number } | null>(null);
  const draftCount = libraryFilterCount({
    ...state,
    query: draftQuery.trim(),
    filter: draftWatched,
    favorite: draftFavorite,
    ...draftRanges,
  });

  const updateRange = (key: LibraryRange, nextMin: string, nextMax: string) => {
    setDraftRanges((current) => ({
      ...current,
      [`${key}_min`]: nextMin,
      [`${key}_max`]: nextMax,
    }));
    setErrors((current) => current.filter((item) => item !== key));
  };

  const togglePreset = (key: LibraryRange, preset: LibraryRangePreset) => {
    if (matchesRangePreset(draftRanges, key, preset)) {
      updateRange(key, "", "");
    } else {
      updateRange(key, preset.min, preset.max);
    }
  };

  return (
    <form
      ref={formRef}
      action={`/${locale}/library`}
      method="get"
      autoComplete="off"
      aria-label={t("label")}
      className="flex min-h-0 flex-1 flex-col"
      onInvalidCapture={(event) => {
        const target = event.target;
        if (target instanceof HTMLInputElement && /_(min|max)$/.test(target.name)) {
          setCustomOpen(true);
          requestAnimationFrame(() => target.focus());
        }
      }}
      onSubmit={(event) => {
        const values = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
        const submittedRanges = readLibraryRanges(values);
        const invalid = invalidLibraryRanges(submittedRanges);
        setErrors(invalid);
        if (invalid.length) {
          event.preventDefault();
          setCustomOpen(true);
          const firstRange = LIBRARY_RANGES.find(({ key }) => key === invalid[0])!;
          const lower = submittedRanges[`${firstRange.key}_min`] || "";
          const lowerInvalid = lower !== "" && (
            !/^\d+$/.test(lower) || Number(lower) < firstRange.min || Number(lower) > firstRange.max
          );
          const upper = submittedRanges[`${firstRange.key}_max`] || "";
          const upperOnlyInvalid = !lowerInvalid && upper !== "" && (
            !/^\d+$/.test(upper) || Number(upper) < firstRange.min || Number(upper) > firstRange.max
          );
          const firstField = `${firstRange.key}_${upperOnlyInvalid ? "max" : "min"}`;
          requestAnimationFrame(() => {
            formRef.current?.querySelector<HTMLInputElement>(`input[name="${firstField}"]`)?.focus();
          });
          return;
        }
        // A second native GET can otherwise land after the drawer is reopened.
        const query = new URLSearchParams(values).toString();
        const at = performance.now();
        if (lastSubmit.current?.query === query && at - lastSubmit.current.at < 1000) event.preventDefault();
        else lastSubmit.current = { query, at };
      }}
    >
      <input type="hidden" name="sort" value={state.sort} />
      <input type="hidden" name="dir" value={state.direction} />

      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto px-5 py-5 sm:px-7 sm:py-6">
        {/* 1. Viewing status segmented radios + Favorites toggle */}
        <div className="space-y-3">
          <fieldset className="min-w-0">
            <legend className="mb-2.5 type-label text-ink-subtle">{t("watched")}</legend>
            <div className="grid grid-cols-3 gap-1.5 rounded-control border border-line bg-surface/50 p-1">
              {WATCHED_OPTIONS.map(({ value, labelKey }) => {
                const checked = draftWatched === value;
                return (
                  <label
                    key={value}
                    className={`relative focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-ink duration-fast flex min-h-10 cursor-pointer items-center justify-center rounded-control px-2 text-sm font-medium transition-colors ${
                      checked
                        ? "bg-inverse text-inverse-ink"
                        : "text-ink-muted hover:text-ink"
                    }`}
                  >
                    <input
                      type="radio"
                      name="filter"
                      value={value}
                      checked={checked}
                      onChange={() => setDraftWatched(value)}
                      className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                    />
                    <span>{libraryT(labelKey)}</span>
                  </label>
                );
              })}
            </div>
          </fieldset>

          <label
            className={`focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-ink duration-fast flex min-h-11 cursor-pointer items-center justify-between gap-3 rounded-control border px-3.5 text-sm transition-colors ${
              draftFavorite
                ? "border-ink bg-inverse/10 text-ink"
                : "border-line bg-surface/40 text-ink-muted hover:border-line-strong hover:text-ink"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Heart className={`h-4 w-4 shrink-0 ${draftFavorite ? "fill-current text-ink" : "text-ink-subtle"}`} aria-hidden="true" />
              <span>{t("favorite")}</span>
            </span>
            <input
              name="favorite"
              type="checkbox"
              value="true"
              checked={draftFavorite}
              onChange={(event) => setDraftFavorite(event.target.checked)}
              className="h-4 w-4 accent-current"
            />
          </label>
        </div>

        {/* 2. Quick one-click range presets (Rating, Duration, Release Year) */}
        <div className="space-y-5 border-t border-line pt-5">
          {PRESET_GROUPS.map((group) => (
            <fieldset key={group} className="min-w-0">
              <legend className="mb-2.5 type-label text-ink-subtle">{t(`${group}Short`)}</legend>
              <div className="flex flex-wrap gap-2">
                {LIBRARY_RANGE_PRESETS[group].map((preset) => {
                  const active = matchesRangePreset(draftRanges, group, preset);
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      aria-pressed={active}
                      onClick={() => togglePreset(group, preset)}
                      className={`focus-ring duration-fast inline-flex min-h-9 items-center rounded-pill border px-3.5 text-sm font-medium transition-colors ${
                        active
                          ? "border-ink bg-inverse text-inverse-ink"
                          : "border-line bg-surface/40 text-ink-muted hover:border-line-strong hover:text-ink"
                      }`}
                    >
                      {t(`presets.${group}.${preset.id}`)}
                    </button>
                  );
                })}
              </div>
            </fieldset>
          ))}
        </div>

        {/* 3. Compact keyword input */}
        <div className="border-t border-line pt-5">
          <label className="block space-y-2">
            <span className="type-label text-ink-subtle">{t("query")}</span>
            <TextInput
              name="q"
              type="search"
              value={draftQuery}
              onChange={(event) => setDraftQuery(event.target.value)}
              maxLength={200}
              placeholder={t("searchPlaceholder")}
              aria-label={t("query")}
            />
          </label>
        </div>

        {/* 4. Collapsible exact custom numeric ranges (auto-expanded if active/invalid) */}
        <details
          open={customOpen}
          onToggle={(event) => setCustomOpen(event.currentTarget.open)}
          className="group rounded-control border border-line bg-surface/30"
        >
          <summary className="focus-ring flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 px-3.5 text-sm font-medium text-ink-muted hover:text-ink [&::-webkit-details-marker]:hidden">
            <span className="flex items-center gap-2">
              <SlidersHorizontal className="h-3.5 w-3.5 shrink-0 text-ink-subtle" aria-hidden="true" />
              <span>{t("customRanges")}</span>
            </span>
            <ChevronDown
              className="h-4 w-4 shrink-0 text-ink-subtle transition-transform group-open:rotate-180"
              aria-hidden="true"
            />
          </summary>
          <div className="grid min-w-0 gap-4 border-t border-line px-3.5 py-4">
            {LIBRARY_RANGES.map(({ key, min, max }) => (
              <fieldset key={key} className="min-w-0">
                <legend className="mb-2 type-label text-ink-subtle">
                  {t(key)} <span className="text-ink-subtle">{min}–{max}</span>
                </legend>
                <div className="flex min-w-0 items-center gap-2">
                  <TextInput
                    name={`${key}_min`}
                    aria-label={t(`${key}Min`)}
                    aria-invalid={errors.includes(key)}
                    type="number"
                    min={min}
                    max={max}
                    step={1}
                    value={draftRanges[`${key}_min`] ?? ""}
                    onChange={(event) => updateRange(key, event.target.value, draftRanges[`${key}_max`] ?? "")}
                    placeholder={t("minimum")}
                  />
                  <span aria-hidden="true" className="text-ink-subtle">–</span>
                  <TextInput
                    name={`${key}_max`}
                    aria-label={t(`${key}Max`)}
                    aria-invalid={errors.includes(key)}
                    type="number"
                    min={min}
                    max={max}
                    step={1}
                    value={draftRanges[`${key}_max`] ?? ""}
                    onChange={(event) => updateRange(key, draftRanges[`${key}_min`] ?? "", event.target.value)}
                    placeholder={t("maximum")}
                  />
                </div>
              </fieldset>
            ))}
          </div>
        </details>

        {/* 5. Collapsible technical rules note */}
        <details className="group text-sm text-ink-subtle">
          <summary className="focus-ring inline-flex min-h-9 cursor-pointer list-none items-center gap-1.5 text-ink-subtle hover:text-ink-muted [&::-webkit-details-marker]:hidden">
            <Info className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{t("rulesToggle")}</span>
          </summary>
          <p className="mt-2 max-w-4xl leading-6 text-ink-muted">{t("help")}</p>
        </details>
      </div>

      {/* Sticky footer with validation alert, Apply button (with visual count badge), and Clear link last */}
      <div className="shrink-0 space-y-3 border-t border-line bg-surface px-5 py-4 sm:px-7">
        {errors.length > 0 && (
          <p role="alert" className="text-sm text-danger">
            {t("invalid", { fields: errors.map((key) => t(key)).join(" / ") })}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Button type="submit" variant="primary">
            <span>{t("apply")}</span>
            {draftCount > 0 ? (
              <span aria-hidden="true" className="opacity-75">({draftCount})</span>
            ) : null}
          </Button>
          <ButtonLink
            href={buildLibraryHref(clearLibraryFilters(state), "all")}
            variant="ghost"
            onClick={onClose}
          >
            {t("clear")}
          </ButtonLink>
        </div>
      </div>
    </form>
  );
}

/** Native GET navigation makes the committed URL the single source of truth.
 * A later navigation cancels an earlier document request; no result is copied
 * into a second client-side cache. Drafts only take effect on Apply. */
export default function LibraryFilters({ state, locale }: { state: LibraryQueryState; locale: string }) {
  const t = useTranslations("LibraryFilters");
  const libraryT = useTranslations("Library");
  const [menuOpen, setMenuOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const id = useId();
  const menuId = `${id}-menu`;
  const containerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const stateKey = buildLibraryHref(state);
  const committedWatched: WatchedOption = state.filter === "watched" || state.filter === "unwatched" ? state.filter : "all";
  const committedFavorite = Boolean(state.favorite || state.filter === "favorite");
  const count = libraryFilterCount(state);
  const advancedCount = (state.query ? 1 : 0) + LIBRARY_RANGES.filter(({ key }) => Boolean(state[`${key}_min`] || state[`${key}_max`])).length;

  useEffect(() => {
    if (!menuOpen) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    document.addEventListener("pointerdown", handlePointerDown);
    return () => document.removeEventListener("pointerdown", handlePointerDown);
  }, [menuOpen]);

  const openDrawer = () => {
    // Move focus back to the persistent Filter trigger before unmounting the menu
    // so Dialog automatically restores focus to the trigger when closed.
    triggerRef.current?.focus({ preventScroll: true });
    setMenuOpen(false);
    setDrawerOpen(true);
  };

  const closeDrawer = () => setDrawerOpen(false);

  return (
    <>
      <div
        ref={containerRef}
        className="relative"
        onBlur={(event) => {
          if (menuOpen && !event.currentTarget.contains(event.relatedTarget)) {
            setMenuOpen(false);
          }
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && menuOpen) {
            event.stopPropagation();
            setMenuOpen(false);
            triggerRef.current?.focus();
          }
        }}
      >
        <IconButton
          ref={triggerRef}
          variant="ghost"
          aria-label={libraryT("filter")}
          aria-expanded={menuOpen || drawerOpen}
          aria-controls={drawerOpen ? id : menuId}
          aria-describedby={count ? `${id}-count` : undefined}
          onClick={() => setMenuOpen((current) => !current)}
          className="relative"
          icon={
            <>
              <ListFilter className="h-4 w-4" />
              {count > 0 && <span aria-hidden="true" className="absolute top-2 right-2 h-1.5 w-1.5 rounded-full bg-ink" />}
            </>
          }
        />
        {count > 0 && <span id={`${id}-count`} className="sr-only">{t("activeCount", { count })}</span>}

        {menuOpen ? (
          <div
            id={menuId}
            role="group"
            aria-label={t("quickBarLabel")}
            className="z-popover absolute top-full left-0 w-56 max-w-[calc(100vw-2rem)] pt-3 lg:right-0 lg:left-auto"
          >
            <div className="liquid-glass-popover rounded-media border border-line/80 p-1.5">
              <div role="group" aria-label={t("watched")} className="space-y-0.5">
                {WATCHED_OPTIONS.map(({ value, labelKey }) => {
                  const active = committedWatched === value;
                  return (
                    <Link
                      key={value}
                      href={buildLibraryHref({ ...state, filter: value, favorite: committedFavorite, page: 1 }, "all")}
                      aria-current={active ? "true" : undefined}
                      onClick={() => {
                        setMenuOpen(false);
                        triggerRef.current?.focus({ preventScroll: true });
                      }}
                      className={`focus-ring duration-standard flex min-h-10 items-center justify-between gap-2 rounded-control px-3 text-sm font-medium transition-colors ${
                        active ? "bg-inverse text-inverse-ink" : "text-ink-muted hover:bg-surface-raised hover:text-ink"
                      }`}
                    >
                      <span className="truncate">{libraryT(labelKey)}</span>
                      {active ? <Check className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /> : null}
                    </Link>
                  );
                })}
              </div>

              <hr aria-hidden="true" className="my-1.5 border-line" />

              <Link
                href={buildLibraryHref({ ...state, filter: committedWatched, favorite: !committedFavorite, page: 1 }, "all")}
                aria-current={committedFavorite ? "true" : undefined}
                onClick={() => {
                  setMenuOpen(false);
                  triggerRef.current?.focus({ preventScroll: true });
                }}
                className={`focus-ring duration-standard flex min-h-10 items-center justify-between gap-2 rounded-control px-3 text-sm font-medium transition-colors ${
                  committedFavorite ? "bg-inverse text-inverse-ink" : "text-ink-muted hover:bg-surface-raised hover:text-ink"
                }`}
              >
                <span className="flex min-w-0 items-center gap-2">
                  <Heart className={`h-4 w-4 shrink-0 ${committedFavorite ? "fill-current" : ""}`} aria-hidden="true" />
                  <span className="truncate">{t("quickFavorite")}</span>
                </span>
                {committedFavorite ? <Check className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /> : null}
              </Link>

              <hr aria-hidden="true" className="my-1.5 border-line" />

              <button
                type="button"
                onClick={openDrawer}
                className="focus-ring duration-standard flex min-h-10 w-full items-center justify-between gap-2 rounded-control px-3 text-left text-sm font-medium text-ink-muted transition-colors hover:bg-surface-raised hover:text-ink"
              >
                <span className="flex min-w-0 items-center gap-2">
                  <SlidersHorizontal className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span className="truncate">{t("moreFilters")}</span>
                </span>
                {advancedCount > 0 ? (
                  <span aria-hidden="true" className="rounded-pill bg-surface-raised px-2 py-0.5 text-xs tabular-nums text-ink">
                    {advancedCount}
                  </span>
                ) : null}
              </button>

              {count > 0 ? (
                <Link
                  href={buildLibraryHref(clearLibraryFilters(state), "all")}
                  onClick={() => {
                    setMenuOpen(false);
                    triggerRef.current?.focus({ preventScroll: true });
                  }}
                  className="focus-ring duration-standard mt-0.5 flex min-h-10 items-center gap-2 rounded-control px-3 text-sm text-ink-subtle transition-colors hover:bg-surface-raised hover:text-ink"
                >
                  <X className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span className="truncate">{t("clear")}</span>
                </Link>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      <Dialog
        id={id}
        open={drawerOpen}
        onClose={closeDrawer}
        closeLabel={t("close")}
        ariaLabel={t("label")}
        glass={false}
        overlayClassName="items-stretch justify-end p-0"
        panelClassName="flex h-dvh max-w-lg flex-col overflow-hidden border-l border-line p-0"
      >
        <div className="flex shrink-0 items-center justify-between gap-4 border-b border-line px-5 py-4 sm:px-7 sm:py-5">
          <h2 className="type-section-title">{t("label")}</h2>
          <IconButton variant="ghost" aria-label={t("close")} icon={<X className="h-5 w-5" />} onClick={closeDrawer} />
        </div>
        <LibraryFiltersDrawerForm key={stateKey} state={state} locale={locale} onClose={closeDrawer} />
      </Dialog>
    </>
  );
}
