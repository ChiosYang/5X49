"use client";

import { useId, useState } from "react";
import { useTranslations } from "next-intl";
import { Menu, X } from "lucide-react";
import { Dialog } from "@/components/ui/Dialog";
import { Link, usePathname } from "@/i18n/routing";
import { Button } from "@/components/ui/Button";

const NAV_ITEMS = [
  { href: "/library", key: "library" },
  { href: "/explore", key: "explore" },
  { href: "/diary", key: "diary" },
  { href: "/library/activity", key: "activity" },
  { href: "/settings", key: "settings" },
] as const;

function isNavActive(pathname: string, href: string) {
  if (href === "/library") {
    return pathname === "/library" || (pathname.startsWith("/library/") && !pathname.startsWith("/library/activity"));
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}

export default function NavigationMenu() {
  const panelId = useId();
  const t = useTranslations("Navigation");
  const pathname = usePathname();
  const [isOpen, setIsOpen] = useState(false);

  const closeMenu = () => setIsOpen(false);
  const toggleMenu = () => setIsOpen((open) => !open);

  return (
    <>
      <Button
        variant="ghost"
        type="button" aria-expanded={isOpen} aria-controls={panelId} aria-haspopup="dialog"
        onClick={toggleMenu}
        className="px-0 text-ink hover:bg-transparent hover:text-ink-muted"
      >
        <Menu className="h-5 w-5" /> {isOpen ? t("close") : t("menu")}
      </Button>

      <Dialog
        id={panelId}
        open={isOpen}
        onClose={closeMenu}
        ariaLabel={t("menu")}
        closeLabel={t("close")}
        size="fullscreen"
        glass={false}
        scrim={false}
        overlayClassName="justify-start items-stretch bg-black/45 backdrop-blur-[4px]"
        panelClassName="liquid-glass-sidebar bg-transparent flex w-full flex-col justify-between overflow-y-auto overscroll-contain p-8 md:w-[min(36rem,48vw)] md:p-10 lg:w-[min(36rem,42vw)] lg:p-16"
      >
        <Button
          variant="ghost"
          data-dialog-initial-focus=""
          onClick={closeMenu}
          className="self-start px-0 text-ink hover:bg-transparent hover:text-ink-muted"
          icon={<X className="h-5 w-5" aria-hidden />}
        >
          {t("close")}
        </Button>

        <nav aria-label={t("menu")} className="my-auto w-full space-y-4 py-12 md:space-y-6">
          {NAV_ITEMS.map(({ href, key }) => {
            const active = isNavActive(pathname, href);
            return (
              <Link
                key={href}
                href={href}
                onClick={closeMenu}
                aria-current={active ? "page" : undefined}
                className={`focus-ring duration-standard flex items-center justify-between gap-4 text-4xl leading-[1.08] font-bold tracking-tighter transition-colors sm:text-5xl md:text-5xl lg:text-7xl ${
                  active ? "text-ink" : "text-ink/50 hover:text-ink"
                }`}
              >
                <span className="min-w-0 break-words">{t(key)}</span>
                {active ? <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-pill bg-ink" /> : null}
              </Link>
            );
          })}
        </nav>

        <div aria-hidden="true" className="h-5 shrink-0" />
      </Dialog>
    </>
  );
}
