// SPDX-License-Identifier: Apache-2.0
import type { Spot } from "./types";

/**
 * The hand of the engineer: a pointer that goes to a field or a button, with the text appearing in it. It is drawn over
 * the page and changes nothing in it, so a form the user is filling in is never touched. What really happens are the calls,
 * and they do not wait for it.
 */

const MOVE_MS = 170;
const TYPE_MS = 260;
const FIRST_MS = 1500;
const NEXT_MS = 250;

const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
const still = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;

interface Hand {
  root: HTMLElement;
  pointer: HTMLElement;
  ring: HTMLElement;
  text: HTMLElement;
}
let hand: Hand | null = null;

function make(tag: string, className: string, into: HTMLElement): HTMLElement {
  const element = document.createElement(tag);
  element.className = className;
  into.append(element);
  return element;
}

function theHand(): Hand {
  if (hand && document.body.contains(hand.root)) return hand;
  const root = make("div", "pointer-events-none fixed inset-0 z-50 opacity-0", document.body);
  root.setAttribute("aria-hidden", "true");
  root.dataset.testid = "engineer-hand";
  root.style.transition = "opacity 150ms";
  const ring = make("div", "absolute left-0 top-0 rounded-lg ring-2 ring-sky-500", root);
  ring.style.boxShadow = "0 0 0 6px rgb(14 165 233 / 0.2)";
  const text = make(
    "div",
    "absolute left-0 top-0 overflow-hidden whitespace-nowrap rounded bg-background px-1 font-mono text-sm text-foreground",
    root,
  );
  const pointer = make("div", "absolute left-0 top-0 flex items-start gap-1", root);
  // An arrow like the one people know, with a name on it so that nobody takes it for their own.
  pointer.innerHTML =
    '<svg width="22" height="22" viewBox="0 0 24 24"><path d="M5 3l14 8-6 1.6L9.6 19z" fill="#0284c7" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/></svg>' +
    '<span class="mt-3 rounded bg-sky-600 px-1.5 py-0.5 text-xs font-medium text-white shadow">Engineer</span>';
  for (const part of [ring, pointer]) {
    part.style.transition = `transform ${MOVE_MS}ms ease-out, width ${MOVE_MS}ms, height ${MOVE_MS}ms`;
  }
  hand = { root, pointer, ring, text };
  return hand;
}

/**
 * The place a spot means: `testid:…`, `id:…`, `label:…` for the field with that label, `text:…` for a button, and `open:…`
 * for a choice that shows other fields.
 */
export function find(at: string): HTMLElement | null {
  const [kind, name] = [at.slice(0, at.indexOf(":")), at.slice(at.indexOf(":") + 1)];
  const words = (element: Element) => (element.textContent ?? "").trim();
  const seen = (element: Element | null | undefined) =>
    element instanceof HTMLElement && !element.closest("[data-engineer]") ? element : null;
  if (kind === "testid")
    return seen(document.querySelector(`[data-testid=${JSON.stringify(name)}]`));
  if (kind === "id") return seen(document.getElementById(name));
  if (kind === "label") {
    const label = [...document.querySelectorAll("label")].find((one) => words(one) === name);
    return seen(label?.control ?? label);
  }
  if (kind === "open")
    return seen(
      [...document.querySelectorAll("label")].find((one) => words(one).startsWith(name))?.control,
    );
  return seen([...document.querySelectorAll("button, a")].find((one) => words(one) === name));
}

/** Puts the hand on a place as it is now. A page that is still loading moves its fields. */
function goTo(place: HTMLElement): void {
  const box = place.getBoundingClientRect();
  const { pointer, ring, text } = theHand();
  ring.style.width = `${box.width}px`;
  ring.style.height = `${box.height}px`;
  ring.style.transform = `translate(${box.left}px, ${box.top}px)`;
  pointer.style.transform = `translate(${box.left + Math.min(box.width - 12, 36)}px, ${box.top + box.height - 10}px)`;
  text.style.transform = `translate(${box.left + 8}px, ${box.top + Math.max((box.height - 24) / 2, 0)}px)`;
  text.style.maxWidth = `${Math.max(box.width - 16, 40)}px`;
}

async function appears(at: string, patience: number): Promise<HTMLElement | null> {
  const until = Date.now() + patience;
  for (;;) {
    const found = find(at);
    if (found || Date.now() > until) return found;
    await pause(50);
  }
}

/** Goes from spot to spot. One that is not on the page is passed over: the work is done either way. */
export async function point(spots: Spot[], stop: () => boolean): Promise<void> {
  if (spots.length === 0 || document.hidden) return;
  // Many of them go by faster, so that twenty values do not take longer to show than to store.
  const hurry = Math.min(1, 5 / spots.length);
  let first = true;
  for (const spot of spots) {
    const place = await appears(spot.at, first ? FIRST_MS : NEXT_MS);
    if (stop()) return;
    first = false;
    if (!place) continue;
    place.scrollIntoView({ block: "center", behavior: "instant" as ScrollBehavior });
    const { root, text, ring } = theHand();
    const slow = still() ? 0 : hurry;
    root.style.opacity = "1";
    text.style.visibility = "hidden";
    goTo(place);
    await pause(MOVE_MS * slow);
    if (spot.text) {
      text.style.visibility = "visible";
      const beats = Math.max(1, Math.round(8 * slow));
      for (let beat = 1; beat <= beats; beat += 1) {
        goTo(place);
        text.textContent = spot.text.slice(0, Math.ceil((spot.text.length * beat) / beats));
        await pause((TYPE_MS * slow) / beats);
      }
    } else if (slow) {
      // Pressing it.
      ring.animate?.([{ opacity: 1 }, { opacity: 0.3 }, { opacity: 1 }], { duration: 160 });
      await pause(120 * slow);
    }
    // The one thing it really presses. Nothing is stored by it, and without it the fields it goes to next are not there.
    if (spot.at.startsWith("open:")) place.click();
    if (stop()) return;
  }
}

export function putAway(): void {
  if (hand) hand.root.style.opacity = "0";
}
