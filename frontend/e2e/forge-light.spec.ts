// SPDX-License-Identifier: Apache-2.0
import { test, expect } from "@playwright/test";

test("ForgeSurface light position equals the active line node center at 1440px and 375px", async ({
  page,
}) => {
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

  await page.route("**/api/v1/**", async (route) => {
    const url = route.request().url();
    if (url.includes("/auth/")) return route.fallback();
    if (url.includes("/projects/p-1/autonomous-deploy/r-1")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "r-1",
          project_id: "p-1",
          attempt_number: 1,
          status: "running",
          strategy: "automatic",
          progress_pct: 40,
          started_at: new Date().toISOString(),
          stages: [
            {
              id: "s-1",
              run_id: "r-1",
              stage_name: "G1_blueprint",
              gate_id: "G1",
              position: 0,
              status: "succeeded",
              progress_pct: 100,
            },
            {
              id: "s-2",
              run_id: "r-1",
              stage_name: "G2_artifact",
              gate_id: "G2",
              position: 1,
              status: "running",
              progress_pct: 0,
            },
            {
              id: "s-3",
              run_id: "r-1",
              stage_name: "G3_consistency",
              gate_id: "G3",
              position: 2,
              status: "pending",
              progress_pct: 0,
            },
          ],
          places: [
            {
              stage: "deliver_1",
              kind: "docker",
              place: "Docker",
              title: "Docker",
              state: "waiting",
              links: [],
              error: "",
            },
          ],
          gates: [],
        }),
      });
    }
    if (url.includes("/projects/p-1")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "p-1",
          name: "Forge Test",
          path: "/srv/forge-test",
          repo_url: null,
          archived_at: null,
          indexed_file_count: 10,
          tags: [],
          favourite: false,
        }),
      });
    }
    if (url.includes("/deployments")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ deployments: [], places: [] }),
      });
    }
    if (url.includes("/approvals")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ change_sets: [] }),
      });
    }
    if (url.includes("/ai/limits")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ reached: [], models: 1, nothing_left: false }),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({}),
    });
  });

  for (const size of [
    { width: 1440, height: 900 },
    { width: 375, height: 812 },
  ]) {
    await page.setViewportSize(size);
    await page.goto("/projects/p-1/autonomous-deploy/r-1");
    await expect(page.getByTestId("run-view")).toBeVisible();
    await page.waitForTimeout(300);

    const delta = await page.evaluate(() => {
      const stage = document.querySelector(".stage") as HTMLElement | null;
      const metal = document.querySelector(".stage canvas.surface") as HTMLCanvasElement | null;
      const nodeDot = document.querySelector(
        '.nd[data-id="G2_artifact"] .dot',
      ) as SVGCircleElement | null;
      if (!stage || !metal || !nodeDot) return null;

      const stageRect = stage.getBoundingClientRect();
      const dotRect = nodeDot.getBoundingClientRect();
      const expectedX = dotRect.left + dotRect.width / 2 - stageRect.left;
      const expectedY = dotRect.top + dotRect.height / 2 - stageRect.top;

      const lightsRaw = metal.dataset.lights || "";
      const firstLamp = lightsRaw
        .split("|")
        .map((entry) => entry.split(",").map(Number))
        .find((vals) => vals.length === 4 && vals[3] === 0);
      if (!firstLamp) return { missingLamp: true, lightsRaw, expectedX, expectedY };

      return {
        missingLamp: false,
        dx: Math.abs(firstLamp[0] - expectedX),
        dy: Math.abs(firstLamp[1] - expectedY),
        lampX: firstLamp[0],
        lampY: firstLamp[1],
        expectedX,
        expectedY,
      };
    });

    expect(delta).not.toBeNull();
    expect(delta?.missingLamp).toBe(false);
    expect(delta?.dx).toBeLessThan(3);
    expect(delta?.dy).toBeLessThan(3);
  }
});
