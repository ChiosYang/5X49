import assert from "node:assert/strict";
import test from "node:test";
import { subscribeLibraryEvents } from "./library-events.ts";

test("the shell and page share a stream, reconcile late mounts and reconnects, and unsubscribe independently", t => {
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
