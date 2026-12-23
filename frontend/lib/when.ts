// SPDX-License-Identifier: Apache-2.0

/** A moment the server sent. PostgreSQL writes `2026-12-23 04:02:59.78+00`, which not every browser understands. */
export function timeOf(text: string | null | undefined): Date | null {
  if (!text) return null;
  const date = new Date(text.replace(" ", "T").replace(/([+-]\d{2})$/, "$1:00"));
  return Number.isNaN(date.getTime()) ? null : date;
}

export function onDay(text: string | null | undefined): string {
  return timeOf(text)?.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) ?? "";
}

const STEPS = [
  [60, "minute"],
  [60, "hour"],
  [24, "day"],
  [30, "month"],
] as const;

/** How long ago something was, as a person would say it. */
export function ago(text: string | null | undefined, now = Date.now()): string {
  const then = timeOf(text);
  if (!then) return "";
  let amount = (now - then.getTime()) / 1000;
  let unit = "";
  for (const [size, next] of STEPS) {
    if (amount < size) break;
    amount /= size;
    unit = next;
  }
  if (unit === "") return "just now";
  const whole = Math.floor(amount);
  return `${whole} ${unit}${whole === 1 ? "" : "s"} ago`;
}
