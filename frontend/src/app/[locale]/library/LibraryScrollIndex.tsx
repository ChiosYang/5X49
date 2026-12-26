import { useEffect, useRef, useState, type RefObject } from "react";
import { useTranslations } from "next-intl";
import type { LibraryFilmSummary } from "@/types/movie";
import type { LibrarySortKey } from "@/lib/library-care";
import { indexLabel } from "@/lib/library-window";
import styles from "./LibraryScrollIndex.module.css";

function bounds(grid: HTMLDivElement) {
  const rect = grid.getBoundingClientRect();
  const start = Math.max(0, window.scrollY + rect.top - 112);
  const end = window.scrollY + rect.bottom - window.innerHeight;
  return { start, distance: end - start };
}

export default function LibraryScrollIndex({ grid, total, sort, at }: {
  grid: RefObject<HTMLDivElement | null>;
  total: number;
  sort: LibrarySortKey;
  at: (index: number) => LibraryFilmSummary | undefined;
}) {
  const t = useTranslations("Library");
  const rail = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState(0);
  const index = Math.min(position, total - 1);
  const movie = at(index);
  const label = movie ? indexLabel(movie, sort) : `#${index + 1}`;

  useEffect(() => {
    const node = grid.current!;
    const scale = rail.current!;
    let frame = 0, timer = 0;
    function update() {
      const { start, distance } = bounds(node);
      if (scale.hidden !== (distance <= 0)) scale.hidden = distance <= 0;
      if (distance <= 0) return;
      const progress = Math.max(0, Math.min(1, (window.scrollY - start) / distance));
      setPosition(Math.round(progress * (total - 1)));
      scale.style.setProperty("--progress", String(progress));
      scale.style.setProperty("--phase", `${(window.scrollY / 18) % 7}px`);
    }
    function scroll() {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; update(); });
      if (!scale.hasAttribute("data-scrolling")) scale.dataset.scrolling = "true";
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { delete scale.dataset.scrolling; }, 900);
    }
    const observer = new ResizeObserver(update);
    observer.observe(node);
    window.addEventListener("scroll", scroll);
    window.addEventListener("resize", update);
    update();
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
      window.clearTimeout(timer);
      window.removeEventListener("scroll", scroll);
      window.removeEventListener("resize", update);
    };
  }, [grid, total]);

  return (
    <div ref={rail} className={styles.rail} hidden>
      <input type="range" min={0} max={total - 1} value={index}
        aria-label={t("scrollIndex")}
        aria-valuetext={t("scrollPosition", { label, position: index + 1, total })}
        onChange={event => {
          const next = event.currentTarget.valueAsNumber;
          const { start, distance } = bounds(grid.current!);
          setPosition(next);
          window.scrollTo({ top: start + distance * next / (total - 1), behavior: "instant" });
        }} />
      <div className={styles.cursor} aria-hidden="true">
        <span className={styles.scale} />
        <span className={styles.needle} />
        <div className={styles.readout}>
          <span key={label}>{label}</span>
          <small>{index + 1}/{total}</small>
        </div>
      </div>
    </div>
  );
}
