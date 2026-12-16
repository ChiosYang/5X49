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

test("personal badges, archive and era filters survive a direct link without accepting paths", () => {
  const id = "lib_" + "abc5".repeat(8);
  const q = { ...hallDefaults, shelf: "atlas", scope: "personal", badge: id, pick: id, category: "genres",
    status: "shelved", show: "earned", offset: 20 };
  assert.deepEqual(hallQuery(new URL(hallHref(q), "https://example.test").searchParams), q);
  for (const bad of [id + "a", id.slice(0, -1), id + "/films", "sug_" + "2".repeat(32)]) {
    assert.equal(hallQuery(new URLSearchParams({ badge: bad })).badge, "");
  }
  const paused = { id, group: "genres", unlocked: false, kind: "genre", shelved: true };
  const active = { ...paused, shelved: false };
  const classic = { id: "A01", group: "milestones", unlocked: true };
  const items = [paused, active, classic];
  assert.deepEqual(filterBadges(items, q), [paused]);
  assert.deepEqual(filterBadges(items, { ...q, status: "all" }), [active]);
  assert.deepEqual(filterBadges(items, hallDefaults), [classic]);
});

test("decade filters only survive on valid personal earned pages", () => {
  const badge = "lib_" + "4".repeat(32);
  const query = new URLSearchParams({ badge, show: "earned", decade: "2000" });
  assert.equal(hallQuery(query).decade, "2000");
  query.set("decade", "2004");
  assert.equal(hallQuery(query).decade, "");
  query.set("decade", "2000");
  query.set("show", "next");
  assert.equal(hallQuery(query).decade, "");
});
