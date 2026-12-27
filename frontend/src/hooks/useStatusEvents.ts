import { useEffect, useState } from "react";
import { useSWRConfig } from "swr";
import { affectsMediaStatus, subscribeLibraryEvents } from "@/lib/library-events";

// These two badges need only invalidations. Full settings and maintenance
// screens still poll progress independently at their original cadence.
export function useStatusEvents(key: string, events: readonly string[], interval: number) {
  const { mutate } = useSWRConfig();
  const [live, setLive] = useState(false);
  useEffect(() => {
    let first = true;
    let check: number | undefined;
    let pending: number | undefined;
    let trailing: number | undefined;
    let nextMediaRead = 0;
    const refresh = () => {
      if (pending !== undefined || document.hidden) return;
      window.clearTimeout(trailing);
      trailing = undefined;
      pending = window.setTimeout(() => {
        pending = undefined;
        nextMediaRead = performance.now() + interval;
        void mutate(key).catch(() => undefined);
      }, 100);
    };
    const onEvent = (event: Event) => {
      if (!affectsMediaStatus(event) || document.hidden || pending !== undefined) return;
      // A watcher can publish hundreds of folder scans. Bound their status
      // reads to the old polling cadence, with a final read after the burst.
      // Explicit health alerts, control actions and reconnects stay immediate.
      const delay = nextMediaRead - performance.now();
      if (event.type === "library_changed" && delay > 0) {
        trailing ??= window.setTimeout(refresh, delay);
      } else refresh();
    };
    const unsubscribe = subscribeLibraryEvents([
      ["error", () => {
        window.clearTimeout(check);
        setLive(false);
      }],
      ...events.map(name => [name, onEvent] as const),
    ], ({ statusEvents }) => {
      setLive(statusEvents);
      window.clearTimeout(check);
      if (first && statusEvents) {
        // Cover any change between the first SWR read and the handshake.
        // Retain the first regular check, then use idle polling as a backstop.
        check = window.setTimeout(refresh, interval);
      } else if (!first) refresh();
      first = false;
    });
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearTimeout(check);
      window.clearTimeout(pending);
      window.clearTimeout(trailing);
      document.removeEventListener("visibilitychange", refresh);
      unsubscribe();
    };
  }, [events, interval, key, mutate]);
  return live;
}
