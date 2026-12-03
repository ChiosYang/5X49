"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import useSWR, { mutate } from "swr";
import { useLocale, useTranslations } from "next-intl";
import { Button } from "@/components/ui/Button";
import MoreActions from "@/components/ui/MoreActions";
import { Dialog } from "@/components/ui/Dialog";
import { FormField, Select, TextInput } from "@/components/ui/FormControls";
import { InlineFeedback } from "@/components/ui/Feedback";
import { API } from "@/lib/api";
import { Link } from "@/i18n/routing";
import { useAnalysisTranslation } from "@/hooks/useAnalysisTranslation";
import type { FilmAnalysisTarget, FilmAnalysisView, LibraryFilmSummary } from "@/types/movie";

const predicates = ["INFLUENCED_BY", "REMAKE_OF", "ADAPTED_FROM", "VISUALLY_SIMILAR_TO", "HAS_THEME", "HAS_MOVEMENT", "HAS_VISUAL_STYLE", "HAS_MICRO_GENRE"];
interface Relation {
  id: string; predicate: string; revision: string;
  direction: "subject_to_target" | "target_to_subject";
  target: FilmAnalysisTarget & { in_library: boolean };
  rationale?: string | null;
  review_status: "proposed" | "accepted" | "rejected";
  source_scope: "inferred" | "curated";
  analysis_film_ids: string[];
  hidden: boolean;
  evidence: Array<{ id: string; source_title: string; source_uri: string; claim: string; stances: string[] }>;
}
interface Review {
  id: string; predicate?: string | null; revision: string;
  candidate_kind: string; reason_code: string;
  candidate_summary: { target?: FilmAnalysisTarget; direction?: string; rationale?: string };
  status: "open" | "resolved" | "dismissed";
}
interface ReviewPage { relations: Relation[]; reviews: Review[]; visible_relation_count: number; next_offset: number | null }
type Editing = { kind: "relation"; item: Relation } | { kind: "review"; item: Review };

function genealogyReturn(filmId: string): { relationId: string; offset: number } | null {
  if (typeof window === "undefined") return null;
  const entry = window.history.state?.genealogyReturn;
  return entry?.filmId === filmId && typeof entry.relationId === "string"
    && Number.isSafeInteger(entry.offset) && entry.offset >= 0 ? entry : null;
}

function needsIdentification(row: Review) {
  const target = row.candidate_summary.target;
  return row.status === "open" && Boolean(target?.display_name || target?.entity_id)
    && ["assertion", "entity_reference"].includes(row.candidate_kind)
    && (row.reason_code === "ambiguous_reference" || row.reason_code === "identity_conflict"
      || (target?.entity_type === "film" && row.reason_code === "unresolved_reference"));
}

export default function AnalysisReviewPanel({ film, analysis }: {
  film: Pick<LibraryFilmSummary, "id" | "title" | "year">;
  analysis?: FilmAnalysisView | null;
}) {
  const filmId = film.id;
  const t = useTranslations("AnalysisReview");
  const g = useTranslations("Genealogy");
  const locale = useLocale();
  const pathname = usePathname();
  const panel = useRef<HTMLDivElement>(null);
  const [offset, setOffset] = useState<number>(() => genealogyReturn(filmId)?.offset ?? 0);
  const [showOriginal, setShowOriginal] = useState(false);
  const analysisSucceeded = analysis?.status === "succeeded";
  const { data, error, isLoading, mutate: refresh } = useSWR<ReviewPage>(API.filmAnalysisReview(filmId, offset));
  const hasRelations = Boolean(data?.relations.length);
  const translation = useAnalysisTranslation(filmId, analysisSucceeded ? analysis.run.id : null, locale, offset, analysisSucceeded || hasRelations);
  const localized = showOriginal ? undefined : translation.data?.fields;
  const hasTranslatedFields = Object.keys(translation.data?.fields ?? {}).length > 0;
  const displayText = (slot: string, source: string) => {
    const entry = localized?.[slot];
    return entry?.original === source ? entry.text : source;
  };
  const [editing, setEditing] = useState<Editing | null>(null);
  const [predicate, setPredicate] = useState(predicates[0]);
  const [direction, setDirection] = useState("subject_to_target");
  const [query, setQuery] = useState("");
  const [target, setTarget] = useState<FilmAnalysisTarget | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [saved, setSaved] = useState(false);
  const readingTitle = useRef<HTMLHeadingElement>(null);
  const referenceOnly = editing?.kind === "review" && editing.item.candidate_kind === "entity_reference";
  const referenceType = referenceOnly ? editing.item.candidate_summary.target?.entity_type : undefined;
  const targets = useSWR<FilmAnalysisTarget[]>(editing ? API.filmAnalysisTargets(filmId, predicate, query, referenceType) : null);
  const filmTarget = predicates.indexOf(predicate) < 4;

  useEffect(() => {
    const entry = genealogyReturn(filmId);
    if (!entry || !data || offset !== entry.offset || !pathname.endsWith(`/${filmId}`)) return;
    const frame = requestAnimationFrame(() => {
      const link = panel.current?.querySelector<HTMLAnchorElement>(`a[data-relation-id="${CSS.escape(entry.relationId)}"]`);
      if (!link || link.closest("[inert]") || window.history.state?.genealogyReturn?.filmId !== filmId) return;
      const disclosure = link.closest("details");
      if (disclosure) disclosure.open = true;
      link.focus({ preventScroll: true });
      link.scrollIntoView({ block: "nearest", behavior: "instant" });
      window.history.replaceState({ ...window.history.state, genealogyReturn: null }, "");
    });
    return () => cancelAnimationFrame(frame);
  }, [data, filmId, offset, pathname]);

  const edit = (entry: Editing) => {
    setEditing(entry);
    setPredicate(entry.item.predicate || predicates[0]);
    setDirection(entry.kind === "relation" ? entry.item.direction : entry.item.candidate_summary.direction || "subject_to_target");
    setQuery(""); setTarget(null); setFailure(""); setSaved(false);
  };
  const submit = async (url: string, payload: object, visibilityOnly = false) => {
    if (busy) return;
    setBusy(true); setFailure(""); setSaved(false);
    try {
      const response = await fetch(url, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.detail?.code === "stale_review" ? "stale" : response.status === 409 ? "conflict" : "failed");
      }
      setEditing(null); setSaved(true);
      if (visibilityOnly) {
        await refresh();
        readingTitle.current?.focus({ preventScroll: true });
      } else {
        // The old and corrected relationships can already be cached on other film pages.
        await Promise.all([
          mutate(key => {
            const url = Array.isArray(key) ? key[0] : key;
            return typeof url === "string" && /\/analysis-(review\?|translation\/)/.test(url);
          }, undefined, { revalidate: true }),
          mutate(API.filmAnalysis(filmId)), mutate(API.filmGraph(filmId)), mutate(API.libraryFilm(filmId)),
        ]);
      }
    } catch (issue) {
      setFailure(issue instanceof Error ? issue.message : "failed");
    } finally { setBusy(false); }
  };
  const correct = () => {
    if (!editing || !target) return;
    const correction = { predicate, direction: filmTarget ? direction : "subject_to_target", target_entity_id: target.entity_id };
    if (editing.kind === "relation") {
      void submit(API.assertionReview(filmId, editing.item.id), { revision: editing.item.revision, decision: "rejected", correction });
    } else {
      void submit(API.analysisResolution(filmId, editing.item.id), { revision: editing.item.revision, action: "resolve", correction });
    }
  };

  const datedTitle = (title: string, year?: number | null) =>
    year ? t("datedTitle", { title, year: String(year) }) : title;
  const titles = showOriginal ? undefined : translation.data?.titles;
  const termLabel = (slot: string, original: string) => {
    const term = displayText(slot, original);
    return term === original ? original : g("bilingualTerm", { term, original });
  };
  const currentTitle = datedTitle(titles?.[filmId] || film.title, film.year);
  const rejected = data?.relations.filter(row => row.review_status === "rejected") ?? [];
  const hidden = data?.relations.filter(row => row.hidden && row.review_status !== "rejected") ?? [];
  const otherReviews = data?.reviews.filter(row => !needsIdentification(row)) ?? [];
  const setHidden = (row: Relation, hidden: boolean) =>
    submit(API.assertionVisibility(filmId, row.id), { revision: row.revision, hidden }, true);
  const relationCard = (row: Relation) => {
    const name = row.target.display_name || row.target.entity_id;
    const target = datedTitle(titles?.[row.target.entity_id] || termLabel("term:" + row.target.entity_id, name), row.target.release_year);
    const incoming = row.direction === "target_to_subject";
    const message = `${incoming ? "incomingStatements" : "statements"}.${row.predicate}`;
    const parts = { subject: () => currentTitle, object: () => target };
    const statement = t.markup(message, parts);
    const linkedTitle = () => <Link href={`/library/${row.target.entity_id}`} data-relation-id={row.id}
      onNavigate={() => window.history.replaceState({ ...window.history.state, genealogyReturn: { filmId, relationId: row.id, offset } }, "")}
      className="focus-ring underline decoration-1 underline-offset-4 hover:text-ink-muted">{target}</Link>;
    const attribution = row.source_scope === "curated" ? "yourCorrection" :
      ["REMAKE_OF", "ADAPTED_FROM", "INFLUENCED_BY"].includes(row.predicate) ? "genealogyLead" : "interpretation";
    return (
      <article key={row.id} className="min-w-0 space-y-3 border border-line p-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-2">
            <p className="text-xs text-ink-subtle">{t(attribution)}
              {(row.review_status === "rejected" || (row.review_status === "accepted" && row.source_scope !== "curated"))
                && <> · {t(`states.${row.review_status}`)}</>}
            </p>
            <h4 className="break-words font-bold">{row.target.entity_type === "film" && row.target.in_library
              ? t.rich(message, { ...parts, object: linkedTitle })
              : statement}</h4>
          </div>
          {!row.hidden && row.review_status !== "rejected" &&
            <MoreActions label={t("relationActions", { relation: statement })} modalOpen={Boolean(editing)} compact>
              <Button data-more-close="" variant="ghost" className="w-full justify-start" disabled={busy} onClick={() => edit({ kind: "relation", item: row })}>{t("correct")}</Button>
              <Button data-more-close="" variant="ghost" className="w-full justify-start" disabled={busy} onClick={() => void setHidden(row, true)}>{t("hide")}</Button>
            </MoreActions>}
        </div>
        {row.source_scope === "inferred" && row.target.entity_type === "film" && row.analysis_film_ids.includes(row.target.entity_id) &&
          <p className="type-meta break-words">{t(row.analysis_film_ids.includes(filmId) ? "fromBothFilms" : "fromFilm", { film: target })}</p>}
        {row.rationale && <p className="break-words text-sm text-ink-muted">{displayText("relation:" + row.id, row.rationale)}</p>}
        {row.evidence.length ? (
          <div className="space-y-2">
            <p className="type-meta text-ink-subtle">{t("sources")}</p>
            <ul className="space-y-2">
              {row.evidence.map(item => (
                <li key={item.id} className="break-words text-sm">
                  <a href={item.source_uri} target="_blank" rel="noreferrer" className="focus-ring font-medium underline">
                    {item.source_title}
                  </a>
                  <span className="ml-2 text-xs text-ink-subtle">{item.stances?.map(stance => t(`stances.${stance}`)).join(" · ")}</span>
                  {item.claim && <p className="mt-1 text-ink-muted">{displayText("claim:" + item.id, item.claim)}</p>}
                </li>
              ))}
            </ul>
          </div>
        ) : <p className="text-sm text-ink-subtle">{t("noSource")}</p>}
        {row.review_status === "rejected"
          ? <Button disabled={busy} onClick={() => void submit(API.assertionReview(filmId, row.id), { revision: row.revision, decision: "accepted" })}>{t("acceptPreviouslyRejected")}</Button>
          : row.hidden && <Button disabled={busy} onClick={() => void setHidden(row, false)}>{t("showAgain")}</Button>}
      </article>
    );
  };
  const reviewCard = (row: Review) => {
    const reference = row.candidate_summary.target;
    const label = titles?.[reference?.entity_id || ""] || termLabel("review-term:" + row.id,
      reference?.display_name || reference?.entity_id || t("unresolved"));
    const name = datedTitle(label, reference?.release_year);
    const question = needsIdentification(row);
    return (
      <article key={row.id} className="min-w-0 space-y-3 border border-line p-5">
        <h4 className="break-words font-bold">{question
          ? t(row.candidate_summary.target?.entity_type === "film" ? "whichFilm" : "whichTarget", { name }) : name}</h4>
        <p className="text-xs text-ink-subtle">{t(`reasons.${row.reason_code}`)}{!question && <> · {t(`states.${row.status}`)}</>}</p>
        {row.candidate_summary.rationale && <p className="break-words text-sm text-ink-muted">{displayText("review:" + row.id, row.candidate_summary.rationale)}</p>}
        <div className="flex flex-wrap gap-2">
          {row.status === "open" ? <>
            {["assertion", "entity_reference"].includes(row.candidate_kind) && <Button disabled={busy} onClick={() => edit({ kind: "review", item: row })}>{t("resolve")}</Button>}
            <Button variant="ghost" disabled={busy} onClick={() => void submit(API.analysisResolution(filmId, row.id), { revision: row.revision, action: "dismiss" })}>{t(question ? "skip" : "dismiss")}</Button>
          </> : <Button disabled={busy} onClick={() => void submit(API.analysisResolution(filmId, row.id), { revision: row.revision, action: "reopen" })}>{t("reopen")}</Button>}
        </div>
      </article>
    );
  };

  if (!analysis && !hasRelations && !data?.reviews.length && !data?.next_offset && offset === 0 && !error) return null;
  return (
    <>
      {(analysisSucceeded || analysis?.summary || hasRelations) && <div className="space-y-3">
        {analysis?.summary && <>
          <p className="max-w-4xl break-words type-editorial-lead text-ink-muted">{displayText("summary", analysis.summary)}</p>
          <p className="type-meta break-words text-ink-subtle">{g("generatedBy", { model: analysis.run.model })}</p>
        </>}
        {hasTranslatedFields && <div className="flex flex-wrap items-center gap-3 text-sm">
          <span>{g(showOriginal ? "originalText" : "machineTranslated")}</span>
          <Button size="sm" onClick={() => setShowOriginal(!showOriginal)}>{g(showOriginal ? "showTranslation" : "showOriginal")}</Button>
        </div>}
        {translation.data?.status === "pending" && <p role="status" className="text-sm text-ink-subtle">{g("translating")}</p>}
        {translation.failed && <div className="flex flex-wrap items-center gap-3 text-sm text-ink-subtle">
          <span>{g(hasTranslatedFields ? "partialTranslation" : "translationFallback")}</span>
          <Button size="sm" onClick={() => void translation.retry().catch(() => undefined)}>{g("retryTranslation")}</Button>
        </div>}
      </div>}
    <div ref={panel} className="space-y-5">
      <h3 ref={readingTitle} tabIndex={-1} className="type-section-title">{t("title")}</h3>
      {isLoading && <p role="status">{t("loading")}</p>}
      {error && <InlineFeedback tone="error">{t("loadFailed")} <Button onClick={() => void refresh()}>{t("reload")}</Button></InlineFeedback>}
      {failure && !editing && <InlineFeedback tone="error">{t(failure === "stale" ? "stale" : failure === "conflict" ? "conflict" : "failed")} <Button onClick={() => { setFailure(""); void refresh(); }}>{t("reload")}</Button></InlineFeedback>}
      {saved && <InlineFeedback tone="success">{t("saved")}</InlineFeedback>}
      {data && (analysisSucceeded || data.visible_relation_count > 0) && (
        <p aria-live="polite" className="text-sm text-ink-muted">{t("visibleRelations", { count: data.visible_relation_count })}</p>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        {data?.relations.filter(row => !row.hidden && row.review_status !== "rejected").map(relationCard)}
        {data?.reviews.filter(needsIdentification).map(reviewCard)}
      </div>
      {hidden.length > 0 && <details>
        <summary className="focus-ring w-fit cursor-pointer text-sm text-ink-muted">{t("hiddenHistory")}</summary>
        <div className="mt-3 grid gap-4 lg:grid-cols-2">{hidden.map(relationCard)}</div>
      </details>}
      {otherReviews.length > 0 && <details>
        <summary className="focus-ring w-fit cursor-pointer text-sm text-ink-muted">{t("analysisNotes")}</summary>
        <div className="mt-3 grid gap-4 lg:grid-cols-2">{otherReviews.map(reviewCard)}</div>
      </details>}
      {rejected.length > 0 && (
        <details>
          <summary className="focus-ring w-fit cursor-pointer text-sm text-ink-muted">{t("rejectedHistory")}</summary>
          <div className="mt-3 grid gap-4 lg:grid-cols-2">{rejected.map(relationCard)}</div>
        </details>
      )}
      <div className="flex gap-3">
        {offset > 0 && <Button disabled={busy} onClick={() => setOffset(Math.max(0, offset - 50))}>{t("previous")}</Button>}
        {data?.next_offset != null && <Button disabled={busy} onClick={() => setOffset(data.next_offset!)}>{t("next")}</Button>}
      </div>
      <Dialog open={Boolean(editing)} onClose={() => { if (!busy) setEditing(null); }} closeLabel={t("cancel")} ariaLabelledBy="analysis-correction-title" size="md">
        <div className="space-y-5 p-6 sm:p-8">
          <h3 id="analysis-correction-title" className="type-section-title">{t(editing?.kind === "review" ? "resolve" : "correct")}</h3>
          <p className="text-sm leading-6 text-ink-subtle">{t(referenceOnly ? "referenceHelp" :
            editing?.kind === "review" ? "resolveHelp" : "correctionHelp")}</p>
          {!referenceOnly && <FormField label={t("predicate")}><Select value={predicate} disabled={busy} onChange={(event) => { setPredicate(event.target.value); setTarget(null); }}>
            {predicates.map((value) => <option key={value} value={value}>{t(`predicates.${value}`)}</option>)}
          </Select></FormField>}
          {filmTarget && !referenceOnly && <FormField label={t("direction")}><Select value={direction} disabled={busy} onChange={(event) => setDirection(event.target.value)}>
            <option value="subject_to_target">{t("outgoing")}</option><option value="target_to_subject">{t("incoming")}</option>
          </Select></FormField>}
          <FormField label={t("target")}><TextInput value={query} maxLength={200} disabled={busy} onChange={(event) => { setQuery(event.target.value); setTarget(null); }} placeholder={t("targetPlaceholder")} /></FormField>
          <div className="max-h-52 space-y-2 overflow-y-auto" aria-label={t("target")}>
            {targets.isLoading && <p role="status">{t("loading")}</p>}
            {targets.error && <InlineFeedback tone="error">{t("loadFailed")}</InlineFeedback>}
            {targets.data?.length === 0 && <p>{t("noTargets")}</p>}
            {targets.data?.map((item) => <button type="button" key={item.entity_id} disabled={busy} aria-pressed={target?.entity_id === item.entity_id} onClick={() => setTarget(item)} className={`focus-ring block min-h-11 w-full break-words border p-3 text-left ${target?.entity_id === item.entity_id ? "border-ink bg-surface-raised" : "border-line"}`}>
              {item.display_name} {item.release_year ? `(${item.release_year})` : ""}
            </button>)}
          </div>
          {target && <p className="break-words text-sm">{t("selected", { name: target.display_name || target.entity_id })}</p>}
          {failure && <InlineFeedback tone="error">{t(failure === "stale" ? "stale" : failure === "conflict" ? "conflict" : "failed")}</InlineFeedback>}
          <div className="flex flex-wrap justify-end gap-3">
            <Button disabled={busy} onClick={() => setEditing(null)}>{t("cancel")}</Button>
            <Button variant="primary" disabled={busy || !target} busy={busy} onClick={correct}>{t(editing?.kind === "review" ? "useTarget" : "saveCorrection")}</Button>
          </div>
        </div>
      </Dialog>
    </div>
    </>
  );
}
