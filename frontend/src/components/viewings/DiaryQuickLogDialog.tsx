"use client";

import { ArrowLeft, Check, Search, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { Dialog } from "@/components/ui/Dialog";
import { Button, IconButton } from "@/components/ui/Button";
import { StateMessage } from "@/components/ui/Feedback";
import ViewingInlineEditor from "@/components/viewings/ViewingInlineEditor";
import { API } from "@/lib/api";
import type { LibraryCard, LibraryCardPage } from "@/types/movie";

interface DiaryQuickLogDialogProps {
  open: boolean;
  onClose: () => void;
  onSaved?: () => void | Promise<void>;
}

export default function DiaryQuickLogDialog({ open, onClose, onSaved }: DiaryQuickLogDialogProps) {
  const t = useTranslations("Diary");
  const titleId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<LibraryCard[]>([]);
  const [loading, setLoading] = useState(false);
  const [picked, setPicked] = useState<LibraryCard | null>(null);
  const [editorBusy, setEditorBusy] = useState(false);
  const [saving, setSaving] = useState(false);

  const handleClose = () => {
    if (saving) return;
    setPicked(null);
    setQuery("");
    onClose();
  };

  useEffect(() => {
    if (!open || picked) return;
    const frame = requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }));
    return () => cancelAnimationFrame(frame);
  }, [open, picked]);

  useEffect(() => {
    if (!open || picked) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setLoading(true);
      try {
        const params = new URLSearchParams({
          limit: "8",
          card_only: "true",
          rank_exact: "true",
        });
        const trimmed = query.trim();
        if (trimmed) params.set("q", trimmed);
        const response = await fetch(API.libraryFilmPage(params), { signal: controller.signal });
        if (!response.ok) throw new Error("fetch_failed");
        const page = await response.json() as LibraryCardPage;
        if (!controller.signal.aborted) setResults(page.items || []);
      } catch {
        if (!controller.signal.aborted) setResults([]);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, query.trim() ? 160 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [open, picked, query]);

  return (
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
          <h2 id={titleId} className="type-section-title text-ink">{t("quickLogTitle")}</h2>
          {picked ? (
            <p className="mt-1 truncate text-sm text-ink-muted">
              {picked.title}{picked.year ? ` (${picked.year})` : ""}
            </p>
          ) : (
            <p className="mt-1 text-sm text-ink-subtle">{t("quickLogPrompt")}</p>
          )}
        </div>
        <IconButton
          variant="ghost"
          aria-label={t("close")}
          disabled={saving}
          icon={<X className="h-5 w-5" />}
          onClick={handleClose}
        />
      </div>

      {!picked ? (
        <div className="mt-6 space-y-4">
          <label className="relative block">
            <span className="sr-only">{t("quickLogSearchLabel")}</span>
            <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-ink-subtle" />
            <input
              ref={inputRef}
              type="search"
              maxLength={200}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("quickLogSearchPlaceholder")}
              aria-label={t("quickLogSearchLabel")}
              autoComplete="off"
              className="focus-ring h-11 w-full border border-line-strong bg-surface-raised pr-3 pl-10 text-sm text-ink placeholder:text-ink-subtle"
            />
          </label>
          {loading ? (
            <StateMessage state="loading">{t("loading")}</StateMessage>
          ) : results.length === 0 ? (
            <p className="py-6 text-center text-sm text-ink-subtle">{t("quickLogEmpty")}</p>
          ) : (
            <ul className="divide-y divide-line border-y border-line">
              {results.map((film) => (
                <li key={film.id}>
                  <button
                    type="button"
                    className="focus-ring duration-fast flex min-h-12 w-full items-center justify-between gap-3 px-2 py-2.5 text-left transition-colors hover:bg-surface-raised"
                    onClick={() => setPicked(film)}
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-ink">{film.title}</p>
                      <p className="mt-0.5 text-xs text-ink-subtle">
                        {film.year || t("yearUnknown")}
                        {film.directors?.length ? ` · ${film.directors.slice(0, 2).join(", ")}` : ""}
                      </p>
                    </div>
                    {film.profile_state.watched ? (
                      <span className="inline-flex shrink-0 items-center gap-1 rounded-pill border border-line px-2.5 py-0.5 text-[11px] text-ink-muted">
                        <Check className="h-3 w-3" aria-hidden="true" />
                        {t("quickLogWatched")}
                      </span>
                    ) : null}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <div className="mt-5">
          <Button
            size="sm"
            variant="ghost"
            disabled={editorBusy}
            icon={<ArrowLeft className="h-3.5 w-3.5" />}
            onClick={() => setPicked(null)}
          >
            {t("quickLogChangeFilm")}
          </Button>
          <ViewingInlineEditor
            key={picked.id}
            filmId={picked.id}
            onBusyChange={setEditorBusy}
            onSavingChange={setSaving}
            onCancel={handleClose}
            onSaved={onSaved}
          />
        </div>
      )}
    </Dialog>
  );
}
