"use client";

import { createContext, useContext, type ReactNode } from "react";

const LibraryDetailOverlayContext = createContext(false);

export function LibraryDetailOverlayProvider({ children }: { children: ReactNode }) {
  return (
    <LibraryDetailOverlayContext.Provider value={true}>
      {children}
    </LibraryDetailOverlayContext.Provider>
  );
}

export function useHasLibraryDetailOverlay() {
  return useContext(LibraryDetailOverlayContext);
}
