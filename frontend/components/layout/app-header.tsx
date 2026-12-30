// SPDX-License-Identifier: Apache-2.0
"use client";

import { AppMark } from "./app-mark";
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { CircleUserRound, Menu, Search, X } from "lucide-react";
import { getSession, subscribe } from "@/lib/session";
import { useUiStore } from "@/stores/ui-store";
import { cn } from "@/lib/utils";
import { NAV_AREAS, areaOf, isRouteActive } from "./nav-routes";
import { ThemeToggle } from "./theme-toggle";
import { SignOutButton } from "./sign-out-button";

/** Whatever opens below a button of the bar: closed by Escape, by a click beside it and by going somewhere. */
function usePopover() {
  const pathname = usePathname() ?? "";
  const [openAt, setOpenAt] = useState<string | null>(null);
  const box = useRef<HTMLDivElement | null>(null);
  const button = useRef<HTMLButtonElement | null>(null);
  const open = openAt === pathname;
  useEffect(() => {
    if (!open) return;
    const down = (event: MouseEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpenAt(null);
    };
    const key = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpenAt(null);
      button.current?.focus();
    };
    document.addEventListener("mousedown", down);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", down);
      document.removeEventListener("keydown", key);
    };
  }, [open]);
  return { open, box, button, toggle: () => setOpenAt(open ? null : pathname) };
}

/**
 * The bar at the top: the six areas, the finder, what needs somebody, the engineer and the account. On a phone the
 * areas are at the bottom, where a thumb reaches them, and everything else is behind the menu.
 */
export function AppHeader({
  notificationsSlot,
  waiting = 0,
}: {
  notificationsSlot?: React.ReactNode;
  /** How many changes wait for a decision. */
  waiting?: number;
} = {}) {
  const pathname = usePathname();
  const area = areaOf(pathname);
  const find = useUiStore((state) => state.setCommandPaletteOpen);
  const { open: menuOpen, box: menuBox, button: menuButton, toggle: toggleMenu } = usePopover();

  return (
    <header className="fg-top">
      <div className="fg-top-in">
        <Link href="/" aria-label="ForgeOps, dashboard" className="fg-mark">
          <AppMark />
          <span className="lg:max-xl:hidden">ForgeOps</span>
        </Link>

        <nav aria-label="Primary" className="fg-nav max-lg:hidden">
          {NAV_AREAS.map(({ href, label }, index) => {
            const active = area?.href === href;
            return (
              <Link
                key={href}
                href={href}
                aria-current={
                  active ? (isRouteActive(href, pathname) ? "page" : "true") : undefined
                }
                className="fg-nav-item"
              >
                <span style={{ viewTransitionName: `tab-${index}` }}>{label}</span>
                {href === "/approvals" && waiting > 0 ? (
                  <span className="fg-count" aria-label={`${waiting} waiting`}>
                    {waiting}
                  </span>
                ) : null}
              </Link>
            );
          })}
        </nav>

        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={() => find(true)}
            aria-label="Find anything"
            className="fg-bar-button w-auto gap-2.5 px-2.5"
          >
            <Search className="size-[18px]" aria-hidden />
            <kbd className="max-xl:hidden">Ctrl K</kbd>
          </button>
          {notificationsSlot}
          <span className="max-lg:hidden">
            <ThemeToggle />
          </span>
          <Account />
          <span id="engineer-slot" className="ml-1.5 max-lg:hidden" />

          <div ref={menuBox} className="lg:hidden">
            <button
              ref={menuButton}
              type="button"
              aria-label={menuOpen ? "Close the menu" : "Open the menu"}
              aria-expanded={menuOpen}
              aria-controls="all-pages"
              onClick={toggleMenu}
              className="fg-bar-button relative"
            >
              {menuOpen ? <X className="size-5" /> : <Menu className="size-5" />}
              {waiting > 0 && !menuOpen ? <span aria-hidden className="fg-dot-alert" /> : null}
            </button>
            <div id="all-pages" hidden={!menuOpen} className="fg-sheet">
              <nav aria-label="All pages" className="grid gap-5 sm:grid-cols-2">
                {NAV_AREAS.map((one) => (
                  <div key={one.href}>
                    <Link
                      href={one.href}
                      aria-current={isRouteActive(one.href, pathname) ? "page" : undefined}
                      className="fg-sheet-area"
                    >
                      <one.icon className="size-[18px]" aria-hidden /> {one.label}
                      {one.href === "/approvals" && waiting > 0 ? (
                        <span className="fg-count">{waiting}</span>
                      ) : null}
                    </Link>
                    {(one.pages ?? [])
                      .filter((page) => page.href !== one.href)
                      .map((page) => (
                        <Link
                          key={page.href}
                          href={page.href}
                          aria-current={isRouteActive(page.href, pathname) ? "page" : undefined}
                          className="fg-sheet-page"
                        >
                          {page.label}
                        </Link>
                      ))}
                  </div>
                ))}
              </nav>
              <div className="mt-5 flex items-center justify-between border-t border-rule pt-4">
                <ThemeToggle />
                <SignOutButton />
              </div>
            </div>
          </div>
        </div>
      </div>
    </header>
  );
}

/** Who is signed in. The subject is shown because it is what the audit log records against every action. */
function Account() {
  const [subject, setSubject] = useState<string | null>(null);
  const { open, box, button, toggle } = usePopover();
  useEffect(() => {
    const read = () => setSubject(getSession().user?.subject ?? null);
    read();
    return subscribe(read);
  }, []);
  return (
    <div ref={box} className="relative max-lg:hidden">
      <button
        ref={button}
        type="button"
        aria-label="Your account"
        aria-expanded={open}
        onClick={toggle}
        className="fg-bar-button"
      >
        <CircleUserRound className="size-[19px]" aria-hidden />
      </button>
      <div hidden={!open} className="fg-pop w-72">
        {subject ? (
          <div className="border-b border-rule pb-3">
            <p className="text-sm text-ink-2">Signed in as</p>
            <p className="fg-mono mt-0.5 break-all text-ink">{subject}</p>
          </div>
        ) : null}
        <div className="flex items-center justify-between pt-3">
          <Link href="/settings" className="fg-link text-sm">
            Settings
          </Link>
          <SignOutButton />
        </div>
      </div>
    </div>
  );
}

/** The areas somebody needs on the way, at the bottom of a phone, with the engineer in the middle. */
export function BottomBar() {
  const area = areaOf(usePathname());
  const [home, deploy, deployments, projects] = NAV_AREAS;
  const item = ({ href, label, icon: Icon }: (typeof NAV_AREAS)[number]) => (
    <Link
      key={href}
      href={href}
      aria-current={area?.href === href ? "page" : undefined}
      className={cn("fg-bottom-item", area?.href === href && "is-active")}
    >
      <Icon className="size-5" aria-hidden />
      <span>{label}</span>
    </Link>
  );
  return (
    <nav aria-label="Areas" className="fg-bottom lg:hidden">
      {[home, deploy].map(item)}
      <span id="engineer-slot-bottom" className="grid place-items-center" />
      {[deployments, projects].map(item)}
    </nav>
  );
}
