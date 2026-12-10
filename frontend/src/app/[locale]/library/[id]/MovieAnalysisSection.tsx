"use client";

import { Loader2, Network } from "lucide-react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { InlineFeedback } from "@/components/ui/Feedback";
import { useAnalyzeFilm, useFilm, useFilmAnalysis } from "@/hooks/useFilm";
import { useWorkflowCache, useWorkflows } from "@/hooks/useWorkflows";
import { API } from "@/lib/api";
import { isAffectedGraphCacheKey } from "@/lib/film-graph";
import type { LibraryFilmDetail } from "@/types/movie";
import AnalysisReviewPanel from "@/components/AnalysisReviewPanel";

export default function MovieAnalysisSection({
  filmId,
  initialFilm,
}: {
  filmId: string;
  initialFilm: LibraryFilmDetail;
}) {
  const t = useTranslations("Genealogy");
  const { mutate } = useSWRConfig();
  const { data: film = initialFilm } = useFilm(filmId, initialFilm);
  const { data: analysis, error } = useFilmAnalysis(filmId);
  const { data: reviewSummary } = useSWR<{
    relations: unknown[];
    reviews: unknown[];
    visible_relation_count: number;
    next_offset: number | null;
  }>(API.filmAnalysisReview(filmId, 0));
  const { trigger: analyze, isMutating } = useAnalyzeFilm(filmId);
  const { data: workflows } = useWorkflows();
  const { upsertWorkflow } = useWorkflowCache();
  const workflow = workflows?.find(item => item.type === "analysis.analyze_film" && item.subject_id === filmId);
  const workflowActive = workflow?.status === "queued" || workflow?.status === "running";
  const observedActiveFilm = useRef<string | null>(null);
  const [triggerFailed, setTriggerFailed] = useState(false);
  const running = isMutating || workflowActive || film.analysis.status === "queued" ||
    film.analysis.status === "running" || analysis?.status === "running";
  const errorCode = workflow?.error_code || analysis?.run.error_code;
  const failureMessage = errorCode === "analysis_rate_limited" ? "rateLimited"
    : errorCode === "analysis_provider_not_configured" ? "providerNotConfigured" : "failedStatus";

  useEffect(() => {
    if (workflowActive) {
      observedActiveFilm.current = filmId;
      return;
    }
    // A busy queue can evict a completed workflow from the recent list.
    if (!workflow?.id && observedActiveFilm.current !== filmId) return;
    observedActiveFilm.current = null;
    void Promise.all([
      mutate(API.libraryFilm(filmId)), mutate(API.filmAnalysis(filmId)),
      mutate(API.filmAnalysisReview(filmId)),
      mutate(key => isAffectedGraphCacheKey(key), undefined, { revalidate: true }),
    ]).catch(() => undefined);
  }, [filmId, mutate, workflow?.id, workflow?.status, workflowActive]);

  const triggerAnalysis = async () => {
    if (running) return;
    setTriggerFailed(false);
    try {
      const accepted = await analyze();
      upsertWorkflow(accepted.workflow);
    } catch {
      setTriggerFailed(true);
    }
  };

  const hasAnalysis = Boolean(analysis);
  const hasSharedContent = Boolean(
    reviewSummary &&
      (reviewSummary.relations.length > 0 || reviewSummary.reviews.length > 0 || reviewSummary.next_offset != null),
  );
  const expanded = hasAnalysis || hasSharedContent;

  return (
    <section
      id="film-analysis"
      tabIndex={-1}
      className={
        expanded
          ? "space-y-8 border-b border-line-strong px-8 py-12 md:px-16 md:py-14"
          : "space-y-4 border-b border-line-strong px-8 py-7 md:px-16 md:py-8"
      }
    >
      <div className={expanded ? "flex flex-wrap items-center justify-between gap-6 border-b border-line pb-6" : "flex flex-wrap items-center justify-between gap-4"}>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          <h2 className={expanded ? "type-section-title text-ink" : "text-lg font-semibold tracking-tight text-ink"}>{t("title")}</h2>
          {(!expanded || running) && !error && (
            <div className="flex items-center gap-2 text-ink-subtle">
              {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Network className="h-3.5 w-3.5" />}
              <span className="type-meta">{running ? t("analyzing") : t("pendingStatus")}</span>
            </div>
          )}
        </div>
        <Button size="sm" onClick={triggerAnalysis} disabled={running} busy={running} variant="primary" className="rounded-pill px-5">
          {running ? t("analyzing") : t("trigger")}
        </Button>
      </div>

      {!running && (error || triggerFailed || workflow?.status === "failed" || analysis?.status === "failed") && (
        <InlineFeedback tone="error">{t(failureMessage)}</InlineFeedback>
      )}

      <AnalysisReviewPanel key={`${filmId}:${analysis?.run.id ?? ""}:${analysis?.status ?? ""}`} film={film} analysis={analysis} />
    </section>
  );
}
