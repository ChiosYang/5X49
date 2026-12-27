"use client";

import { useState, useSyncExternalStore } from "react";

const subscribe = () => () => {};
const client = () => true;
const server = () => false;

// A client navigation can build hidden controls on demand. A server-rendered
// page must keep them through hydration, including when already hovered.
export function useClientMount() {
  const hydrated = useSyncExternalStore(subscribe, client, server);
  const [clientMount] = useState(hydrated);
  return clientMount;
}
