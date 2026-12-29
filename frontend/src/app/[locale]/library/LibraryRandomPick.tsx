"use client";

import Image from "next/image";
import { ArrowUpRight, Check, Dices, RefreshCw, X } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { useTranslations } from "next-intl";

import { Button, ButtonLink, IconButton } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { StateMessage } from "@/components/ui/Feedback";
import { API } from "@/lib/api";
import type { LibraryCard, LibraryRandomPickResult } from "@/types/movie";

interface LibraryRandomPickProps {
  filterQuery: string;
}

export default function LibraryRandomPick({ filterQuery }: LibraryRandomPickProps) {
  const t = useTranslations("Library");
  const titleId = useId();
  const [open, setOpen] = useState(false);
  const [requestId, setRequestId] = useState(0);
  const [excludeId, setExcludeId] = useState<string | undefined>(undefined);
  const [state, setState] = useState<{
    key: string;
    error: boolean;
    result: LibraryRandomPickResult | null;
  }>({ key: "", error: false, result: null });

  const requestKey = `${filterQuery}::${requestId}`;

  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    const params = new URLSearchParams(filterQuery);
    if (excludeId) params.set("exclude_id", excludeId);
    fetch(API.libraryFilmRandom(params), { cache: "no-store", signal: abort.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("random_pick_failed");
        return (await response.json()) as LibraryRandomPickResult;
      })
      .then((data) => {
        if (!abort.signal.aborted) {
          setState({ key: requestKey, error: false, result: data });
        }
      })
      .catch(() => {
        if (!abort.signal.aborted) {
          setState((prev) => ({
            key: requestKey,
            error: true,
            result: excludeId !== undefined && prev.key.startsWith(`${filterQuery}::`) ? prev.result : null,
          }));
        }
      });
    return () => abort.abort();
  }, [open, filterQuery, excludeId, requestKey]);

  const loading = open && state.key !== requestKey;
  const error = state.key === requestKey && state.error;
  const result = state.key === requestKey || (excludeId !== undefined && state.key.startsWith(`${filterQuery}::`))
    ? state.result
    : null;

  const handleOpen = () => {
    setExcludeId(undefined);
    setRequestId((current) => current + 1);
    setOpen(true);
  };

  const handleClose = () => {
    setOpen(false);
  };

  const handlePickAnother = (currentFilmId?: string) => {
    setExcludeId(currentFilmId);
    setRequestId((current) => current + 1);
  };

  const film: LibraryCard | null = result?.item ?? null;
  const backdrop = film?.primary_item.artwork.backdrop_thumb_local || film?.primary_item.artwork.backdrop_local;
  const durationMinutes = film?.primary_item.video?.duration_seconds
    ? Math.round(film.primary_item.video.duration_seconds / 60)
    : film?.runtime_minutes ?? null;

  return (
    <>
      <IconButton
        variant="ghost"
        aria-label={t("randomPick")}
        title={t("randomPick")}
        aria-haspopup="dialog"
        aria-expanded={open}
        icon={<Dices className="h-4 w-4" />}
        onClick={handleOpen}
      />
      <Dialog
        open={open}
        onClose={handleClose}
        closeLabel={t("close")}
        ariaLabelledBy={titleId}
        size="md"
        glass={false}
        panelClassName="max-h-[85dvh] overflow-y-auto rounded-media p-6 sm:p-8"
      >
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <h2 id={titleId} className="type-section-title text-ink">{t("randomPickTitle")}</h2>
            {result && result.total > 0 ? (
              <p className="mt-1 text-xs text-ink-subtle">
                {t("randomPickSubtitle", { count: result.total })}
              </p>
            ) : null}
          </div>
          <IconButton variant="ghost" aria-label={t("close")} icon={<X className="h-5 w-5" />} onClick={handleClose} />
        </div>

        <div className="mt-6">
          {loading && !film ? (
            <StateMessage state="loading">{t("randomPickLoading")}</StateMessage>
          ) : error ? (
            <div className="space-y-4">
              <StateMessage state="error">{t("randomPickFailed")}</StateMessage>
              <Button size="sm" variant="secondary" icon={<RefreshCw className="h-3.5 w-3.5" />} onClick={() => handlePickAnother(film?.id)}>
                {t("randomPickAnother")}
              </Button>
            </div>
          ) : !film ? (
            <StateMessage>{t("randomPickEmpty")}</StateMessage>
          ) : (
            <div className="space-y-5">
              {backdrop ? (
                <div className="relative aspect-video w-full overflow-hidden rounded-control border border-line bg-surface">
                  <Image
                    src={API.mediaUrl(backdrop)}
                    alt={film.title}
                    fill
                    unoptimized
                    sizes="(max-width: 768px) 92vw, 36rem"
                    className="object-cover"
                  />
                </div>
              ) : null}
              <div className="space-y-2">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <h3 className="text-xl font-semibold tracking-tight text-ink sm:text-2xl">{film.title}</h3>
                  {film.year ? <span className="font-serif text-base italic text-ink-subtle">{film.year}</span> : null}
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-muted">
                  <span className="inline-flex items-center gap-1">
                    {film.profile_state.watched ? <Check className="h-3.5 w-3.5" aria-hidden="true" /> : null}
                    {t(film.profile_state.watched ? "randomPickWatched" : "randomPickUnwatched")}
                  </span>
                  {durationMinutes ? <span>· {t("randomPickRuntime", { minutes: durationMinutes })}</span> : null}
                  {film.directors?.length ? <span>· {film.directors.slice(0, 2).join(", ")}</span> : null}
                  {film.genres?.length ? <span>· {film.genres.slice(0, 3).join(" / ")}</span> : null}
                </div>
                {film.overview ? (
                  <p className="line-clamp-3 text-sm leading-6 text-ink-subtle">{film.overview}</p>
                ) : null}
              </div>
              <div className="flex flex-wrap items-center justify-end gap-3 border-t border-line pt-4">
                <Button
                  size="sm"
                  variant="secondary"
                  className="rounded-pill px-4"
                  icon={<RefreshCw className="h-3.5 w-3.5" />}
                  busy={loading}
                  disabled={loading || (result?.total ?? 0) <= 1}
                  onClick={() => handlePickAnother(film.id)}
                >
                  {t("randomPickAnother")}
                </Button>
                <ButtonLink
                  href={`/library/${film.id}`}
                  size="sm"
                  variant="primary"
                  className="rounded-pill px-5"
                  onClick={handleClose}
                >
                  {t("randomPickOpen")} <ArrowUpRight className="ml-1 h-4 w-4" aria-hidden="true" />
                </ButtonLink>
              </div>
            </div>
          )}
        </div>
      </Dialog>
    </>
  );
}
