"use client";

import dynamic from "next/dynamic";

// Only the selected view renders. Keep SSR enabled and split the client
// bundles here so the normal grid doesn't download four maintenance views.
export const LibraryInboxCare = dynamic(() => import("./LibraryInboxCare"));
export const LibraryMetadataCare = dynamic(() => import("./LibraryMetadataCare"));
export const LibraryOfflineCare = dynamic(() => import("./LibraryOfflineCare"));
export const LibraryOnboarding = dynamic(() => import("./LibraryOnboarding"));
