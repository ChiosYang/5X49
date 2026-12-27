import assert from "node:assert/strict";
import test from "node:test";
import { isLibraryScanWorkflow, mergeWorkflow, retainRecentWorkflows } from "./workflow-status.ts";

test("late acceptance cannot undo a terminal event, while a new retry is accepted", () => {
  const run = { id: "one", created_at: "2026-01-01T00:00:00+00:00" };
  const queued = { ...run, status: "queued", updated_at: run.created_at };
  const failed = { ...run, status: "failed", updated_at: "2026-01-01T00:00:00.012345+00:00" };
  const retry = { ...queued, updated_at: "2026-01-01T00:00:01+00:00" };
  const done = mergeWorkflow([], failed);
  assert.equal(mergeWorkflow(done, queued), done);
  assert.deepEqual(mergeWorkflow(done, retry), [retry]);
  assert.deepEqual(mergeWorkflow([{...failed, updated_at: undefined}], retry), [retry]);
});

test("directory draft scan guards classify the actual scanning actors without blocking other library tasks", () => {
  for (const type of ["library.reconcile", "library.scan_folder", "library.refresh_item"]) assert.equal(isLibraryScanWorkflow(type), true, type);
  for (const type of ["library.mark_path_missing", "library.resolve_relink", "metadata.scrape_library", "organizer.organize_root", "external_scores.refresh_library"]) assert.equal(isLibraryScanWorkflow(type), false, type);
});

test("old active tasks survive an influx of recent completed tasks", () => {
  const tasks = Array.from({ length: 12 }, (_, index) => ({ id: `${index}`, status: index < 2 ? ["queued", "running"][index] : "succeeded", created_at: new Date(2026, 1, index + 1).toISOString() }));
  const visible = retainRecentWorkflows(tasks);
  assert.equal(visible.length, 10);
  assert.ok(visible.some((task) => task.id === "0"));
  assert.ok(visible.some((task) => task.id === "1"));
  assert.ok(!visible.some((task) => task.id === "2"));
  assert.equal(tasks[0].id, "0");
});
