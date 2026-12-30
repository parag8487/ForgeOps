// SPDX-License-Identifier: Apache-2.0
"use client";

import { PageMotion, useDirection } from "./motion";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";
import { SETTINGS_GROUPS, areaOf, isRouteActive, type NavRoute } from "./nav-routes";

/** On a phone the row is longer than the screen. The open page is brought into it, without moving the page itself. */
function bringIntoRow(link: HTMLAnchorElement | null) {
  const row = link?.closest("nav");
  if (!link || !row || row.scrollWidth <= row.clientWidth) return;
  row.scrollLeft = link.offsetLeft - (row.clientWidth - link.offsetWidth) / 2;
}

/**
 * Puts a page into its area: the settings get a list at their side, the areas with a few pages a row of tabs.
 * A page further down, such as one project, has its own way back and gets neither.
 */
export function SectionFrame({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  useDirection();
  const here = pathname ?? "/";
  const area = areaOf(pathname);
  const pages = area?.pages ?? [];
  if (!area || !pages.some((page) => page.href === pathname))
    return <PageMotion id={here}>{children}</PageMotion>;

  if (area.href === "/settings") {
    return (
      <PageMotion id="/settings/*">
        <div className="grid gap-x-14 gap-y-6 lg:grid-cols-[11.5rem_minmax(0,1fr)]">
          <nav aria-label="Settings" className="fg-rail">
            <RailLink page={pages[0]} pathname={pathname} />
            {SETTINGS_GROUPS.map((group) => (
              <div key={group.label} className="fg-rail-group">
                <p className="fg-rail-title">{group.label}</p>
                {group.items.map((page) => (
                  <RailLink key={page.href} page={page} pathname={pathname} />
                ))}
              </div>
            ))}
          </nav>
          <div className="min-w-0">
            <PageMotion id={here}>{children}</PageMotion>
          </div>
        </div>
      </PageMotion>
    );
  }

  // Leaving an area takes its tabs along. Inside of it they stay, and only the page changes.
  return (
    <PageMotion id={`${area.href}/*`}>
      <nav aria-label={area.label} className="fg-tabs" data-area="">
        {pages.map((page) => (
          <Link
            key={page.href}
            href={page.href}
            ref={isRouteActive(page.href, pathname) ? bringIntoRow : undefined}
            aria-current={isRouteActive(page.href, pathname) ? "page" : undefined}
            className="fg-tab"
          >
            {page.label}
          </Link>
        ))}
      </nav>
      <PageMotion id={here}>{children}</PageMotion>
    </PageMotion>
  );
}

function RailLink({ page, pathname }: { page: NavRoute; pathname: string | null }) {
  const active = isRouteActive(page.href, pathname);
  return (
    <Link
      ref={active ? bringIntoRow : undefined}
      href={page.href}
      aria-current={active ? "page" : undefined}
      className={cn("fg-rail-link", active && "is-active")}
    >
      {page.label}
    </Link>
  );
}
