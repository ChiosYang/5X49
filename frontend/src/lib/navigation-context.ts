export const RETURN_CONTEXT_KEY = "5x49:return-context:v1";
export interface ReturnContext { href: string; filmId: string; scrollY: number; savedAt: number; focusId?: string }
export function safeReturnHref(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 12_000 || /[\\\r\n]/.test(value)) return null;
  if (value.length > 2000 && !/^\/(?:en\/|zh\/)?explore\/search(?:\?|$)/.test(value)) return null;
  if (!value.startsWith("/") || value.startsWith("//")
    || [...value].some(char => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)) return null;
  // Restrict new return destinations to known list routes and canonical keys.
  if (/^\/(?:en\/|zh\/)?explore\/(?:filter|search|collections(?:\/(?:(?:director|person)\/person_[a-f0-9]{32}|country\/[A-Z]{2}|decade\/[0-9]{3}0))?)(?:\?|$)/.test(value)) return value;
  if (/^\/(?:en\/|zh\/)?settings\?/.test(value)) {
    return new URL(value, "https://5x49.local").searchParams.get("section") === "video-checks" ? value : null;
  }
  if (/^\/(?:(?:en|zh)\/?)?(?:\?|$)/.test(value)) return value;
  if (!/^\/(?:en\/|zh\/)?(?:library|search|explore|diary|ask)(?:\?|$)/.test(value)) return null;
  return value;
}
export function parseReturnContext(value: string | null, now = Date.now()): ReturnContext | null {
  try {
    const data = JSON.parse(value || "null");
    if (!data || !safeReturnHref(data.href) || !/^film_[a-f0-9]{32}$/.test(data.filmId)
      || !Number.isFinite(data.scrollY) || data.scrollY < 0 || !Number.isFinite(data.savedAt)
      || now - data.savedAt > 30 * 60_000 || data.savedAt > now) return null;
    return { href: data.href, filmId: data.filmId, scrollY: data.scrollY, savedAt: data.savedAt,
      ...(typeof data.focusId === "string" && /^viewing-link-view_[a-f0-9]{32}$/.test(data.focusId) ? { focusId: data.focusId } : {}) };
  } catch { return null; }
}
export function rememberFilmReturn(filmId: string, focusId?: string) {
  const href = `${window.location.pathname}${window.location.search}`;
  if (!safeReturnHref(href)) return;
  try { sessionStorage.setItem(RETURN_CONTEXT_KEY, JSON.stringify({ href, filmId, ...(focusId ? { focusId } : {}), scrollY: window.scrollY, savedAt: Date.now() })); } catch { /* Storage can be unavailable. */ }
}
const SCROLL_KEY = "5x49:library-scroll:v1";

export function saveLibraryScroll(href: string, unloading = false) {
  if (location.pathname + location.search !== href) return;
  const filmScroll = { href, y: window.scrollY, savedAt: Date.now() };
  try {
    // Next can replace the history entry during a hard reload.
    if (unloading) sessionStorage.setItem(SCROLL_KEY, JSON.stringify(filmScroll));
    else history.replaceState({ ...history.state, filmScroll }, "");
  } catch { /* Browsing still works without storage. */ }
}

export function readLibraryScroll() {
  try {
    const href = location.pathname + location.search;
    const entry = history.state?.filmScroll;
    const navigation = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    const reload = navigation?.type === "reload" && navigation.name === location.href
      ? JSON.parse(sessionStorage.getItem(SCROLL_KEY) || "null") : null;
    const saved = entry?.href === href && (!reload || entry.savedAt >= reload.savedAt) ? entry : reload;
    if (saved?.href === href && Number.isFinite(saved.y) && saved.y >= 0 && Number.isFinite(saved.savedAt)) {
      return { y: saved.y as number, savedAt: saved.savedAt as number };
    }
  } catch { /* No usable scroll position. */ }
  return null;
}

export function readFilmReturn() {
  try {
    const context = parseReturnContext(sessionStorage.getItem(RETURN_CONTEXT_KEY));
    // A later scroll in this library entry supersedes an earlier detail visit.
    const scroll = context?.href === location.pathname + location.search ? readLibraryScroll() : null;
    if (context && scroll && scroll.savedAt > context.savedAt
      && Math.abs(scroll.y - context.scrollY) > 1) return null;
    return context;
  } catch { return null; }
}
