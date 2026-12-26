import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { useRouter } from "next/navigation";
import { API } from "@/lib/api";
import { filmWindow } from "@/lib/library-window";
import { readFilmReturn, readLibraryScroll, saveLibraryScroll } from "@/lib/navigation-context";
import type { LibraryFilmPage } from "@/types/movie";

type Batch = { source: LibraryFilmPage; page: LibraryFilmPage | null };

// A refreshed server page (including an SSE invalidation) also invalidates
// client batches. Keep the current cards mounted while their replacements load.
function useBatches(initial: LibraryFilmPage, params: string, start: number, end: number) {
  const router = useRouter();
  const [pages, setPages] = useState(() => new Map<number, Batch>());
  const cache = useRef(pages);
  const [attempt, setAttempt] = useState(0);
  const requests = useRef(new Map<number, AbortController>());
  const { limit, total } = initial;
  const first = Math.floor(start / limit) * limit;
  const received = useEffectEvent((offset: number, batch: Batch) => {
    if (batch.source !== initial || offset < first || offset >= end) return;
    if (batch.page && (batch.page.total !== total || batch.page.offset !== offset)) {
      // A concurrent filter mutation or scan may have moved the last page.
      router.refresh();
      return;
    }
    // A new scroll can arrive before React commits this batch. Base request
    // and eviction decisions on the latest received data, not the last paint.
    const next = new Map(cache.current);
    for (const key of next.keys()) {
      if (key < first - limit || key >= end + limit) next.delete(key);
    }
    cache.current = next.set(offset, batch);
    setPages(next);
  });

  useEffect(() => {
    const pending = requests.current;
    return () => {
      for (const controller of pending.values()) controller.abort();
      pending.clear();
    };
  }, [initial, params]);

  useEffect(() => {
    // A scroll often changes just one edge. Keep requests for overlapping
    // batches running, even when a slow server has not produced a result yet.
    const pending = requests.current;
    for (const [offset, controller] of pending) {
      if (offset < first || offset >= end) {
        controller.abort();
        pending.delete(offset);
      }
    }
    const load = async (offset: number) => {
      const controller = new AbortController();
      const { signal } = controller;
      pending.set(offset, controller);
      const query = new URLSearchParams(params);
      query.set("offset", String(offset));
      let page: LibraryFilmPage | null = null;
      try {
        const response = await fetch(API.libraryFilmPage(query), { signal, cache: "no-store", priority: "high" });
        if (!response.ok) throw new Error("Film batch unavailable");
        page = await response.json();
      } catch {
        // Publish a retryable failure only for a still-visible batch.
      }
      if (signal.aborted) return;
      pending.delete(offset);
      received(offset, { source: initial, page });
    };
    for (let offset = first; offset < end; offset += limit) {
      const batch = cache.current.get(offset);
      if (offset !== initial.offset && !pending.has(offset) && !(batch?.source === initial && batch.page)) void load(offset);
    }
  }, [initial, params, first, end, limit, attempt]);

  const at = (index: number) => {
    const offset = index - index % limit;
    const page = offset === initial.offset ? initial : pages.get(offset)?.page;
    return page?.items[index - offset];
  };
  const failed = Array.from(pages).some(([offset, batch]) =>
    offset >= first && offset < end && !batch.page && offset !== initial.offset);
  return { at, failed, retry: () => setAttempt(n => n + 1) };
}

function gridMetrics(node: HTMLDivElement, width: number) {
  const styles = getComputedStyle(node);
  const columns = styles.gridTemplateColumns.split(" ").length;
  const cell = (width - (columns - 1) * parseFloat(styles.columnGap)) / columns;
  // Unmounted rows reserve one landscape image, the title and the grid gap.
  // Mounted rows use natural heights for wrapping titles and touch inspectors.
  const gap = parseFloat(styles.rowGap);
  return { width, columns, pitch: cell * 9 / 16 + 46 + gap, gap };
}

export function useFilmWindow(grid: RefObject<HTMLDivElement | null>, initial: LibraryFilmPage, params: string) {
  const { total, limit, offset } = initial;
  const [range, setRange] = useState({ start: offset, end: offset + initial.items.length, before: 0, after: 0, minHeight: 0, ready: false });
  const entered = useRef(false);
  const restore = useRef<number | null>(null);

  useLayoutEffect(() => {
    const node = grid.current!;
    let frame = 0;
    let metrics: ReturnType<typeof gridMetrics> | undefined;
    const measure = () => {
      frame = 0;
      const rect = node.getBoundingClientRect();
      if (!rect.width) return;
      if (!metrics || metrics.width !== rect.width) metrics = gridMetrics(node, rect.width);
      const { columns, gap, pitch } = metrics;
      const top = window.scrollY + rect.top;
      if (!entered.current) {
        entered.current = true;
        const context = readFilmReturn();
        const href = location.pathname + location.search;
        const saved = readLibraryScroll();
        if (context?.href === href) restore.current = context.scrollY;
        else if (saved) restore.current = saved.y;
        else if (offset) restore.current = top + Math.floor(offset / columns) * pitch - 112;
      }
      const y = (restore.current ?? window.scrollY) - top;
      const next = filmWindow(total, limit, columns, pitch, y, window.innerHeight, gap);
      setRange(old => old.ready && old.start === next.start && old.end === next.end &&
        old.before === next.before && old.after === next.after && old.minHeight === next.minHeight
        ? old : { ...next, ready: true });
    };
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(measure);
    };
    const resize = () => {
      metrics = undefined;
      schedule();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(node);
    window.addEventListener("resize", resize);
    window.addEventListener("scroll", schedule);
    measure();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", resize);
      window.removeEventListener("scroll", schedule);
      cancelAnimationFrame(frame);
    };
  }, [grid, limit, total, offset]);

  useLayoutEffect(() => {
    if (range.ready && restore.current !== null) {
      window.scrollTo({ top: restore.current, behavior: "instant" });
      restore.current = null;
    }
  }, [range]);

  useEffect(() => {
    const href = location.pathname + location.search;
    let timer: number;
    const unload = () => saveLibraryScroll(href, true);
    const schedule = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => saveLibraryScroll(href), 180);
    };
    window.addEventListener("scroll", schedule);
    window.addEventListener("pagehide", unload);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("pagehide", unload);
    };
  }, []);

  return { ...range, ...useBatches(initial, params, range.start, range.end) };
}
