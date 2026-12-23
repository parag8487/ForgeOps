// SPDX-License-Identifier: Apache-2.0
import { expect, it } from "vitest";
import { dollars } from "@/lib/money";
import { ago, timeOf } from "@/lib/when";

it("reads a moment the way PostgreSQL writes it, and the way everybody else does", () => {
  const moment = Date.UTC(2026, 11, 23, 4, 2, 59);
  for (const text of ["2026-12-23 04:02:59+00", "2026-12-23T04:02:59Z", "2026-12-23 05:02:59+01"]) {
    expect(timeOf(text)?.getTime()).toBe(moment);
  }
  expect(timeOf("soon")).toBeNull();
  expect(timeOf(null)).toBeNull();
});

it("says how long ago something was", () => {
  const now = Date.UTC(2026, 11, 23, 12);
  const before = (seconds: number) => ago(new Date(now - seconds * 1000).toISOString(), now);
  expect([5, 61, 7300, 90_000, 40 * 86_400].map(before)).toEqual([
    "just now",
    "1 minute ago",
    "2 hours ago",
    "1 day ago",
    "1 month ago",
  ]);
});

it("does not round a small price down to nothing", () => {
  expect([41.507, 0.0245, 0, -3.1, 1234.5].map(dollars)).toEqual([
    "$41.51",
    "$0.0245",
    "$0.00",
    "-$3.10",
    "$1,234.50",
  ]);
});
