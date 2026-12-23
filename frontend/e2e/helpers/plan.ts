// SPDX-License-Identifier: Apache-2.0
/**
 * From a project to the files of its deployment, the two ways the product offers it.
 *
 * The engineer in these tests is `scripts/ci/scripted_gemini.py`, which the stack starts in place of Google: a walk
 * through the pages must not depend on what a model feels like saying, on a key, or on how many requests are left.
 */
import { expect, type APIRequestContext, type Page } from "@playwright/test";

/** The step's stream has to end well. What it said on the way is in the message when it did not. */
async function step(
  request: APIRequestContext,
  url: string,
  headers: Record<string, string>,
): Promise<void> {
  const response = await request.post(url, { headers, timeout: 300_000 });
  const said = await response.text();
  expect(response.status(), said).toBe(200);
  expect(said, `the last thing ${url} said`).toMatch(/event: complete\n[^\n]*\n\n$/);
}

/** Everything up to the prompt, with the engineer's own recommendations. Returns the plan. */
export async function planThroughTheApi(
  request: APIRequestContext,
  api: string,
  headers: Record<string, string>,
  projectId: string,
): Promise<string> {
  const made = await request.post(`${api}/projects/${projectId}/plans`, {
    headers,
    data: { mode: "manual" },
  });
  expect(made.status(), await made.text()).toBe(201);
  const { id } = (await made.json()) as { id: string };
  await step(request, `${api}/plans/${id}/consult`, headers);
  const answered = await request.put(`${api}/plans/${id}/answers`, {
    headers,
    data: { decide_for_me: true },
  });
  expect(answered.status(), await answered.text()).toBe(200);
  await step(request, `${api}/plans/${id}/files`, headers);
  // As they were proposed. The prompt is written for exactly the files somebody agreed to.
  const agreed = await request.put(`${api}/plans/${id}/files`, { headers, data: { files: [] } });
  expect(agreed.status(), await agreed.text()).toBe(200);
  await step(request, `${api}/plans/${id}/prompt`, headers);
  return id;
}

/** The same, by clicking, on the project's deploy page. Ends when the files can be written. */
export async function planInTheBrowser(page: Page): Promise<void> {
  await page.getByTestId("start-plan").click();
  // Nothing is decided before the user was asked, and no prompt exists before its button was pressed.
  await expect(page.getByTestId("question-target")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("generate-prompt")).toHaveCount(0);
  await page.getByTestId("decide-for-me").click();
  await expect(page.getByTestId("file-Dockerfile")).toBeVisible({ timeout: 60_000 });
  await page.getByTestId("files-done").click();
  await expect(page.getByTestId("prompt-text")).toHaveCount(0);
  await page.getByTestId("generate-prompt").click();
  await expect(page.getByTestId("prompt-text")).toHaveValue(/### Dockerfile/, { timeout: 60_000 });
  await page.getByTestId("prompt-done").click();
  await expect(page.getByTestId("write-files")).toBeVisible();
}
