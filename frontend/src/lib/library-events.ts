// Keep a single streaming HTTP connection per tab, even when both the shell
// and the current page listen for invalidations. Created only in client effects.
let source: EventSource | undefined;
type Bindings = ReadonlyArray<readonly [string, EventListener]>;
const subscribers = new Set<Bindings>();
type Handshake = { revision?: string; statusEvents: boolean };
const unknownConnection: Handshake = { statusEvents: false };
let connection = unknownConnection;

// Profile and metadata edits leave the underlying media files untouched.
const nonMediaReasons = new Set([
  "profile_state_updated", "viewing_created", "viewing_updated", "viewing_deleted",
  "analysis_review_updated", "external_scores_updated", "external_scores_batch_updated",
  "film_metadata_updated",
]);

export function affectsMediaStatus(event: Event) {
  if (event.type !== "library_changed") return true;
  try {
    return !nonMediaReasons.has(JSON.parse((event as MessageEvent<string>).data).reason);
  } catch { return true; }
}

function readRevision(event: Event): string | undefined {
  try {
    const revision = JSON.parse((event as MessageEvent<string>).data)?.library_revision;
    if (typeof revision === "string" && revision) return revision;
  } catch { /* Old or malformed handshakes keep the original polling and reconciliation. */ }
}

function connected(event: Event) {
  const revision = readRevision(event);
  connection = revision ? { revision, statusEvents: true } : unknownConnection;
}

export function subscribeLibraryEvents(
  listeners: Bindings,
  onConnected?: (handshake: Handshake) => void,
) {
  // A terminal HTTP error can permanently close the shell's stream. Retry
  // when a page mounts, keeping all listeners. CONNECTING retries natively.
  if (!source || source.readyState === EventSource.CLOSED) {
    source = new EventSource("/api/library/events");
    connection = unknownConnection;
    source.addEventListener("connected", connected);
    source.addEventListener("error", () => { connection = unknownConnection; });
    // A page can mount on a stream already used by the shell. A change since
    // its handshake makes the old token unsafe even if the HTML matches it.
    source.addEventListener("library_changed", event => {
      const revision = readRevision(event);
      connection = revision && connection.statusEvents
        ? { revision, statusEvents: true }
        : { statusEvents: connection.statusEvents };
    });
    for (const bindings of subscribers) {
      for (const [name, handler] of bindings) source.addEventListener(name, handler);
    }
  }
  // Separate wrappers let two subscribers use the same callback independently.
  const events = onConnected ? [...listeners, ["connected", () => onConnected(connection)] as const] : listeners;
  const bindings = events.map(([name, listener]) => [name, (event: Event) => listener(event)] as const);
  subscribers.add(bindings);
  for (const [name, handler] of bindings) source.addEventListener(name, handler);
  // The shell may already be connected when the page mounts. Reconcile
  // server-rendered data in that case just as on a fresh connection.
  if (source.readyState === EventSource.OPEN) onConnected?.(connection);
  return () => {
    if (!subscribers.delete(bindings) || !source) return;
    for (const [name, handler] of bindings) source.removeEventListener(name, handler);
    if (subscribers.size === 0) {
      source.close();
      source = undefined;
      connection = unknownConnection;
    }
  };
}
