// Keep a single streaming HTTP connection per tab, even when both the shell
// and the current page listen for invalidations. Created only in client effects.
let source: EventSource | undefined;
type Bindings = ReadonlyArray<readonly [string, EventListener]>;
const subscribers = new Set<Bindings>();

export function subscribeLibraryEvents(
  listeners: Bindings,
  onConnected?: () => void,
) {
  // A terminal HTTP error can permanently close the shell's stream. Retry
  // when a page mounts, keeping all listeners. CONNECTING retries natively.
  if (!source || source.readyState === EventSource.CLOSED) {
    source = new EventSource("/api/library/events");
    for (const bindings of subscribers) {
      for (const [name, handler] of bindings) source.addEventListener(name, handler);
    }
  }
  // Separate wrappers let two subscribers use the same callback independently.
  const events = onConnected ? [...listeners, ["connected", onConnected] as const] : listeners;
  const bindings = events.map(([name, listener]) => [name, (event: Event) => listener(event)] as const);
  subscribers.add(bindings);
  for (const [name, handler] of bindings) source.addEventListener(name, handler);
  // The shell may already be connected when the page mounts. Reconcile
  // server-rendered data in that case just as on a fresh connection.
  if (source.readyState === EventSource.OPEN) onConnected?.();
  return () => {
    if (!subscribers.delete(bindings) || !source) return;
    for (const [name, handler] of bindings) source.removeEventListener(name, handler);
    if (subscribers.size === 0) {
      source.close();
      source = undefined;
    }
  };
}
