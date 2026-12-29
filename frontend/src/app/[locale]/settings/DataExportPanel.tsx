"use client";

import { Download, FileSpreadsheet, Package } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/Button";
import { API } from "@/lib/api";

type ExportKind = "portable" | "csv";

function filenameFromHeader(header: string | null, fallback: string) {
  if (!header) return fallback;
  const starMatch = header.match(/filename\*\s*=\s*(?:[A-Za-z0-9!#$&+\-^_`{}~]+'[A-Za-z0-9-]*')?([^;\r\n]+)/i);
  if (starMatch?.[1]) {
    try {
      const decoded = decodeURIComponent(starMatch[1].trim().replace(/^"|"$/g, "")).replace(/[/\\]/g, "_");
      if (decoded) return decoded;
    } catch {
      /* fall through to plain filename */
    }
  }
  const plainMatch = header.match(/filename\s*=\s*(?:"([^"]+)"|([^;\r\n]+))/i);
  const raw = (plainMatch?.[1] || plainMatch?.[2] || "").trim().replace(/[/\\]/g, "_");
  return raw || fallback;
}

export default function DataExportPanel() {
  const t = useTranslations("DataExport");
  const [busy, setBusy] = useState<ExportKind | null>(null);
  const [notice, setNotice] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => () => controller.current?.abort(), []);

  async function triggerExport(kind: ExportKind) {
    if (busy) return;
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setBusy(kind);
    setNotice(null);
    const url = kind === "portable" ? API.portableExport() : API.diaryCsvExport();
    const fallbackName = kind === "portable" ? "5x49-portable-export.zip" : "5x49-viewing-diary.csv";
    try {
      const response = await fetch(url, { cache: "no-store", signal: abort.signal });
      if (!response.ok) throw new Error("export_failed");
      const blob = await response.blob();
      if (abort.signal.aborted) return;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = filenameFromHeader(response.headers.get("Content-Disposition"), fallbackName);
      document.body.appendChild(anchor);
      try {
        anchor.click();
      } finally {
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
      }
      setNotice({ tone: "info", text: t(kind === "portable" ? "portableDone" : "csvDone") });
    } catch {
      if (!abort.signal.aborted) setNotice({ tone: "error", text: t("failed") });
    } finally {
      if (!abort.signal.aborted) setBusy(null);
    }
  }

  return (
    <section id="data-export" aria-labelledby="export-heading" className="min-w-0 scroll-mt-28">
      <div className="border border-white/10 px-5 py-5 sm:px-6">
        <h3 id="export-heading" className="type-label text-ink-muted">{t("title")}</h3>
        <p className="mt-2 max-w-3xl text-sm leading-6 text-neutral-400">{t("description")}</p>

        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <div className="flex flex-col justify-between gap-4 border border-line bg-surface/40 p-4">
            <div className="space-y-1.5">
              <p className="flex items-center gap-2 text-sm font-medium text-ink">
                <Package className="h-4 w-4 text-ink-muted" aria-hidden="true" />
                {t("portableButton")}
              </p>
              <p className="text-xs leading-5 text-ink-subtle">{t("portableHelp")}</p>
            </div>
            <div>
              <Button
                size="sm"
                variant="secondary"
                busy={busy === "portable"}
                disabled={busy !== null}
                icon={<Download className="h-4 w-4" />}
                onClick={() => void triggerExport("portable")}
              >
                {busy === "portable" ? t("downloading") : t("portableButton")}
              </Button>
            </div>
          </div>

          <div className="flex flex-col justify-between gap-4 border border-line bg-surface/40 p-4">
            <div className="space-y-1.5">
              <p className="flex items-center gap-2 text-sm font-medium text-ink">
                <FileSpreadsheet className="h-4 w-4 text-ink-muted" aria-hidden="true" />
                {t("csvButton")}
              </p>
              <p className="text-xs leading-5 text-ink-subtle">{t("csvHelp")}</p>
            </div>
            <div>
              <Button
                size="sm"
                variant="secondary"
                busy={busy === "csv"}
                disabled={busy !== null}
                icon={<Download className="h-4 w-4" />}
                onClick={() => void triggerExport("csv")}
              >
                {busy === "csv" ? t("downloading") : t("csvButton")}
              </Button>
            </div>
          </div>
        </div>

        <div aria-live="polite" className="mt-4 min-h-5 text-xs">
          {notice ? (
            <p role="status" className={notice.tone === "error" ? "text-danger" : "text-amber-200"}>
              {notice.text}
            </p>
          ) : null}
        </div>
      </div>
    </section>
  );
}
