"use client";

import { useCallback, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useClientMount } from "@/hooks/useClientMount";
import type { FilmProfileState, LibraryCardPage, LibraryCard } from "@/types/movie";
import type { LibraryFilterKey, LibrarySortKey } from "@/lib/library-care";
import { matchesLibraryFilter } from "@/lib/library-interactions";
import { useHasLibraryDetailOverlay } from "./LibraryDetailContext";
import LibraryScrollIndex from "./LibraryScrollIndex";
import { useFilmWindow } from "./useFilmWindow";
import LibraryMovieCard from "./LibraryMovieCard";

export default function LibraryFilmGrid({ initial, params, sort, filter, favorite = false, ratingMin, ratingMax }: {
  initial: LibraryCardPage; params: string; sort: LibrarySortKey;
  filter: LibraryFilterKey; favorite?: boolean; ratingMin?: number; ratingMax?: number;
}) {
  const t = useTranslations("Library");
  const clientMount = useClientMount();
  const preserveScroll = useHasLibraryDetailOverlay();
  const grid = useRef<HTMLDivElement>(null);
  const { start, end, before, after, minHeight, at, failed, retry } = useFilmWindow(grid, initial, params);
  const [overrides, setOverrides] = useState<Record<string, { baseline: string | null | undefined; state: FilmProfileState }>>({});
  const [notice, setNotice] = useState("");
  const noticeRef = useRef<HTMLParagraphElement>(null);
  const onProfileSaved = useCallback((state: FilmProfileState, film: LibraryCard) => {
    setOverrides(current => ({ ...current, [film.id]: { baseline: film.profile_state.updated_at, state } }));
    if (!matchesLibraryFilter(state, filter, favorite, ratingMin, ratingMax)) {
      setNotice(t("removedFromFilter", { title: film.title }));
      requestAnimationFrame(() => noticeRef.current?.focus({ preventScroll: true }));
    }
  }, [filter, favorite, ratingMin, ratingMax, t]);
  const seen = new Set<string>();
  return <>
    <p ref={noticeRef} tabIndex={-1} role="status" className="focus-ring mt-5 min-h-6 text-sm text-ink-muted">{notice}</p>
    <div ref={grid} style={{ paddingTop: before, paddingBottom: after, minHeight }}
      className="mt-12 grid grid-cols-1 content-start gap-x-5 gap-y-12 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 xl:gap-x-6 xl:gap-y-14">
      {Array.from({ length: end - start }, (_, i) => {
        const index = start + i;
        const film = at(index);
        if (!film) return <div key={index} aria-hidden="true" className="pb-[46px]">
          <div className="aspect-video rounded-media bg-surface-raised" />
        </div>;
        if (seen.has(film.id)) return null;
        seen.add(film.id);
        const override = overrides[film.id];
        const profile = override && override.baseline === film.profile_state.updated_at ? override.state : film.profile_state;
        if (!matchesLibraryFilter(profile, filter, favorite, ratingMin, ratingMax)) return null;
        return <LibraryMovieCard key={film.id} movie={film} profile={profile} priority={index === initial.offset}
          deferInspector={clientMount || index < initial.offset || index >= initial.offset + initial.items.length}
          preserveScroll={preserveScroll}
          onProfileSaved={onProfileSaved} />;
      })}
    </div>
    {failed && <div className="fixed bottom-6 left-1/2 z-sticky flex -translate-x-1/2 items-center gap-4 bg-surface-raised px-4 py-2 text-sm" role="alert">
      {t("batchFailed")}
      <button type="button" className="focus-ring min-h-11 underline" onClick={retry}>{t("retryBatch")}</button>
    </div>}
    {initial.total > 1 && <LibraryScrollIndex grid={grid} total={initial.total} sort={sort} at={at} />}
  </>;
}
