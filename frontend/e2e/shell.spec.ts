import { test, expect } from "@playwright/test";

/**
 * WHY THIS FILE FULFILS ONE REQUEST, AND EXACTLY ONE
 *
 * These tests assert the authenticated shell: the bar, its six areas and their pages, the skip link, the
 * theme toggle, and one `h1` per route. Reaching that shell needs a session, and this job runs with
 * no backend at all -- that is the point of it, it is the fast gate.
 *
 * `AuthBoundary` recovers a session by calling `POST /auth/refresh`, because the access token lives
 * in memory and only the httpOnly refresh cookie survives a reload. With nothing listening, that
 * call fails, the boundary settles on "anonymous", and it redirects to `/login`. So every assertion
 * below was racing a redirect: the DOM captured at failure was the sign-in screen, and the handful
 * of tests that passed passed because a fast assertion beat the redirect rather than because the
 * shell was correct. Sixteen failures, three retries each, all of them this.
 *
 * So the refresh call -- and NOTHING else -- is fulfilled here. That is a test double for the one
 * dependency these tests are not about; authentication itself is proved elsewhere, by the journey
 * against a real Authentik and by tests/integration/test_authentik_real_idp.py against a real IdP.
 *
 * What is deliberately NOT stubbed: every product endpoint. `/projects`, `/audit`, `/readiness` and
 * the rest still hit an absent backend and still fail, because the second half of this file exists
 * to prove that an unreachable API produces a Problem Details panel and never a fabricated fixture.
 * Stubbing those would delete the assertion while appearing to strengthen it.
 */
test.beforeEach(async ({ page }) => {
  await page.route("**/auth/refresh", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        access_token: "smoke-only-not-a-real-token",
        subject: "smoke-only-not-a-real-subject",
        session_id: null,
      }),
    });
  });
});

test.describe("Shell layout", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/");
  });

  test("loads the homepage at localhost", async ({ page }) => {
    await expect(page).toHaveTitle(/ForgeOps/);
  });

  test("skip-link is present and receives focus on Tab", async ({ page }) => {
    const skipLink = page.locator('a[href="#main"]');
    await expect(skipLink).toBeAttached();
    await page.keyboard.press("Tab");
    await expect(skipLink).toBeFocused();
    await expect(skipLink).toHaveText("Skip to main content");
  });

  test("Dashboard link is keyboard activatable and has aria-current=page at /", async ({
    page,
  }) => {
    const homeLink = page.getByRole("link", { name: "Dashboard", exact: true });
    await expect(homeLink).toBeVisible();
    await expect(homeLink).toHaveAttribute("aria-current", "page");
    await expect(homeLink).toHaveAttribute("href", "/");
    // Focus and activate via keyboard
    await homeLink.focus();
    await expect(homeLink).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL("/");
  });

  test("active styling is applied to Dashboard at /", async ({ page }) => {
    const homeLink = page.getByRole("link", { name: "Dashboard", exact: true });
    await expect(homeLink).toHaveAttribute("aria-current", "page");
    await expect(homeLink).toHaveClass(/fg-nav-item/);
  });

  test("landmarks are correct: nav[Primary], main[#main]", async ({ page }) => {
    const nav = page.getByRole("navigation", { name: "Primary" });
    await expect(nav).toBeVisible();
    const main = page.locator("main#main");
    await expect(main).toBeVisible();
  });

  test("has exactly one h1 heading", async ({ page }) => {
    const headings = page.locator("h1");
    await expect(headings).toHaveCount(1);
  });

  test("theme toggle persists theme preference", async ({ page }) => {
    const themeToggle = page.getByRole("button", { name: /theme/i });
    await expect(themeToggle).toBeVisible();

    const html = page.locator("html");
    const wasDark = ((await html.getAttribute("class")) ?? "").includes("dark");

    // Click to change theme; wait for the View Transition callback to flip the html class.
    await themeToggle.click();
    if (wasDark) {
      await expect(html).not.toHaveClass(/\bdark\b/);
    } else {
      await expect(html).toHaveClass(/\bdark\b/);
    }

    // Reload and check persistence
    await page.reload();
    if (wasDark) {
      await expect(html).not.toHaveClass(/\bdark\b/);
    } else {
      await expect(html).toHaveClass(/\bdark\b/);
    }
  });

  test("no placeholder or disabled navigation items", async ({ page }) => {
    const nav = page.getByRole("navigation", { name: "Primary" });
    // Exact rather than `>= 1`, so that an entry without a page behind it fails here.
    await expect(nav.locator("a")).toHaveCount(AREAS.length);
    // No disabled elements
    const disabled = nav.locator('[aria-disabled="true"], [disabled]');
    await expect(disabled).toHaveCount(0);
    // No "Coming Soon" or placeholder text
    const navText = await nav.textContent();
    expect(navText).not.toContain("Coming Soon");
    expect(navText).not.toContain("Disabled");
    expect(navText).not.toContain("placeholder");
  });
});

/**
 * The routes, and the honesty rule they exist to enforce.
 *
 * Every entry of the navigation must reach a real page with exactly one `h1`, and no page may render
 * fabricated data. The second half is what these tests are really for: the dashboard used to
 * render a hardcoded project with a readiness score of 95 that no backend had computed, and three
 * feature modules shipped invented content. So `sampleProjects` must not come back, and the
 * feature surfaces with no endpoint must keep saying so.
 *
 * These assertions hold with the backend absent, which is the point — an unreachable API produces
 * a Problem Details panel, never a fallback fixture.
 */
const ROUTES = [
  { path: "/", nav: "Dashboard", area: "Dashboard" },
  { path: "/deploy", nav: "Deploy", area: "Deploy" },
  { path: "/deployments", nav: "Deployments", area: "Deployments" },
  { path: "/incidents", nav: "Incidents", area: "Deployments" },
  { path: "/monitoring", nav: "Monitoring", area: "Deployments" },
  { path: "/projects", nav: "Projects", area: "Projects" },
  { path: "/readiness", nav: "Readiness", area: "Projects" },
  { path: "/vault", nav: "Vault", area: "Projects" },
  { path: "/approvals", nav: "Approvals", area: "Approvals" },
  { path: "/settings", nav: "Overview", area: "Settings" },
  { path: "/onboarding", nav: "Getting started", area: "Settings" },
  { path: "/models", nav: "AI models", area: "Settings" },
  { path: "/pairing", nav: "Your computers", area: "Settings" },
  { path: "/settings/integrations", nav: "Integrations", area: "Settings" },
  { path: "/policies", nav: "Policies", area: "Settings" },
  { path: "/lessons", nav: "Lessons", area: "Settings" },
  { path: "/analysis", nav: "Plan analysis", area: "Settings" },
  { path: "/audit", nav: "Audit", area: "Settings" },
] as const;
const AREAS = [...new Set(ROUTES.map((one) => one.area))];

test.describe("Feature routes", () => {
  for (const { path, nav, area } of ROUTES) {
    test(`${path} renders, has one h1, and marks its nav item current`, async ({ page }) => {
      const response = await page.goto(path);
      expect(response?.status()).toBeLessThan(400);
      await expect(page.locator("h1")).toHaveCount(1);

      const primary = page.getByRole("navigation", { name: "Primary" });
      await expect(primary.locator("[aria-current]")).toHaveText(new RegExp(`^${area}`));
      const own =
        nav === area
          ? primary.getByRole("link", { name: nav, exact: true })
          : page.getByRole("navigation", { name: area }).getByRole("link", { name: nav });
      await expect(own).toHaveAttribute("aria-current", "page");
    });
  }

  test("every navigation entry navigates to a live route", async ({ page }) => {
    await page.goto("/");
    const primaryNav = page.getByRole("navigation", { name: "Primary" });
    for (const { path, nav, area } of ROUTES) {
      await primaryNav.getByRole("link", { name: area }).first().click();
      if (nav !== area) {
        await page
          .getByRole("navigation", { name: area })
          .getByRole("link", { name: nav, exact: true })
          .click();
      }
      await expect(page).toHaveURL(path);
      await expect(page.locator("h1")).toHaveCount(1);
    }
  });

  test("going from page to page is seen as a movement, in the direction of the menu", async ({
    page,
  }) => {
    // The styles of the movement were there for a while with nothing that started it, and nobody noticed: a page that
    // only jumps still works. It also ends early when something that travels is replaced on the way.
    await page.goto("/");
    await expect(page.locator("h1")).toHaveCount(1);
    await page.evaluate(() => {
      const seen: { took: number; way: string | undefined }[] = [];
      Object.assign(window, { seen });
      const start = document.startViewTransition.bind(document);
      document.startViewTransition = (change) => {
        const moving = start(change);
        let ready = 0;
        void moving.ready.then(() => (ready = performance.now()));
        void moving.finished.then(() =>
          seen.push({
            took: ready ? performance.now() - ready : 0,
            way: document.documentElement.dataset.go,
          }),
        );
        return moving;
      };
    });
    const bar = page.getByRole("navigation", { name: "Primary" });
    const last = () =>
      page.evaluate(() => (window as unknown as { seen: { took: number; way: string }[] }).seen);
    let before = 0;
    for (const [n, area] of [...AREAS.slice(1), "Dashboard" as const].entries()) {
      await bar.getByRole("link", { name: area }).first().click();
      await expect.poll(async () => (await last()).length).toBe(n + 1);
      const { took, way } = (await last())[n];
      expect(took, `to ${area}`).toBeGreaterThan(350);
      const at = AREAS.indexOf(area);
      expect(way, `to ${area}`).toBe(at >= before ? "on" : "back");
      before = at;
    }
  });

  test("no route renders the not-implemented panel", async ({ page }) => {
    // The panel exists so that a page nothing serves says so instead of showing samples. No page needs it any more.
    for (const { path } of ROUTES) {
      await page.goto(path);
      await expect(
        page.getByRole("heading", { name: /is not implemented in Phase 1/ }),
      ).toHaveCount(0);
      await expect(page.getByText("Why this screen is empty")).toHaveCount(0);
      // And it is a real surface rather than a blank one.
      await expect(page.locator("h1")).toHaveCount(1);
    }
  });

  test("the dashboard no longer renders the hardcoded sample project", async ({ page }) => {
    await page.goto("/");
    // The exact fixture that used to be here: one project named "ForgeOps Platform" with a
    // readinessScore of 95, both invented. `exact` matters on the number: a substring match for
    // "95" is satisfied by any prose or commit hash containing those digits, which is how this
    // assertion first passed for the wrong reason.
    await expect(page.getByText("ForgeOps Platform")).toHaveCount(0);
    await expect(page.getByText("95", { exact: true })).toHaveCount(0);
  });

  test("live panels surface a Problem Details envelope rather than falling back to fixtures", async ({
    page,
  }) => {
    // Force the PRODUCT API to fail. A fixture fallback would show content anyway; the contract is
    // that it must not.
    //
    // `/auth/` is excluded, and that exclusion is what makes the test measure what it claims. A blanket
    // abort of `**/api/v1/**` also kills `POST /auth/refresh`, so `AuthBoundary` settles on anonymous
    // and redirects to the sign-in screen -- and the assertion then fails because there is no panel on
    // that screen, not because a fixture leaked. `route.fallback()` hands those requests to the
    // handler registered at the top of this file instead.
    await page.route("**/api/v1/**", (route) =>
      route.request().url().includes("/auth/") ? route.fallback() : route.abort(),
    );
    await page.goto("/audit");
    await expect(page.getByText(/Could not load|does not know who you are/)).toBeVisible();
    await expect(page.getByText("USER_APPROVE")).toHaveCount(0);
  });
});
