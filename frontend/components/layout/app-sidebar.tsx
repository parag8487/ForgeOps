"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Compass,
  Home,
  FolderGit2,
  GaugeCircle,
  GraduationCap,
  ScrollText,
  ShieldCheck,
  Siren,
  KeyRound,
  GitPullRequestArrow,
  Radio,
  Rocket,
  Server,
  Cpu,
  FileSearch,
  Plug,
} from "lucide-react";
import { cn } from "@/lib/utils";

/** Every page of the app, in the order somebody new needs them. */
const NAV_ITEMS = [
  { href: "/", label: "Home", icon: Home },
  { href: "/onboarding", label: "Getting started", icon: Compass },
  { href: "/projects", label: "Projects", icon: FolderGit2 },
  { href: "/readiness", label: "Readiness", icon: GaugeCircle },
  { href: "/deploy", label: "Deploy", icon: Rocket },
  { href: "/deployments", label: "Deployments", icon: Server },
  { href: "/approvals", label: "Approvals", icon: GitPullRequestArrow },
  { href: "/policies", label: "Policies", icon: ShieldCheck },
  { href: "/lessons", label: "Lessons", icon: GraduationCap },
  { href: "/vault", label: "Vault", icon: KeyRound },
  { href: "/monitoring", label: "Monitoring", icon: Activity },
  { href: "/incidents", label: "Incidents", icon: Siren },
  { href: "/pairing", label: "Pairing", icon: Radio },
  { href: "/analysis", label: "Plan analysis", icon: FileSearch },
  { href: "/models", label: "AI models", icon: Cpu },
  { href: "/audit", label: "Audit", icon: ScrollText },
  // Settings, not a feature: a GitHub link belongs to the person and outlives every project made
  // with it, so it is inspected and revoked from here rather than from a project screen.
  { href: "/settings/integrations", label: "Integrations", icon: Plug },
] as const;

export function AppSidebar() {
  const pathname = usePathname();

  return (
    <aside className="hidden w-64 shrink-0 border-r bg-sidebar-background md:flex md:flex-col h-full">
      <div className="flex h-14 shrink-0 items-center border-b px-4">
        <span className="text-lg font-semibold text-sidebar-foreground">ForgeOps</span>
      </div>
      <nav aria-label="Primary" className="flex-1 overflow-y-auto overscroll-y-contain p-2">
        {NAV_ITEMS.map(({ href, label, icon: Icon }) => {
          // A page below one of these belongs to it, and a deployment belongs to Deploy wherever it was started.
          const deploying = /^\/projects\/[^/]+\/(deploy|autonomous-deploy)(\/|$)/.test(
            pathname ?? "",
          );
          const deployed = /^\/projects\/[^/]+\/deployments\//.test(pathname ?? "");
          const active =
            href === "/deploy"
              ? pathname === href || deploying
              : href === "/deployments"
                ? pathname === href || deployed
                : pathname === href ||
                  (href !== "/" &&
                    !deploying &&
                    !deployed &&
                    (pathname ?? "").startsWith(`${href}/`));
          return (
            <Link
              key={href}
              href={href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sidebar-ring",
                active
                  ? "bg-sidebar-accent text-sidebar-accent-foreground"
                  : "text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground",
              )}
            >
              <Icon className="h-4 w-4" />
              {label}
            </Link>
          );
        })}
      </nav>
    </aside>
  );
}
