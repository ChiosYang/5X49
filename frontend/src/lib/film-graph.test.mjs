import test from 'node:test';
import assert from 'node:assert/strict';
import {
  filterFilmGraph,
  graphEdgeTier,
  isFilmGraphCacheKey,
  isAffectedGraphCacheKey,
  isGenealogyEdge,
  isIncomingEdge,
  trimEdgeSegment,
} from './film-graph.ts';

const baseGraph = {
  root: { id: 'film_root', entity_type: 'film', display_label: 'A Better Tomorrow', release_year: 1986, in_library: true },
  nodes: [
    { id: 'film_root', entity_type: 'film', display_label: 'A Better Tomorrow', release_year: 1986, in_library: true },
    { id: 'person_dir', entity_type: 'person', display_label: 'John Woo', in_library: false },
    { id: 'con_genre', entity_type: 'concept', display_label: 'Action', concept_kind: 'genre', in_library: false },
    { id: 'film_remake', entity_type: 'film', display_label: 'A Better Tomorrow', release_year: 2010, in_library: true },
    { id: 'film_ext', entity_type: 'film', display_label: 'Le Samourai', release_year: 1967, in_library: false },
    { id: 'con_theme', entity_type: 'concept', display_label: 'Brotherhood', concept_kind: 'theme', in_library: false },
  ],
  edges: [
    { id: 'assertion:genre', edge_kind: 'assertion', subject_id: 'film_root', object_id: 'con_genre', relation: 'HAS_GENRE', direction: 'subject_to_object', source_scope: 'factual', review_status: 'accepted', source_kinds: ['nfo'], active_evidence_count: 0, conflicted: false },
    { id: 'credit:dir', edge_kind: 'credit', subject_id: 'film_root', object_id: 'person_dir', relation: 'DIRECTED_BY', direction: 'subject_to_object', source_scope: 'factual', review_status: 'accepted', source_kinds: ['nfo'], active_evidence_count: 0, conflicted: false },
    { id: 'assertion:remake', edge_kind: 'assertion', subject_id: 'film_remake', object_id: 'film_root', relation: 'REMAKE_OF', direction: 'subject_to_object', source_scope: 'inferred', review_status: 'proposed', source_kinds: ['analysis_run'], active_evidence_count: 1, conflicted: false },
    { id: 'assertion:influence', edge_kind: 'assertion', subject_id: 'film_root', object_id: 'film_ext', relation: 'INFLUENCED_BY', direction: 'subject_to_object', source_scope: 'curated', review_status: 'accepted', source_kinds: ['user'], active_evidence_count: 0, conflicted: false },
    { id: 'assertion:theme', edge_kind: 'assertion', subject_id: 'film_root', object_id: 'con_theme', relation: 'HAS_THEME', direction: 'subject_to_object', source_scope: 'inferred', review_status: 'accepted', source_kinds: ['analysis_run'], active_evidence_count: 0, conflicted: false },
  ],
  truncated: false,
  visibility_policy: 'graph-visibility.v2',
  projection_version: 'film-graph.v1',
};

test('classifies factual, confirmed genealogy, and inferred genealogy tiers accurately', () => {
  assert.equal(isGenealogyEdge(baseGraph.edges[0]), false);
  assert.equal(isGenealogyEdge(baseGraph.edges[1]), false);
  assert.equal(isGenealogyEdge(baseGraph.edges[2]), true);
  assert.equal(graphEdgeTier(baseGraph.edges[0]), 'factual');
  assert.equal(graphEdgeTier(baseGraph.edges[2]), 'inferred');
  assert.equal(graphEdgeTier(baseGraph.edges[3]), 'confirmed');
  assert.equal(graphEdgeTier(baseGraph.edges[4]), 'confirmed');
});

test('detects incoming film-to-film edges relative to the root film', () => {
  assert.equal(isIncomingEdge(baseGraph.edges[2], 'film_root'), true);
  assert.equal(isIncomingEdge(baseGraph.edges[2], 'film_remake'), false);
  assert.equal(isIncomingEdge(baseGraph.edges[3], 'film_root'), false);
});

test('filters graph layers cleanly and falls back when a requested layer becomes empty', () => {
  const all = filterFilmGraph(baseGraph, 'all');
  assert.deepEqual(all.counts, { all: 5, genealogy: 3, factual: 2 });
  assert.equal(all.hasFactual, true);
  assert.equal(all.hasConfirmed, true);
  assert.equal(all.hasInferred, true);
  assert.equal(all.hasExternalFilm, true);
  // Genealogy film nodes appear ahead of factual nodes in radial layout order.
  assert.deepEqual(all.relatedNodes.slice(0, 3).map((node) => node.id), ['film_ext', 'film_remake', 'con_theme']);

  const genealogyOnly = filterFilmGraph(baseGraph, 'genealogy');
  assert.equal(genealogyOnly.activeFilter, 'genealogy');
  assert.equal(genealogyOnly.edges.length, 3);
  assert.equal(genealogyOnly.hasFactual, false);
  assert.equal(genealogyOnly.nodes.some((node) => node.id === 'person_dir'), false);

  const factualOnly = filterFilmGraph(baseGraph, 'factual');
  assert.equal(factualOnly.activeFilter, 'factual');
  assert.equal(factualOnly.edges.length, 2);
  assert.equal(factualOnly.hasInferred, false);
  assert.equal(factualOnly.hasExternalFilm, false);

  const factualOnlyGraph = { ...baseGraph, edges: baseGraph.edges.slice(0, 2) };
  assert.equal(filterFilmGraph(factualOnlyGraph, 'genealogy').activeFilter, 'all');
});

test('matches film graph cache keys with or without query strings', () => {
  assert.equal(isFilmGraphCacheKey('/api/films/film_1/graph', 'film_1'), true);
  assert.equal(isFilmGraphCacheKey('/api/films/film_1/graph?include_genealogy=true', 'film_1'), true);
  assert.equal(isFilmGraphCacheKey('/api/films/film_2/graph?include_genealogy=true', 'film_1'), false);
  assert.equal(isFilmGraphCacheKey('/api/films/film_2/graph?include_genealogy=true'), true);
  assert.equal(isFilmGraphCacheKey('/api/films/film_1/graphx', 'film_1'), false);
  assert.equal(isFilmGraphCacheKey(['/api/films/film_1/graph?include_genealogy=true']), true);
});

test('a hide clears global searches even when the hidden film is not a seed', () => {
  for (const url of ['/api/graph/explore?seed_id=film_other', '/api/graph/path?from_film_id=a&to_film_id=b', '/api/profile/achievements/A11']) {
    assert.equal(isAffectedGraphCacheKey([url], 'film_hidden'), true);
  }
  assert.equal(isAffectedGraphCacheKey('/api/films/film_other/graph', 'film_hidden'), false);
  assert.equal(isAffectedGraphCacheKey('/api/graph/analysis-batches/preview'), false);
});

test('trims directed SVG edge endpoints cleanly outside node circles', () => {
  const trimmed = trimEdgeSegment({ x: 0, y: 0 }, { x: 100, y: 0 }, 20, 10);
  assert.deepEqual(trimmed, { x1: 20, y1: 0, x2: 90, y2: 0 });
  const tiny = trimEdgeSegment({ x: 0, y: 0 }, { x: 10, y: 0 }, 20, 10);
  assert.deepEqual(tiny, { x1: 0, y1: 0, x2: 10, y2: 0 });
});
