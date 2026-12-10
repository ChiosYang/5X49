"use client";

import { useId, useMemo, useState } from "react";
import { useTranslations } from "next-intl";

import { Link, useRouter } from "@/i18n/routing";
import { useFilmGraph } from "@/hooks/useFilm";
import { graphNodeHref } from "@/lib/explore";
import {
  DIRECTED_FILM_RELATIONS,
  filterFilmGraph,
  graphEdgeTier,
  isIncomingEdge,
  trimEdgeSegment,
  type GraphLayerFilter,
} from "@/lib/film-graph";
import type { GraphEdge } from "@/types/movie";


const VIEW_WIDTH = 640;
const VIEW_HEIGHT = 480;
const CENTER_X = VIEW_WIDTH / 2;
const CENTER_Y = VIEW_HEIGHT / 2;
const RADIUS_X = 182;
const RADIUS_Y = 154;
const KNOWN_SOURCE_KINDS = new Set([
  "analysis_run",
  "curated",
  "user",
  "rule",
  "nfo",
  "tmdb",
  "filename",
]);
const INCOMING_RELATION_KEYS = new Set([
  "INFLUENCED_BY",
  "REMAKE_OF",
  "ADAPTED_FROM",
  "VISUALLY_SIMILAR_TO",
]);

type NodePosition = {
  x: number;
  y: number;
  labelX: number;
  labelY: number;
  textAnchor: "start" | "middle" | "end";
};

const point = (index: number, count: number): NodePosition => {
  const angle = -Math.PI / 2 + (index * Math.PI * 2) / Math.max(count, 1);
  const cos = Math.cos(angle);
  const sin = Math.sin(angle);
  const x = CENTER_X + cos * RADIUS_X;
  const y = CENTER_Y + sin * RADIUS_Y;

  if (Math.abs(cos) <= 0.22) {
    return { x, y, labelX: 0, labelY: sin < 0 ? -15 : 20, textAnchor: "middle" };
  }
  return {
    x,
    y,
    labelX: cos > 0 ? 12 : -12,
    labelY: 4,
    textAnchor: cos > 0 ? "start" : "end",
  };
};

const shortLabel = (value: string) => {
  let units = 0;
  let cut = 0;
  for (const char of value) {
    units += /[\u3000-\u9fff\uf900-\ufaff]/.test(char) ? 1.7 : 1;
    if (units > 17) return `${value.slice(0, cut)}…`;
    cut += char.length;
  }
  return value;
};

export default function FilmGraphPanel({ filmId }: { filmId: string }) {
  return <FilmGraphPreview key={filmId} filmId={filmId} />;
}

function FilmGraphPreview({ filmId }: { filmId: string }) {
  const t = useTranslations("FilmGraph");
  const [includeGenealogy, setIncludeGenealogy] = useState(false);
  return (
    <>
      <label className="mx-8 mt-6 flex items-start gap-3 text-sm text-ink-muted md:mx-16">
        <input type="checkbox" className="focus-ring mt-1" checked={includeGenealogy}
          onChange={event => setIncludeGenealogy(event.target.checked)} />
        {t("previewGenealogy")}
      </label>
      <FilmGraphContent filmId={filmId} includeGenealogy={includeGenealogy} />
    </>
  );
}

function FilmGraphContent({ filmId, includeGenealogy }: { filmId: string; includeGenealogy: boolean }) {
  const t = useTranslations("FilmGraph");
  const router = useRouter();
  const markerUid = useId().replace(/:/g, "");
  const [filter, setFilter] = useState<GraphLayerFilter>("all");
  const { data, error, isLoading } = useFilmGraph(filmId, { includeGenealogy });

  const filtered = useMemo(
    () => (data ? filterFilmGraph(data, filter) : null),
    [data, filter],
  );

  const layout = useMemo(() => {
    if (!data || !filtered) return new Map<string, NodePosition>();
    return new Map<string, NodePosition>([
      [data.root.id, { x: CENTER_X, y: CENTER_Y, labelX: 0, labelY: 32, textAnchor: "middle" }],
      ...filtered.relatedNodes.map(
        (node, index) => [node.id, point(index, filtered.relatedNodes.length)] as const,
      ),
    ]);
  }, [data, filtered]);

  if (isLoading) {
    return <section className="border-b border-line-strong px-8 py-10 text-ink-subtle md:px-16" aria-live="polite">{t("loading")}</section>;
  }
  if (error) {
    return <section className="border-b border-line-strong px-8 py-10 text-danger md:px-16" role="status">{t("error")}</section>;
  }
  if (!data || !filtered || data.edges.length === 0) {
    return (
      <section className="border-b border-line-strong px-8 py-10 md:px-16">
        <span className="type-label text-ink-subtle">{t("title")}</span>
        <p className="mt-4 text-ink-muted">{t("empty")}</p>
      </section>
    );
  }

  const nodeById = new Map(filtered.nodes.map((node) => [node.id, node]));
  const relationTarget = (edge: GraphEdge) => nodeById.get(
    edge.subject_id === filmId ? edge.object_id : edge.subject_id,
  );
  const relationLabel = (edge: GraphEdge) => {
    if (isIncomingEdge(edge, filmId) && INCOMING_RELATION_KEYS.has(edge.relation)) {
      return t(`incomingRelationsMap.${edge.relation}` as never);
    }
    return t(`relationsMap.${edge.relation}` as never);
  };
  const tierLabel = (edge: GraphEdge) => {
    const tier = graphEdgeTier(edge);
    if (tier === "factual") return null;
    if (tier === "inferred") return t("tiers.inferred");
    return edge.source_scope === "curated" ? t("tiers.curated") : t("tiers.accepted");
  };
  const sourceLabel = (edge: GraphEdge) => {
    const labels = edge.source_kinds.map((kind) =>
      KNOWN_SOURCE_KINDS.has(kind) ? t(`sourceKinds.${kind}` as never) : kind,
    );
    return labels.join(" · ") || t("structured");
  };

  const confirmedArrowId = `graph-arrow-confirmed-${markerUid}`;
  const inferredArrowId = `graph-arrow-inferred-${markerUid}`;
  const showLayerFilter = filtered.counts.genealogy > 0 && filtered.counts.factual > 0;
  const filterOptions: { key: GraphLayerFilter; count: number }[] = [
    { key: "all", count: filtered.counts.all },
    { key: "genealogy", count: filtered.counts.genealogy },
    { key: "factual", count: filtered.counts.factual },
  ];
  const showLegend = filtered.hasConfirmed || filtered.hasInferred || filtered.hasExternalFilm;

  return (
    <section className="border-b border-line-strong px-8 py-10 md:px-16" aria-labelledby="film-graph-title">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <span className="type-label text-ink-subtle">{t("eyebrow")}</span>
          <h2 id="film-graph-title" className="type-section-title mt-2 text-ink">{t("title")}</h2>
        </div>

        {showLayerFilter ? (
          <div
            className="inline-flex max-w-full flex-wrap items-stretch border border-line-strong bg-surface-raised"
            role="group"
            aria-label={t("layerFilterLabel")}
          >
            {filterOptions.map((option) => {
              const active = filtered.activeFilter === option.key;
              return (
                <button
                  key={option.key}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setFilter(option.key)}
                  className="focus-ring duration-fast inline-flex min-h-10 items-center px-3.5 text-xs font-medium tracking-wide text-ink-subtle transition-colors hover:text-ink aria-pressed:bg-inverse aria-pressed:text-inverse-ink"
                >
                  {t(`filters.${option.key}`, { count: option.count })}
                </button>
              );
            })}
          </div>
        ) : (
          <span className="type-meta text-ink-subtle">
            {filtered.counts.genealogy > 0 ? t("genealogyOnlyPolicy") : t("factualPolicy")}
          </span>
        )}
      </div>

      <div className="mt-8 grid gap-8 xl:grid-cols-[minmax(0,1.35fr)_minmax(18rem,0.65fr)]">
        <div className="min-w-0 overflow-hidden border border-line bg-surface">
          <svg viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`} className="block aspect-[4/3] w-full max-h-[38rem]" role="img" aria-label={t("diagramLabel")}>
            <defs>
              <marker
                id={confirmedArrowId}
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="5.5"
                markerHeight="5.5"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="var(--color-ink)" fillOpacity="0.85" />
              </marker>
              <marker
                id={inferredArrowId}
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="5.5"
                markerHeight="5.5"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="var(--color-ink-muted)" fillOpacity="0.9" />
              </marker>
            </defs>

            {filtered.edges.map((edge) => {
              const from = layout.get(edge.subject_id);
              const to = layout.get(edge.object_id);
              if (!from || !to) return null;
              const tier = graphEdgeTier(edge);
              const directed = tier !== "factual" && DIRECTED_FILM_RELATIONS.has(edge.relation);
              const segment = directed
                ? trimEdgeSegment(
                    from,
                    to,
                    edge.subject_id === data.root.id ? 21 : 9,
                    edge.object_id === data.root.id ? 22 : 11,
                  )
                : { x1: from.x, y1: from.y, x2: to.x, y2: to.y };

              return (
                <line
                  key={edge.id}
                  x1={segment.x1}
                  y1={segment.y1}
                  x2={segment.x2}
                  y2={segment.y2}
                  stroke={
                    tier === "confirmed"
                      ? "var(--color-ink)"
                      : tier === "inferred"
                        ? "var(--color-ink-muted)"
                        : "var(--color-line-strong)"
                  }
                  strokeWidth={tier === "confirmed" ? 1.4 : tier === "inferred" ? 1.2 : 1}
                  strokeOpacity={tier === "confirmed" ? 0.85 : tier === "inferred" ? 0.9 : 0.65}
                  strokeDasharray={tier === "inferred" ? "4 3" : undefined}
                  markerEnd={
                    directed
                      ? `url(#${tier === "confirmed" ? confirmedArrowId : inferredArrowId})`
                      : undefined
                  }
                />
              );
            })}

            {filtered.nodes.map((node) => {
              const position = layout.get(node.id);
              if (!position) return null;
              const isRoot = node.id === data.root.id;
              const isExternalFilm = !isRoot && node.entity_type === "film" && !node.in_library;
              const href = graphNodeHref(node, filmId);
              const label = `${node.display_label}${node.release_year ? `, ${node.release_year}` : ""}`;
              const nodeGraphic = (
                <g transform={`translate(${position.x} ${position.y})`}>
                  {isRoot && (
                    <circle
                      r={18}
                      fill="none"
                      stroke="var(--color-line-strong)"
                      strokeWidth={1}
                      strokeOpacity="0.6"
                    />
                  )}
                  <circle
                    r={isRoot ? 10 : node.entity_type === "film" ? 5.5 : 4.5}
                    fill={
                      isRoot
                        ? "var(--color-inverse)"
                        : isExternalFilm
                          ? "var(--color-surface)"
                          : node.entity_type === "film"
                            ? "var(--color-ink)"
                            : "var(--color-surface-raised)"
                    }
                    stroke={
                      isRoot
                        ? "var(--color-ink)"
                        : node.entity_type === "concept"
                          ? "var(--color-ink-subtle)"
                          : "var(--color-ink-muted)"
                    }
                    strokeWidth={isRoot ? 1.5 : 1.25}
                    strokeDasharray={isExternalFilm ? "2.5 2" : undefined}
                    className="transition-[stroke,stroke-width] duration-fast group-hover:stroke-ink group-focus-visible:stroke-ink group-focus-visible:stroke-[2.5]"
                  />
                  <text
                    x={position.labelX}
                    y={position.labelY}
                    textAnchor={position.textAnchor}
                    fill={isExternalFilm ? "var(--color-ink-muted)" : "var(--color-ink)"}
                    fontSize={isRoot ? 12.5 : 11}
                    fontWeight={isRoot ? "700" : "600"}
                    paintOrder="stroke"
                    stroke="var(--color-surface)"
                    strokeWidth={isRoot ? 5 : 4}
                    strokeLinejoin="round"
                  >
                    {shortLabel(node.display_label)}
                  </text>
                  {!isRoot && node.release_year && (
                    <text
                      x={position.labelX}
                      y={position.labelY + 12}
                      textAnchor={position.textAnchor}
                      fill="var(--color-ink-subtle)"
                      fontSize="9.5"
                      paintOrder="stroke"
                      stroke="var(--color-surface)"
                      strokeWidth="3.5"
                      strokeLinejoin="round"
                    >
                      {node.release_year}
                    </text>
                  )}
                </g>
              );
              if (!href) {
                return <g key={node.id} role="group" aria-label={label}>{nodeGraphic}</g>;
              }
              return (
                <Link
                  key={node.id}
                  href={href}
                  prefetch={false}
                  aria-label={label}
                  className="group cursor-pointer focus:outline-none"
                  onKeyDown={(event) => {
                    if (event.key === " ") {
                      event.preventDefault();
                      router.push(href);
                    }
                  }}
                >
                  {nodeGraphic}
                </Link>
              );
            })}
          </svg>

          {showLegend && (
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-line px-4 py-2.5 text-xs text-ink-subtle">
              {filtered.hasFactual && (
                <span className="inline-flex items-center gap-2">
                  <svg width="20" height="8" viewBox="0 0 20 8" aria-hidden="true">
                    <line x1="0" y1="4" x2="20" y2="4" stroke="var(--color-line-strong)" strokeWidth="1.25" />
                  </svg>
                  {t("legend.factual")}
                </span>
              )}
              {filtered.hasConfirmed && (
                <span className="inline-flex items-center gap-2">
                  <svg width="20" height="8" viewBox="0 0 20 8" aria-hidden="true">
                    <line x1="0" y1="4" x2="20" y2="4" stroke="var(--color-ink)" strokeWidth="1.5" />
                  </svg>
                  {t("legend.confirmed")}
                </span>
              )}
              {filtered.hasInferred && (
                <span className="inline-flex items-center gap-2">
                  <svg width="20" height="8" viewBox="0 0 20 8" aria-hidden="true">
                    <line x1="0" y1="4" x2="20" y2="4" stroke="var(--color-ink-muted)" strokeWidth="1.25" strokeDasharray="4 3" />
                  </svg>
                  {t("legend.inferred")}
                </span>
              )}
              {filtered.hasExternalFilm && (
                <span className="inline-flex items-center gap-2">
                  <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
                    <circle cx="6" cy="6" r="4.5" fill="var(--color-surface)" stroke="var(--color-ink-muted)" strokeWidth="1.25" strokeDasharray="2.5 2" />
                  </svg>
                  {t("legend.externalFilm")}
                </span>
              )}
            </div>
          )}
        </div>

        <div className="min-w-0">
          <h3 className="type-label text-ink-subtle">{t("relations")}</h3>
          <ul className="mt-4 max-h-[42rem] divide-y divide-line overflow-y-auto border-y border-line">
            {filtered.edges.map((edge) => {
              const target = relationTarget(edge);
              if (!target) return null;
              const href = graphNodeHref(target, filmId);
              const badge = tierLabel(edge);
              const targetLabel = target.entity_type === "film" && target.release_year
                ? t("datedTitle", { title: target.display_label, year: String(target.release_year) })
                : target.display_label;
              const content = (
                <>
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="type-badge text-ink-subtle">{relationLabel(edge)}</span>
                    {badge && (
                      <span
                        className={`rounded-pill border px-2 py-0.5 text-[10px] font-medium leading-tight ${
                          graphEdgeTier(edge) === "inferred"
                            ? "border-dashed border-line-strong text-ink-muted"
                            : "border-line-strong bg-surface-raised text-ink"
                        }`}
                      >
                        {badge}
                      </span>
                    )}
                  </span>
                  <span className="mt-1 flex items-baseline gap-1.5 break-words font-bold text-ink">
                    <span className={href ? "underline decoration-ink-subtle/60 decoration-1 underline-offset-4 transition-colors group-hover:decoration-ink" : undefined}>
                      {targetLabel}
                    </span>
                    {href && <span className="text-xs font-normal text-ink-subtle" aria-hidden="true">↗</span>}
                  </span>
                  <span className="type-meta mt-1 block text-ink-subtle">
                    {t("source", { source: sourceLabel(edge) })}
                    {edge.active_evidence_count > 0 ? ` · ${t("evidence", { count: edge.active_evidence_count })}` : ""}
                    {target.entity_type === "film" && !target.in_library ? ` · ${t("notInLibrary")}` : ""}
                  </span>
                </>
              );
              return (
                <li key={edge.id} className="py-4">
                  {href ? (
                    <Link
                      href={href}
                      className="focus-ring group block w-full min-w-0 text-left"
                      onKeyDown={(event) => {
                        if (event.key === " ") {
                          event.preventDefault();
                          router.push(href);
                        }
                      }}
                    >
                      {content}
                    </Link>
                  ) : (
                    <div className="w-full min-w-0 text-left">{content}</div>
                  )}
                </li>
              );
            })}
          </ul>
          {data.truncated && <p className="type-meta mt-4 text-warning">{t("truncated")}</p>}
        </div>
      </div>
    </section>
  );
}
