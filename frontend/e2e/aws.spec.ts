// SPDX-License-Identifier: Apache-2.0
/**
 * A small shop goes to AWS and back, by clicking: connecting the account, the plan with its price, the yes, a changed
 * value, a wish, new code, going back, a pause, and taking everything down.
 *
 * The browser, the server, the agent, OpenTofu with its AWS provider, Docker and the registry are the real ones. AWS itself
 * is `scripts/ci/pretend_aws.py`, which keeps the resources and really runs the containers, and the AI provider is
 * `scripts/ci/scripted_gemini.py`. Nothing here can reach a real account, and nothing costs anything.
 *
 * It needs a project whose agent runs on this computer, in a copy of `agent/internal/executor/testdata/shop` that has only
 * `server.js` in it, with
 *
 *     AWS_ENDPOINT_URL=http://127.0.0.1:15555 FORGEOPS_ECR_HOST=127.0.0.1:15000 HTTP_PROXY=http://127.0.0.1:15555
 *
 * and then
 *
 *     E2E_AWS_PROJECT_ID=… E2E_AWS_WORKSPACE=… E2E_AWS=http://127.0.0.1:15555 playwright test --project=aws
 */
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { gotoAsOperator, signIn } from "./helpers/auth";

test.describe.configure({ mode: "serial" });

const PROJECT = process.env.E2E_AWS_PROJECT_ID ?? "";
const WORKSPACE = process.env.E2E_AWS_WORKSPACE ?? "";
const AWS = new URL(process.env.E2E_AWS ?? "http://127.0.0.1:15555");
/** Fetching images, planning and starting a container, on a computer that does other things as well. */
const LONG = 240_000;

/** What a visitor of the shop gets. Its address is one of AWS, so it is asked for through the simulated one. */
function visit(address: string): Promise<string> {
  return new Promise((resolve, reject) => {
    http
      .get({ host: AWS.hostname, port: AWS.port, path: address, timeout: 20_000 }, (answer) => {
        let body = "";
        answer.on("data", (part: Buffer) => (body += part.toString()));
        answer.on("end", () => resolve(body));
      })
      .on("error", reject);
  });
}

async function addressOf(page: Page): Promise<string> {
  return (await page.getByTestId("deployment-address").getAttribute("href", { timeout: LONG }))!;
}

/** The page of the deployment that runs now, from the overview, which is where somebody comes from. */
async function openRunning(page: Page): Promise<void> {
  await gotoAsOperator(page, "/deployments");
  await page.locator('[data-testid^="place-"]').getByRole("link").first().click();
  await expect(page.getByTestId("deployment-page")).toBeVisible();
  await expect(page.getByTestId("deployment-state")).toHaveText("Runs", { timeout: LONG });
}

/** Waits for the page of a deployment that was just started, and for its end. */
async function until(page: Page, state: string): Promise<void> {
  await expect(page.getByTestId("deployment-state")).toHaveText(state, { timeout: LONG });
}

test("the account is connected, in the region it says itself", async ({ page }) => {
  expect(PROJECT, "E2E_AWS_PROJECT_ID names the project").not.toBe("");
  await signIn(page);
  await gotoAsOperator(page, `/settings/integrations?project=${PROJECT}`);
  await page.getByTestId("aws-way-key").check({ timeout: 90_000 });
  await page.getByLabel("Access key ID").fill("PRETENDEDACCESSKEY");
  await page.getByLabel("Secret access key").fill("pretend-secret-access-key");
  await page.getByTestId("connect-aws-submit").click();
  const card = page.getByTestId("aws-account-123456789012");
  await expect(card).toBeVisible({ timeout: 120_000 });
  // A key names no region, so the closest one is offered and nothing is assumed.
  await expect(card.getByTestId("aws-region")).toHaveValue("");
  await card.getByTestId("aws-region").selectOption("ap-south-1");
  await expect(card.getByTestId("prepare-account")).toBeEnabled();
  await card.getByTestId("prepare-account").click();
  await expect(card).toContainText("forgeops-state-123456789012-ap-south-1", { timeout: 60_000 });
  await expect(page.locator("body")).not.toContainText("pretend-secret-access-key");
});

test("a plan is made for AWS, and its files are written", async ({ page }) => {
  await gotoAsOperator(page, `/projects/${PROJECT}/deploy?mode=manual`);
  await page.getByTestId("start-plan").click();
  await page.getByTestId("question-target").getByText("On AWS, with Fargate").click();
  await page.getByTestId("decide-for-me").click();
  await expect(page.getByTestId("file-infra/main.tf")).toBeVisible({ timeout: 60_000 });
  await page.getByTestId("files-done").click();
  await page.getByTestId("generate-prompt").click();
  await expect(page.getByTestId("prompt-text")).toHaveValue(/### infra\/main\.tf/, {
    timeout: 60_000,
  });
  await page.getByTestId("prompt-done").click();
  await page.getByTestId("write-files").click();
  await page.getByTestId("place-files").click({ timeout: 90_000 });
  await expect
    .poll(() => fs.existsSync(path.join(WORKSPACE, "infra/main.tf")), { timeout: 60_000 })
    .toBe(true);
  await page.getByTestId("write-done").click();
  await expect(page.getByTestId("deliver-0")).toBeVisible();
});

test("it says where it goes, asks for the one value, and shows the price first", async ({
  page,
}) => {
  await gotoAsOperator(page, `/projects/${PROJECT}/deploy`);
  await page.getByRole("button", { name: /The real thing/ }).click();
  await page.getByTestId("choose-aws-place").click({ timeout: 60_000 });
  await expect(page.getByTestId("aws-place-chosen")).toContainText("Asia Pacific (Mumbai)");
  const run = page.getByTestId("run-step-0");
  await expect(run).toBeDisabled(); // a value is still missing
  await page.getByLabel("SESSION_SECRET", { exact: true }).fill("twelve-chars");
  await page.getByTestId("save-values").click();
  await expect(run).toBeEnabled({ timeout: 60_000 });
  await run.click();
  const plan = page.getByTestId("infrastructure-plan");
  await expect(plan).toBeVisible({ timeout: LONG });
  await expect(plan.getByTestId("plan-create")).toContainText("New: 11");
  await expect(plan.getByTestId("plan-costs")).toContainText("About $41.51 a month");
  await plan.getByTestId("agree-to-plan").click();
  await expect(page.getByTestId("runs-0")).toContainText("It runs at http://", { timeout: LONG });
  await page.getByRole("link", { name: "Look after it" }).click();
  await until(page, "Runs");
  expect(await visit(await addressOf(page))).toBe("version 1, secret of 12 letters");
  await expect(page.getByTestId("part-web")).toContainText("1 of 1 running", { timeout: 60_000 });
  await page.getByTestId("log-web").click();
  await expect(page.getByTestId("part-log")).toContainText("listening on 3000", {
    timeout: 60_000,
  });
  await expect(page.getByTestId("deployment-events")).toContainText(
    "Saw the plan: 11 to create, about $41.51 a month.",
  );
});

test("new code goes out with one button", async ({ page }) => {
  const code = path.join(WORKSPACE, "server.js");
  fs.writeFileSync(code, fs.readFileSync(code, "utf8").replace("version 1", "version 2"));
  await openRunning(page);
  const before = page.url();
  await page.getByTestId("deliver-again").click();
  await expect(page).not.toHaveURL(before, { timeout: 60_000 });
  // This is production, which asks, even though only the version is another one.
  await page.getByTestId("agree-to-plan").click({ timeout: LONG });
  await until(page, "Runs");
  expect(await visit(await addressOf(page))).toBe("version 2, secret of 12 letters");
  await expect(page.getByTestId("place-history").getByRole("listitem")).toHaveCount(2);
});

test("a wish in the user's own words becomes a change that is priced and delivered", async ({
  page,
}) => {
  await openRunning(page);
  await page.getByTestId("improve-wish").fill("Nobody reads logs that are older than a week.");
  await page.getByTestId("request-change").click();
  await expect(page.getByTestId("idea-logs")).toContainText("Keep the log for a week", {
    timeout: 90_000,
  });
  await page.getByTestId("do-ideas").click();
  await page.getByTestId("place-files").click({ timeout: 90_000 });
  await expect
    .poll(() => fs.readFileSync(path.join(WORKSPACE, "infra/main.tf"), "utf8"), {
      timeout: 60_000,
    })
    .toContain("retention_in_days = 7");
  await page.getByTestId("deploy-change").click();
  const plan = page.getByTestId("infrastructure-plan");
  await expect(plan.getByTestId("plan-update")).toContainText("log web (retention_in_days)", {
    timeout: LONG,
  });
  await plan.getByTestId("agree-to-plan").click();
  await until(page, "Runs");
});

test("an earlier version comes back without being built again", async ({ page }) => {
  const code = path.join(WORKSPACE, "server.js");
  fs.writeFileSync(code, 'console.error("the orders table is gone"); process.exit(7);\n');
  await openRunning(page);
  await page.getByTestId("deliver-again").click();
  await page.getByTestId("agree-to-plan").click({ timeout: LONG });
  await until(page, "Delivered, and does not run");
  await expect(page.getByTestId("deployment-failure")).toContainText("the orders table is gone");
  // The oldest one is the first version, and today's code is broken. Only its image can bring it back.
  await page.getByRole("button", { name: "Go back to this" }).last().click();
  await expect(page.getByTestId("deployment-failure")).toHaveCount(0, { timeout: 60_000 });
  await page.getByTestId("agree-to-plan").click({ timeout: LONG });
  await until(page, "Runs");
  expect(await visit(await addressOf(page))).toBe("version 1, secret of 12 letters");
});

test("it is paused over the weekend and started again", async ({ page }) => {
  await openRunning(page);
  await page.getByTestId("act-pause").click({ timeout: 60_000 });
  // Production asks before what is live stops.
  await page.getByTestId("confirm-step").click({ timeout: 30_000 });
  await expect(async () => {
    await page.getByRole("button", { name: "Look again" }).first().click();
    await expect(page.getByTestId("act-resume")).toBeVisible({ timeout: 10_000 });
  }).toPass({ timeout: 90_000 });
  await page.getByTestId("act-resume").click();
  await page.getByTestId("confirm-step").click({ timeout: 30_000 });
  await expect(async () => {
    await page.getByRole("button", { name: "Look again" }).first().click();
    await expect(page.getByTestId("part-web")).toContainText("1 of 1 running", { timeout: 10_000 });
  }).toPass({ timeout: LONG });
});

test("everything is taken down, and the page says so", async ({ page }) => {
  await openRunning(page);
  await page.getByTestId("take-down").click();
  await page.getByTestId("take-down-name").fill("production");
  await page.getByTestId("take-down-go").click();
  const plan = page.getByTestId("infrastructure-plan");
  await expect(plan.getByTestId("plan-delete")).toContainText("Deleted: 11", { timeout: LONG });
  await plan.getByTestId("agree-to-plan").click();
  await until(page, "Taken down");
  await gotoAsOperator(page, "/deployments");
  const place = page.locator('[data-testid^="place-"]').first();
  await expect(place).toContainText("Taken down");
  await expect(place).not.toContainText("a month"); // it costs nothing any more
});
