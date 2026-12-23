// SPDX-License-Identifier: Apache-2.0

/**
 * Criterion 13's BROWSER half: a file is on the screen while it is being written.
 *
 * The journey's step 7 proves that the pieces of a file ARRIVE, in the documented order. That was true, once, of a page
 * that painted none of them, and only the DOM can tell the difference.
 *
 * A MutationObserver rather than a timer, because a timer and a stream are two clocks: whatever interval is chosen, the
 * run can finish between two looks. The browser calls the observer for every change. It watches the body and not the
 * file, because the file is not on the page yet when the writing starts.
 */

import { expect, test } from "@playwright/test";

import { gotoAsOperator, OPERATOR } from "./helpers/auth";
import { planInTheBrowser } from "./helpers/plan";
import { sqlScalar } from "./helpers/stack";

test.describe("Criterion 13: a file is painted while it is written", () => {
  test("a file grows on the screen across at least three distinct renders", async ({ page }) => {
    test.skip(
      OPERATOR.password === "",
      "E2E_OIDC_PASSWORD is unset, so there is no operator to sign in as",
    );
    test.setTimeout(300_000);

    // THE JOURNEY'S PROJECT, not a fresh one.
    //
    // Three earlier attempts created their own project and all three ended `validation -> error`
    // instead of `complete`, while `generation_runs` recorded the run as `accepted`. Generation and the
    // deterministic gate had both SUCCEEDED; what failed was the step after them. A change set is
    // admitted by the governance chokepoint only when the submitting device's pinned policy-bundle
    // digest matches the project's active one, and a project created by this test has neither a
    // published bundle nor a paired device -- so there was nothing to admit it. `change_sets` held no
    // row for any of those runs, which is what identified the cause rather than guesswork about the
    // prompt or the model.
    //
    // The journey's steps 2 and 3 establish exactly those prerequisites, so this reuses their project
    // instead of reproducing a pairing handshake that step 3 already covers.
    const found = sqlScalar(
      "SELECT id FROM projects WHERE name = 'e2e-fixture' ORDER BY created_at DESC LIMIT 1",
    );
    expect(
      found,
      "no `e2e-fixture` project: run the journey first -- it pairs the device and publishes the " +
        "bundle that the change-set submission at the end of a run requires",
    ).not.toBeNull();
    const projectId = found as string;

    await gotoAsOperator(page, `/projects/${projectId}/deploy`);
    // The journey left a plan here. A new one is made, so that there is something to write.
    const again = page.getByRole("button", { name: "Change" }).first();
    await expect(page.getByTestId("start-plan").or(again).first()).toBeVisible({ timeout: 30_000 });
    if (await again.isVisible()) await again.click();
    await planInTheBrowser(page);

    // INSTALL THE OBSERVER BEFORE THE CLICK, so nothing can be missed between starting the run and
    // the first token. It records a length only when the length CHANGES, so a re-render that paints
    // the same text does not manufacture a fake increment.
    await page.evaluate(() => {
      const w = window as unknown as { __paint?: number[]; __paintObserver?: MutationObserver };
      w.__paint = [];
      const read = () => {
        const pre = document.querySelector('[data-testid="file-text"]');
        if (!pre) return;
        const len = (pre.textContent ?? "").length;
        const seen = w.__paint!;
        if (len !== seen[seen.length - 1]) seen.push(len);
      };
      const observer = new MutationObserver(read);
      // `characterData` catches text growing inside the existing <pre>; `childList` with `subtree`
      // catches the <pre> being created in the first place. Both are needed: React may replace the
      // text node rather than mutate it.
      observer.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true,
      });
      w.__paintObserver = observer;
      read();
    });

    await page.getByTestId("write-files").click();

    await expect(page.getByTestId("place-files")).toBeVisible({ timeout: 120_000 });

    const lengths = await page.evaluate(() => {
      const w = window as unknown as { __paint?: number[]; __paintObserver?: MutationObserver };
      w.__paintObserver?.disconnect();
      return w.__paint ?? [];
    });

    // THE ASSERTION THE CRITERION MAKES. One file was on the screen in at least three states, each longer than the one
    // before. An answer that is held back until it is whole paints once, from nothing to everything. The page turns to
    // each file as it is begun, so a shorter length is the next file and not a file that shrank.
    const stretches: number[][] = [[]];
    for (const n of lengths.filter((length) => length > 0)) {
      const now = stretches[stretches.length - 1];
      if (now.length > 0 && n <= now[now.length - 1]) stretches.push([n]);
      else now.push(n);
    }
    const painted = stretches.reduce((longest, one) =>
      one.length > longest.length ? one : longest,
    );
    expect(
      painted.length,
      `the file was painted ${painted.length} time(s); lengths: ${JSON.stringify(lengths)}`,
    ).toBeGreaterThanOrEqual(3);

    // The observed lengths ARE the evidence for criterion 13, so they go to the run log.
    console.log(`criterion 13 — painted lengths: ${JSON.stringify(painted)}`);
  });
});
