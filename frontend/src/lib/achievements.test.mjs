import assert from "node:assert/strict";
import test from "node:test";
import { filterBadges, hallDefaults, hallHref, hallQuery, pathEvidence, viewingLabel } from "./achievements.ts";

test("achievement addresses restore filters and reject invalid badge IDs and offsets", () => {
  const query = { ...hallDefaults, category: "world", badge: "A07", show: "next", offset: 3, status: "locked" };
  const url = new URL(hallHref(query), "https://example.test");
  assert.deepEqual(hallQuery(url.searchParams), query);
  for (const raw of ["badge=../films&offset=20", "badge=A13&show=next", "status=hidden&category=no&show=foo"]) {
    assert.deepEqual(hallQuery(new URLSearchParams(raw)), hallDefaults);
  }
  assert.equal(hallQuery(new URLSearchParams("badge=A02&show=earned&offset=-1")).offset, 0);
  assert.equal(hallQuery(new URLSearchParams("badge=A06&show=earned&country=JP")).country, "JP");
  assert.equal(hallQuery(new URLSearchParams("badge=A03&show=earned&country=JP")).country, "");
  assert.equal(hallQuery(new URLSearchParams("badge=A06&show=next&country=JP")).country, "");
  const items = [{ group: "world", unlocked: false }, { group: "world", unlocked: true }, { group: "hidden", unlocked: false }];
  assert.deepEqual(filterBadges(items, query), [items[0]]);
});

test("achievement viewing stamps keep unknown dates and year precision", () => {
  assert.equal(viewingLabel(null, "unknown", "Unknown"), "Unknown");
  assert.equal(viewingLabel("2025", "year", "?"), "2025");
  assert.equal(viewingLabel("2026-05-03T02:00:00+08:00", "timestamp", "?"), "2026.05.03");
});

test("only explicitly confirmed graph paths supply ID-only evidence", () => {
  const nodes = [{ id: "start", display_label: "Private" }, { id: "end" }];
  const route = tier => ({ nodes, steps: [{ edge: { tier, id: "edge" } }] });
  assert.equal(pathEvidence({ paths: [route("proposal")] }), undefined);
  assert.equal(pathEvidence({ paths: [] }), undefined);
  assert.deepEqual(pathEvidence({ paths: [route("proposal"), route("reviewed")] }),
    { nodes: ["start", "end"], edges: ["edge"] });
});
