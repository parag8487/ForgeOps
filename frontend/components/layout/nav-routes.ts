// SPDX-License-Identifier: Apache-2.0
import {
  FolderGit2,
  GitPullRequestArrow,
  LayoutDashboard,
  Rocket,
  Server,
  Settings2,
  type LucideIcon,
} from "lucide-react";

export interface NavRoute {
  href: string;
  label: string;
  /** What else somebody may call it when searching. */
  keywords: string;
  /** One sentence for the overview of an area. */
  about?: string;
}

export interface NavArea extends NavRoute {
  icon: LucideIcon;
  /** The pages of this area, itself first. An area without any is one page. */
  pages?: readonly NavRoute[];
}

const SETUP: readonly NavRoute[] = [
  {
    href: "/onboarding",
    label: "Getting started",
    keywords: "setup onboarding checklist first steps",
    about: "Seven steps from an empty installation to something that runs.",
  },
  {
    href: "/models",
    label: "AI models",
    keywords: "gemini api key limits providers",
    about: "What the engineer thinks with.",
  },
  {
    href: "/pairing",
    label: "Your computers",
    keywords: "agent device computer code connect",
    about: "The computers whose agent reads, writes and runs things for you.",
  },
  {
    href: "/settings/integrations",
    label: "Integrations",
    keywords: "github vercel cloudflare aws account token",
    about: "GitHub, Vercel, Cloudflare and your AWS account.",
  },
];

const RULES: readonly NavRoute[] = [
  {
    href: "/policies",
    label: "Policies",
    keywords: "rules opa rego governance allow forbid",
    about: "What may be changed, by whom and when.",
  },
  {
    href: "/lessons",
    label: "Lessons",
    keywords: "learned repairs memory",
    about: "What was learned from deployments that failed.",
  },
  {
    href: "/analysis",
    label: "Plan analysis",
    keywords: "opentofu terraform blast radius json",
    about: "How much an OpenTofu plan touches, and what is dangerous.",
  },
  {
    href: "/audit",
    label: "Audit",
    keywords: "log hash chain verify events who",
    about: "Who did what, and proof that nothing was changed afterwards.",
  },
];

export const SETTINGS_GROUPS: readonly { label: string; items: readonly NavRoute[] }[] = [
  { label: "Set up", items: SETUP },
  { label: "Rules and records", items: RULES },
];

/** The six areas of ForgeOps, in the order somebody works through them. */
export const NAV_AREAS: readonly NavArea[] = [
  { href: "/", label: "Dashboard", keywords: "home overview status", icon: LayoutDashboard },
  {
    href: "/deploy",
    label: "Deploy",
    keywords: "plan ship sentence automatic manual",
    icon: Rocket,
  },
  {
    href: "/deployments",
    label: "Deployments",
    keywords: "pipeline runs live history",
    icon: Server,
    pages: [
      { href: "/deployments", label: "Deployments", keywords: "" },
      { href: "/incidents", label: "Incidents", keywords: "failures outages healing cause" },
      { href: "/monitoring", label: "Monitoring", keywords: "metrics prometheus grafana" },
    ],
  },
  {
    href: "/projects",
    label: "Projects",
    keywords: "repositories folders apps",
    icon: FolderGit2,
    pages: [
      { href: "/projects", label: "Projects", keywords: "" },
      { href: "/readiness", label: "Readiness", keywords: "score checks scan breakdown" },
      { href: "/vault", label: "Vault", keywords: "secrets env passwords keys values" },
    ],
  },
  {
    href: "/approvals",
    label: "Approvals",
    keywords: "pending decisions change sets review",
    icon: GitPullRequestArrow,
  },
  {
    href: "/settings",
    label: "Settings",
    keywords: "configuration set up",
    icon: Settings2,
    pages: [{ href: "/settings", label: "Overview", keywords: "settings" }, ...SETUP, ...RULES],
  },
];

/** Every page once, for the finder and for whoever checks that all of them can be reached. */
export const ALL_NAV_ROUTES: readonly NavRoute[] = NAV_AREAS.flatMap((area) => [
  { href: area.href, label: area.label, keywords: area.keywords },
  ...(area.pages ?? []).filter((page) => page.href !== area.href),
]);

const DEPLOYING = /^\/projects\/[^/]+\/deploy(\/|$)/;
const DEPLOYED = /^\/projects\/[^/]+\/(deployments|autonomous-deploy)(\/|$)/;

/** Whether a page is the open one. What a project is deployed with or runs as belongs to those areas. */
export function isRouteActive(href: string, pathname: string | null | undefined): boolean {
  const path = pathname ?? "";
  if (href === "/") return path === "/";
  if (href === "/settings") return path === "/settings";
  if (href === "/deploy") return path === "/deploy" || DEPLOYING.test(path);
  if (href === "/deployments") return path === "/deployments" || DEPLOYED.test(path);
  if (href === "/projects") {
    return (
      path === "/projects" ||
      (path.startsWith("/projects/") && !DEPLOYING.test(path) && !DEPLOYED.test(path))
    );
  }
  return path === href || path.startsWith(`${href}/`);
}

/** The area a page belongs to. */
export function areaOf(pathname: string | null | undefined): NavArea | undefined {
  return NAV_AREAS.find((area) =>
    [area, ...(area.pages ?? [])].some((page) => isRouteActive(page.href, pathname)),
  );
}

/** Where a page lies when all of them are put side by side. What is further inside an area lies further on. */
export function positionOf(pathname: string): number {
  const at = NAV_AREAS.findIndex((area) => area === areaOf(pathname));
  if (at < 0) return NAV_AREAS.length * 100;
  const page = (NAV_AREAS[at].pages ?? []).findIndex((one) => one.href === pathname);
  const inside = page >= 0 ? page : pathname === NAV_AREAS[at].href ? 0 : 50;
  return at * 100 + inside;
}
