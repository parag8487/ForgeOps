import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AppHeader, BottomBar } from "@/components/layout/app-header";
import { SectionFrame } from "@/components/layout/section-nav";
import { ThemeToggle } from "@/components/layout/theme-toggle";
import { ThemeProvider } from "@/components/providers/theme-provider";

// Mock next/navigation
let mockPathname = "/";
vi.mock("next/navigation", () => ({
  usePathname: () => mockPathname,
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));

// Mock next-themes
const mockSetTheme = vi.fn();
let mockTheme = "light";
vi.mock("next-themes", () => ({
  useTheme: () => ({ theme: mockTheme, setTheme: mockSetTheme }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Mock next/link to render a plain anchor
vi.mock("next/link", () => ({
  default: ({
    children,
    href,
    ...props
  }: {
    children: React.ReactNode;
    href: string;
  } & React.AnchorHTMLAttributes<HTMLAnchorElement>) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

// The areas in the order somebody works through them, and every page of each. The lists stay exact, so that an entry
// without a page behind it, or a page that nobody can get to, fails here. Eight feature modules once existed that no link
// led to.
const AREAS = [
  ["/", "Dashboard"],
  ["/deploy", "Deploy"],
  ["/deployments", "Deployments"],
  ["/projects", "Projects"],
  ["/approvals", "Approvals"],
  ["/settings", "Settings"],
] as const;
const PAGES: Record<string, readonly (readonly [string, string])[]> = {
  "/deployments": [
    ["/deployments", "Deployments"],
    ["/incidents", "Incidents"],
    ["/monitoring", "Monitoring"],
  ],
  "/projects": [
    ["/projects", "Projects"],
    ["/readiness", "Readiness"],
    ["/vault", "Vault"],
  ],
  "/settings": [
    ["/settings", "Overview"],
    ["/onboarding", "Getting started"],
    ["/models", "AI models"],
    ["/pairing", "Your computers"],
    ["/settings/integrations", "Integrations"],
    ["/policies", "Policies"],
    ["/lessons", "Lessons"],
    ["/analysis", "Plan analysis"],
    ["/audit", "Audit"],
  ],
};
const linksOf = (nav: HTMLElement) =>
  [...nav.querySelectorAll("a")].map((a) => [a.getAttribute("href"), a.textContent?.trim()]);

describe("the navigation", () => {
  it("has the six areas in the bar, in order", () => {
    mockPathname = "/";
    render(<AppHeader />);
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(linksOf(nav)).toEqual(AREAS.map((one) => [...one]));
  });

  it.each([
    ["/deployments", "Deployments"],
    ["/projects", "Projects"],
    ["/settings", "Settings"],
  ])("shows every page of %s beside the page", (area, name) => {
    for (const [pathname] of PAGES[area]) {
      mockPathname = pathname;
      const { unmount } = render(<SectionFrame>the page</SectionFrame>);
      const nav = screen.getByRole("navigation", { name });
      expect(linksOf(nav)).toEqual(PAGES[area].map((one) => [...one]));
      const current = [...nav.querySelectorAll('[aria-current="page"]')];
      expect(current.map((a) => a.getAttribute("href"))).toEqual([pathname]);
      expect(screen.getByText("the page")).toBeInTheDocument();
      unmount();
    }
  });

  it("has every page once in the menu of a phone", async () => {
    mockPathname = "/audit";
    render(<AppHeader />);
    const button = screen.getByRole("button", { name: "Open the menu" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("navigation", { name: "All pages" })).toBeNull();

    const user = userEvent.setup();
    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    const nav = screen.getByRole("navigation", { name: "All pages" });
    const hrefs = [...nav.querySelectorAll("a")].map((a) => a.getAttribute("href"));
    const all = new Set([...AREAS, ...Object.values(PAGES).flat()].map(([href]) => href));
    expect(all.size).toBe(18);
    expect(hrefs).toHaveLength(all.size);
    expect(new Set(hrefs)).toEqual(all);
    expect(nav.querySelector('[aria-current="page"]')).toHaveAttribute("href", "/audit");

    await user.keyboard("{Escape}");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveFocus();
  });

  it("has no disabled or placeholder links", () => {
    mockPathname = "/settings";
    const { container } = render(
      <>
        <AppHeader />
        <SectionFrame>the page</SectionFrame>
        <BottomBar />
      </>,
    );
    expect(container.querySelectorAll('a[aria-disabled="true"], a[disabled]')).toHaveLength(0);
    for (const a of container.querySelectorAll("a")) {
      expect(a.getAttribute("href")).toBeTruthy();
      expect(a.getAttribute("href")).not.toBe("#");
    }
  });

  it("marks the open page, and the area of a page further down as such", () => {
    mockPathname = "/";
    const { unmount } = render(<AppHeader />);
    const dashboard = () => screen.getByRole("link", { name: "Dashboard" });
    expect(dashboard()).toHaveAttribute("aria-current", "page");
    unmount();
    mockPathname = "/audit";
    render(<AppHeader />);
    expect(dashboard()).not.toHaveAttribute("aria-current");
    // Not "page": the page is Audit, and the list beside it says so.
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "true");
  });

  it("marks nothing at an address that is nowhere", () => {
    mockPathname = "/other";
    const { container } = render(<AppHeader />);
    expect(container.querySelectorAll("[aria-current]")).toHaveLength(0);
  });

  it("is reached with the keyboard, area after area", async () => {
    mockPathname = "/";
    render(<AppHeader />);
    const user = userEvent.setup();
    await user.tab(); // the mark
    for (const [, label] of AREAS) {
      await user.tab();
      expect(screen.getByRole("link", { name: label })).toHaveFocus();
    }
  });

  it("says how many changes wait for a decision", () => {
    mockPathname = "/";
    render(<AppHeader waiting={3} />);
    expect(screen.getByLabelText("3 waiting")).toHaveTextContent("3");
  });
});

describe("AppHeader", () => {
  it("contains the theme toggle and Find anything trigger", async () => {
    render(<AppHeader />);
    expect(screen.getByRole("button", { name: /theme/i })).toBeInTheDocument();
    const findBtn = screen.getByRole("button", { name: "Find anything" });
    await userEvent.click(findBtn);
    expect(findBtn).toBeInTheDocument();
  });
});

describe("ThemeToggle", () => {
  it("renders as a button with accessible label", () => {
    render(<ThemeToggle />);
    const button = screen.getByRole("button", { name: /theme/i });
    expect(button).toBeInTheDocument();
  });

  it("calls setTheme on click", async () => {
    mockTheme = "light";
    render(<ThemeToggle />);
    const user = userEvent.setup();
    const button = screen.getByRole("button", { name: /theme/i });
    await user.click(button);
    expect(mockSetTheme).toHaveBeenCalledWith("dark");
  });

  it("calls setTheme on click when theme is dark", async () => {
    mockTheme = "dark";
    render(<ThemeToggle />);
    const user = userEvent.setup();
    const button = screen.getByRole("button", { name: /switch to light theme/i });
    expect(button).toBeInTheDocument();
    await user.click(button);
    expect(mockSetTheme).toHaveBeenCalledWith("light");
  });
});

describe("ThemeProvider", () => {
  it("renders children wrapped cleanly", () => {
    const { container } = render(
      <ThemeProvider attribute="class">
        <span>Child content</span>
      </ThemeProvider>,
    );
    expect(container).toHaveTextContent("Child content");
  });
});
