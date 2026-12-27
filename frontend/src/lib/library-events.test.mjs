import assert from "node:assert/strict";
import test from "node:test";
import { affectsMediaStatus, subscribeLibraryEvents } from "./library-events.ts";

test("media status ignores edits to watch history while retaining unknown invalidations", () => {
  const change = reason => new MessageEvent("library_changed", { data: JSON.stringify({ reason }) });
  for (const reason of ["profile_state_updated", "viewing_created", "analysis_review_updated"]) {
    assert.equal(affectsMediaStatus(change(reason)), false);
  }
  for (const reason of ["path_missing", "media_roots_changed", "reconcile", "metadata_scraped", "future_change"]) {
    assert.equal(affectsMediaStatus(change(reason)), true);
  }
  assert.equal(affectsMediaStatus(new Event("library_changed")), true);
  assert.equal(affectsMediaStatus(new Event("video_health_changed")), true);
});

function installStreams(t) {
  const original = globalThis.EventSource;
  t.after(() => {
    if (original === undefined) delete globalThis.EventSource;
    else globalThis.EventSource = original;
  });
  const streams = [];
  globalThis.EventSource = class extends EventTarget {
    static OPEN = 1;
    static CLOSED = 2;
    readyState = 0;
    constructor(url) {
      super();
      assert.equal(url, "/api/library/events");
      streams.push(this);
    }
    close() { this.readyState = 2; }
  };
  return streams;
}

test("the shell and page share a stream, reconcile late mounts and reconnects, and unsubscribe independently", t => {
  const streams = installStreams(t);
  let changes = 0;
  let connected = 0;
  const listen = [["library_changed", () => changes++]];
  const shell = subscribeLibraryEvents(listen);
  const first = streams[0];
  first.readyState = EventSource.OPEN;
  const page = subscribeLibraryEvents(listen, () => connected++);
  assert.equal(connected, 1);
  assert.equal(streams.length, 1);
  first.dispatchEvent(new Event("library_changed"));
  assert.equal(changes, 2);
  first.dispatchEvent(new Event("connected"));
  assert.equal(connected, 2);
  page();
  page();
  assert.equal(first.readyState, 1);
  first.dispatchEvent(new Event("library_changed"));
  first.dispatchEvent(new Event("connected"));
  assert.equal(changes, 3);
  assert.equal(connected, 2);
  shell();
  assert.equal(first.readyState, 2);
  const remount = subscribeLibraryEvents([], () => connected++);
  assert.equal(streams.length, 2);
  assert.equal(connected, 2);
  streams[1].dispatchEvent(new Event("connected"));
  assert.equal(connected, 3);
  streams[1].readyState = 0;
  const pending = subscribeLibraryEvents(listen);
  assert.equal(streams.length, 2);
  streams[1].close();
  const retry = subscribeLibraryEvents(listen);
  assert.equal(streams.length, 3);
  streams[2].dispatchEvent(new Event("connected"));
  streams[2].dispatchEvent(new Event("library_changed"));
  assert.equal(connected, 4);
  assert.equal(changes, 5);
  pending();
  retry();
  remount();
  assert.equal(streams[2].readyState, 2);
});

test("late mounts use the last handshake only until a library change or a connection error", t => {
  const streams = installStreams(t);
  const handshakes = [];
  const shell = subscribeLibraryEvents([], handshake => handshakes.push(handshake));
  t.after(shell);
  const first = streams[0];
  first.readyState = EventSource.OPEN;
  const connect = data => first.dispatchEvent(new MessageEvent("connected", { data }));
  const lateMount = () => {
    let result;
    const stop = subscribeLibraryEvents([], handshake => { result = handshake; });
    stop();
    return result;
  };
  connect('{"library_revision":"server-1"}');
  assert.deepEqual(handshakes[0], { revision: "server-1", statusEvents: true });
  first.dispatchEvent(new Event("library_sync_changed"));
  assert.deepEqual(lateMount(), handshakes[0]);
  first.dispatchEvent(new MessageEvent("library_changed", { data: '{"library_revision":"after-edit"}' }));
  assert.deepEqual(lateMount(), { revision: "after-edit", statusEvents: true });
  first.dispatchEvent(new Event("library_changed"));
  assert.deepEqual(lateMount(), { statusEvents: true });
  first.dispatchEvent(new Event("error"));
  assert.deepEqual(lateMount(), { statusEvents: false });
  connect('{"library_revision":"server-2"}');
  assert.deepEqual(lateMount(), { revision: "server-2", statusEvents: true });
  for (const message of ["{}", "invalid", '{"library_revision":""}', '{"library_revision":123}']) {
    connect(message);
    assert.deepEqual(lateMount(), { statusEvents: false });
  }
  assert.equal(streams.length, 1);
});
