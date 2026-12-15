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
  const [pages, setPages] = useState<Map<number, Batch>>(new Map());
  const [attempt, setAttempt] = useState(0);
  const { limit, total } = initial;
  const first = Math.floor(start / limit) * limit;
  const cached = useEffectEvent((offset: number) => pages.get(offset));

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const load = async (offset: number) => {
      const query = new URLSearchParams(params);
      query.set("offset", String(offset));
      let page: LibraryFilmPage | null = null;
      try {
        const response = await fetch(API.libraryFilmPage(query), { signal, cache: "no-store" });
        if (!response.ok) throw new Error("Film batch unavailable");
        const data: LibraryFilmPage = await response.json();
        if (signal.aborted) return;
        if (data.total !== total || data.offset !== offset) {
          // A concurrent filter mutation or scan may have moved the last page.
          router.refresh();
          return;
        }
        page = data;
      } catch {
        if (signal.aborted) return;
      }
      const batch = { source: initial, page };
      setPages(previous => {
        const next = new Map(previous);
        for (const key of next.keys()) {
          if (key < first - limit || key >= end + limit) next.delete(key);
        }
        return next.set(offset, batch);
      });
    };
    for (let offset = first; offset < end; offset += limit) {
      const batch = cached(offset);
      if (offset !== initial.offset && !(batch?.source === initial && batch.page)) void load(offset);
    }
    return () => controller.abort();
  }, [initial, params, first, end, limit, total, attempt, router]);

  const at = (index: number) => {
    const offset = index - index % limit;
    const page = offset === initial.offset ? initial : pages.get(offset)?.page;
    return page?.items[index - offset];
  };
  const failed = Array.from(pages).some(([offset, batch]) =>
    offset >= first && offset < end && !batch.page && offset !== initial.offset);
  return { at, failed, retry: () => setAttempt(n => n + 1) };
}

export function useFilmWindow(grid: RefObject<HTMLDivElement | null>, initial: LibraryFilmPage, params: string) {
  const { total, limit, offset } = initial;
  const [range, setRange] = useState({ start: offset, end: offset + initial.items.length, before: 0, after: 0, minHeight: 0, ready: false });
  const entered = useRef(false);
  const restore = useRef<number | null>(null);

  useLayoutEffect(() => {
    const node = grid.current!;
    let frame = 0;
    const measure = () => {
      const rect = node.getBoundingClientRect();
      if (!rect.width) return;
      const styles = getComputedStyle(node);
      const columns = styles.gridTemplateColumns.split(" ").length;
      const width = (rect.width - (columns - 1) * parseFloat(styles.columnGap)) / columns;
      // Unmounted rows reserve one landscape image, the title and the grid gap.
      // Mounted rows use natural heights for wrapping titles and touch inspectors.
      const gap = parseFloat(styles.rowGap);
      const pitch = width * 9 / 16 + 46 + gap;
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
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    };
    const observer = new ResizeObserver(schedule);
    observer.observe(node);
    window.addEventListener("resize", schedule);
    window.addEventListener("scroll", schedule);
    measure();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", schedule);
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
