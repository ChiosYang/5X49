"use client";

import { useEffect, useId, useRef, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { ArrowUpRight, Check, Search, X } from "lucide-react";
import { Link, usePathname, useRouter } from "@/i18n/routing";
import { API } from "@/lib/api";
import { librarySearchHref, normalizeLibrarySearch } from "@/lib/library-search";
import type { LibraryCard, LibraryCardPage } from "@/types/movie";
import NavigationMenu from "./NavigationMenu";

const subscribe = () => () => {};

function isEditableTarget(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export default function NavigationSearch({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const params = useSearchParams();
  // Remount drafts when navigation commits, including browser Back/Forward.
  return <NavigationBar key={`${pathname}?${params}`} query={pathname === "/library" ? normalizeLibrarySearch(params.get("q") ?? "") : ""}>{children}</NavigationBar>;
}

function NavigationBar({ query, children }: { query: string; children: ReactNode }) {
  const t = useTranslations("Navigation");
  const searchT = useTranslations("LibrarySearch");
  const router = useRouter();
  const id = useId();
  const listboxId = `${id}-quick-jump`;
  const [open, setOpen] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const [draft, setDraft] = useState(query);
  const [quickJump, setQuickJump] = useState<{
    query: string;
    items: LibraryCard[];
    total: number;
  } | null>(null);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [isComposing, setIsComposing] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const container = useRef<HTMLDivElement>(null);
  const composing = useRef(false);
  const hydrated = useSyncExternalStore(subscribe, () => true, () => false);

  const trimmedDraft = draft.trim();
  const visibleItems = open && quickJump && quickJump.query === trimmedDraft ? quickJump.items : [];
  const visibleTotal = open && quickJump && quickJump.query === trimmedDraft ? quickJump.total : 0;
  const activeItem = activeIndex >= 0 && activeIndex < visibleItems.length ? visibleItems[activeIndex] : null;

  useEffect(() => {
    const updateScroll = () => setScrolled(window.scrollY > 24);
    updateScroll();
    window.addEventListener("scroll", updateScroll, { passive: true });
    return () => window.removeEventListener("scroll", updateScroll);
  }, []);

  useEffect(() => {
    if (!hydrated) return;
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || open || event.isComposing || event.keyCode === 229) return;
      if (document.querySelector('[role="dialog"], dialog[open]')) return;
      const slash = event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey;
      const palette = (event.key === "k" || event.key === "K")
        && (event.ctrlKey || event.metaKey)
        && !event.altKey
        && !event.shiftKey;
      if (!slash && !palette) return;
      if (isEditableTarget(event.target)) return;
      event.preventDefault();
      setOpen(true);
    };
    window.addEventListener("keydown", onGlobalKeyDown);
    return () => window.removeEventListener("keydown", onGlobalKeyDown);
  }, [hydrated, open]);

  useEffect(() => {
    if (!open) return;
    // Run after the menu dialog restores its own focus and background.
    const frame = requestAnimationFrame(() => input.current?.focus({ preventScroll: true }));
    return () => cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open || !trimmedDraft || isComposing) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams({
          q: trimmedDraft,
          limit: "6",
          card_only: "true",
          rank_exact: "true",
        });
        const response = await fetch(API.libraryFilmPage(params), { signal: controller.signal });
        if (!response.ok) return;
        const page = await response.json() as LibraryCardPage;
        if (!controller.signal.aborted) {
          setQuickJump({ query: trimmedDraft, items: page.items || [], total: page.total || 0 });
          setActiveIndex(-1);
        }
      } catch {
        /* Ignore aborted or transient suggestion failures; Enter still submits full search. */
      }
    }, 180);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [open, trimmedDraft, isComposing]);

  useEffect(() => {
    if (!activeItem) return;
    document.getElementById(`${listboxId}-${activeItem.id}`)?.scrollIntoView({ block: "nearest" });
  }, [activeItem, listboxId]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (container.current && !container.current.contains(event.target as Node)) {
        setQuickJump(null);
        setActiveIndex(-1);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [open]);

  function close() {
    setOpen(false);
    setDraft(query);
    setQuickJump(null);
    setActiveIndex(-1);
    setIsComposing(false);
    composing.current = false;
    requestAnimationFrame(() => trigger.current?.focus({ preventScroll: true }));
  }

  function jumpToFilm(filmId: string) {
    setOpen(false);
    setQuickJump(null);
    setActiveIndex(-1);
    setIsComposing(false);
    composing.current = false;
    router.push(`/library/${filmId}`);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (composing.current) return;
    if (activeItem) {
      jumpToFilm(activeItem.id);
      return;
    }
    const href = librarySearchHref(draft);
    close();
    router.push(href);
  }

  return (
    <nav data-search-open={open} data-scrolled={scrolled} className="navigation-bar z-navigation fixed top-0 right-0 left-0 flex items-center justify-between p-8 pr-0 text-ink sm:pr-8">
      <div className="navigation-menu"><NavigationMenu /></div>
      <Link href="/" className="navigation-logo focus-ring z-navigation absolute left-1/2 -translate-x-1/2 font-serif text-2xl font-bold tracking-tighter drop-shadow-lg">5X49</Link>
      <div className="navigation-tools flex min-w-0 items-center gap-0 sm:gap-4">
        <div ref={container} className="navigation-search" data-open={open}>
          <form id={id} role="search" aria-label={searchT("title")} onSubmit={submit}
            className="navigation-search-form flex h-11 min-w-0 items-center rounded-control border border-line-strong bg-canvas/90"
            inert={!open} aria-hidden={!open}
            onKeyDown={event => {
              const ime = composing.current || event.nativeEvent.isComposing || event.keyCode === 229;
              // Also suppress the search input's native Escape-to-clear while
              // the IME is handling a candidate, so its draft stays intact.
              if ((event.key === "Enter" || event.key === "Escape") && ime) event.preventDefault();
              if (event.key === "Escape" && !ime) { event.preventDefault(); close(); return; }
              if (!ime && visibleItems.length > 0) {
                if (event.key === "ArrowDown") {
                  event.preventDefault();
                  setActiveIndex((current) => (current + 1) % visibleItems.length);
                } else if (event.key === "ArrowUp") {
                  event.preventDefault();
                  setActiveIndex((current) => (current <= 0 ? visibleItems.length - 1 : current - 1));
                }
              }
            }}>
            <button type="submit" aria-label={searchT("submit")} className="focus-ring inline-flex h-11 w-11 shrink-0 items-center justify-center"><Search className="h-5 w-5" aria-hidden="true" /></button>
            <label htmlFor={`${id}-query`} className="sr-only">{searchT("query")}</label>
            <input ref={input} id={`${id}-query`} name="q" type="search" maxLength={200} value={draft}
              onChange={event => {
                setDraft(event.target.value);
                setActiveIndex(-1);
                if (!event.target.value.trim()) setQuickJump(null);
              }}
              onCompositionStart={() => { composing.current = true; setIsComposing(true); }}
              onCompositionEnd={() => { composing.current = false; setIsComposing(false); }}
              placeholder={searchT("placeholder")} autoComplete="off" enterKeyHint="search"
              aria-autocomplete="list"
              aria-controls={visibleItems.length > 0 ? listboxId : undefined}
              aria-activedescendant={activeItem ? `${listboxId}-${activeItem.id}` : undefined}
              className="focus-ring h-full min-w-0 flex-1 bg-transparent text-sm text-ink outline-none" />
            <button type="button" onClick={close} aria-label={searchT("close")} className="focus-ring inline-flex h-11 w-11 shrink-0 items-center justify-center"><X className="h-4 w-4" aria-hidden="true" /></button>
          </form>
          {open && visibleItems.length > 0 ? (
            <div className="absolute top-[calc(100%+0.5rem)] right-0 left-0 z-50 max-w-full overflow-hidden rounded-control border border-line-strong bg-canvas/95 shadow-2xl backdrop-blur-md">
              <ul id={listboxId} role="listbox" aria-label={searchT("quickJumpLabel")} className="max-h-72 divide-y divide-line overflow-y-auto">
                {visibleItems.map((film, index) => {
                  const active = index === activeIndex;
                  return (
                    <li
                      key={film.id}
                      id={`${listboxId}-${film.id}`}
                      role="option"
                      aria-selected={active}
                    >
                      <button
                        type="button"
                        onMouseEnter={() => setActiveIndex(index)}
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => jumpToFilm(film.id)}
                        className={`flex min-h-11 w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm transition-colors ${
                          active ? "bg-inverse text-inverse-ink" : "text-ink hover:bg-surface-raised"
                        }`}
                      >
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-medium">{film.title}</span>
                          <span className={`block truncate text-xs ${active ? "text-inverse-ink/75" : "text-ink-subtle"}`}>
                            {film.year ?? "—"}
                            {film.directors?.length ? ` · ${film.directors.slice(0, 2).join(", ")}` : ""}
                          </span>
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          {film.profile_state.watched ? (
                            <span className={`inline-flex items-center gap-0.5 text-[11px] ${active ? "text-inverse-ink/85" : "text-ink-subtle"}`}>
                              <Check className="h-3 w-3" aria-hidden="true" />
                              {searchT("quickJumpWatched")}
                            </span>
                          ) : null}
                          <ArrowUpRight className="h-3.5 w-3.5 opacity-60" aria-hidden="true" />
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
              {visibleTotal > visibleItems.length ? (
                <button
                  type="button"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    const href = librarySearchHref(draft);
                    close();
                    router.push(href);
                  }}
                  className="block w-full border-t border-line bg-surface/60 px-3 py-2.5 text-left text-xs font-medium tracking-wide text-ink-muted transition-colors hover:bg-surface-raised hover:text-ink"
                >
                  {searchT("quickJumpAll", { count: visibleTotal })}
                </button>
              ) : null}
            </div>
          ) : null}
          <button ref={trigger} type="button" disabled={!hydrated} aria-label={t("search")} title={searchT("shortcutHint")}
            aria-keyshortcuts="/ Control+K Meta+K" aria-expanded={open} aria-controls={id}
            onClick={() => setOpen(true)} inert={open} aria-hidden={open}
            className="navigation-search-trigger focus-ring absolute top-0 right-0 inline-flex h-11 w-11 items-center justify-center">
            <Search className="h-5 w-5 drop-shadow-lg" aria-hidden="true" />
          </button>
        </div>
        <div className="navigation-status flex items-center gap-0 sm:gap-4">{children}</div>
      </div>
    </nav>
  );
}
