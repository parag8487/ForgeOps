// SPDX-License-Identifier: Apache-2.0
import { areaOf } from "@/components/layout/nav-routes";
import type { Spot } from "./types";

/**
 * The hand of the engineer: one mouse that stays on the screen while a job is being done. It travels to a menu entry, a
 * field or a button, presses it, and types letter by letter. It is drawn over the page and changes nothing in it, so a form
 * the user is filling in is never touched. What really happens are the calls, and they do not wait for it.
 */

/** Slow enough to follow with the eyes, and still much faster than a person. */
const TRAVEL_MS = 380;
const PRESS_MS = 260;
const LETTER_MS = 26;
const LONGEST_TYPING_MS = 700;
const FIRST_MS = 2500;
const NEXT_MS = 400;

const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
const still = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;

interface Hand {
  root: HTMLElement;
  mouse: HTMLElement;
  arrow: HTMLElement;
  label: HTMLElement;
  ring: HTMLElement;
  /** What was typed into each field of this step. It stays until the step is over, as it does in a form. */
  typed: HTMLElement[];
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
  const root = make("div", "engineer-hand", document.body);
  root.setAttribute("aria-hidden", "true");
  root.dataset.testid = "engineer-hand";
  const ring = make("div", "engineer-ring", root);
  const mouse = make("div", "engineer-mouse", root);
  const arrow = make("div", "engineer-arrow", mouse);
  arrow.innerHTML =
    '<svg width="26" height="30" viewBox="0 0 26 30"><path d="M3 2.5v21l5.6-5.2 3.7 8.4 4.3-1.9-3.7-8.2 7.7-.6z" fill="var(--hot)" stroke="var(--stage)" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  const label = make("span", "engineer-label", mouse);
  label.textContent = "Engineer";
  mouse.style.transform = `translate(${window.innerWidth / 2}px, ${window.innerHeight / 2}px)`;
  hand = { root, mouse, arrow, label, ring, typed: [] };
  return hand;
}

/** Shows the hand, with a word for what it is doing. Without a word it only waits. */
export function present(doing = "Engineer"): void {
  const { root, label } = theHand();
  root.dataset.on = "true";
  if (label.textContent !== doing) label.textContent = doing;
}

export function putAway(): void {
  if (!hand) return;
  delete hand.root.dataset.on;
  delete document.querySelector<HTMLElement>("[data-engineer-dock]")?.dataset.side;
  forgetTyped();
}

/** The step is over: what stood in the fields goes, and the frame around the last one too. */
export function forgetTyped(): void {
  if (!hand) return;
  for (const one of hand.typed.splice(0)) one.remove();
  delete hand.ring.dataset.on;
}

const words = (element: Element) => (element.textContent ?? "").trim();
const seen = (element: Element | null | undefined) =>
  element instanceof HTMLElement && !element.closest("[data-engineer]") ? element : null;

/**
 * The place a spot means: `testid:…`, `id:…`, `label:…` for the field with that label, `text:…` for a button, `menu:…` for
 * the entry of a page in the menu, `now:…` for what is being worked on in a list, `open:…` for a choice or a button that shows
 * other fields, and `pick:…` for an option to choose, by its test id.
 */
export function find(at: string): HTMLElement | null {
  const kind = at.slice(0, at.indexOf(":"));
  const name = at.slice(at.indexOf(":") + 1);
  if (kind === "testid" || kind === "pick")
    return seen(document.querySelector(`[data-testid=${JSON.stringify(name)}]`));
  if (kind === "id") return seen(document.getElementById(name));
  if (kind === "now") {
    // The part of a list that is being worked on at this moment, such as one of the gates.
    const list = document.querySelector(`[data-testid=${JSON.stringify(name)}]`);
    return seen(list?.querySelector("[data-status=running]") ?? list);
  }
  if (kind === "menu")
    return seen(
      document.querySelector(`nav[aria-label="Primary"] a[href=${JSON.stringify(name)}]`),
    );
  if (kind === "label") {
    const label = [...document.querySelectorAll("label")].find((one) => words(one) === name);
    return seen(label?.control ?? label);
  }
  if (kind === "open") {
    const label = [...document.querySelectorAll("label")].find((one) =>
      words(one).startsWith(name),
    );
    return seen(
      label?.control ??
        [...document.querySelectorAll("[role=radio], [role=tab]")].find((one) =>
          words(one).startsWith(name),
        ) ??
        [...document.querySelectorAll('button[aria-expanded="false"]')].find((one) =>
          words(one).startsWith(name),
        ),
    );
  }
  return seen([...document.querySelectorAll("button, a")].find((one) => words(one) === name));
}

/** The entry of the menu that leads to a page: its area. The menu itself knows which one that is. */
export function menuOf(path: string): string {
  return areaOf(path.split("?")[0])?.href ?? "/";
}

async function appears(at: string, patience: number): Promise<HTMLElement | null> {
  const until = Date.now() + patience;
  for (;;) {
    const found = find(at);
    if (found && found.getClientRects().length > 0) return found;
    if (Date.now() > until) return found;
    await pause(50);
  }
}

/** Where a place is, asked again each time: a page that draws a field anew puts another one there. */
type Place = () => HTMLElement | null;

/** Puts the frame and the mouse on a place as it is now. A page that is still loading moves its fields. */
function goTo(place: Place, typed?: HTMLElement): void {
  const box = place()?.getBoundingClientRect();
  // For a moment it may not be there at all. The mouse waits where it is.
  if (!box || (box.width === 0 && box.height === 0)) return;
  const { mouse, ring } = theHand();
  ring.dataset.on = "true";
  ring.style.width = `${box.width}px`;
  ring.style.height = `${box.height}px`;
  ring.style.transform = `translate(${box.left}px, ${box.top}px)`;
  const inside = Math.min(Math.max(box.width * 0.35, 14), 90);
  mouse.style.transform = `translate(${box.left + Math.min(inside, box.width - 6)}px, ${box.top + box.height * 0.55}px)`;
  if (typed) {
    typed.style.transform = `translate(${box.left}px, ${box.top}px)`;
    typed.style.width = `${box.width}px`;
    typed.style.height = `${box.height}px`;
  }
}

/** Where the point of the arrow really is at this moment, and where it is going to. */
function wayLeft(mouse: HTMLElement): number {
  const at = /matrix\(([^)]+)\)/.exec(window.getComputedStyle(mouse).transform)?.[1].split(",");
  const to = /translate\(([-\d.]+)px, ([-\d.]+)px\)/.exec(mouse.style.transform);
  if (!at || !to) return 0;
  return Math.hypot(Number(at[4]) - Number(to[1]), Number(at[5]) - Number(to[2]));
}

/**
 * Waits until the arrow has arrived. It once pressed after a fixed time, and on a long way, or while the page was busy, the
 * press was seen where nothing was. A page that is still loading moves its fields, so the place is looked at again.
 */
async function arrive(place: Place, pace: number): Promise<void> {
  if (pace <= 0) return goTo(place);
  const { mouse } = theHand();
  for (let looks = 0; looks < 90; looks += 1) {
    // What is above it may only have been loaded now and push it away, and a long page scrolls for longer than one waits.
    const box = place()?.getBoundingClientRect();
    if (looks > 12 && box && (box.bottom < 0 || box.top > window.innerHeight))
      place()?.scrollIntoView({ block: "center", behavior: "auto" });
    goTo(place);
    await pause(16);
    if (wayLeft(mouse) < 1.5) return;
  }
}

/** The card of the job lies over the page. Where it hides what it speaks of, it goes to the other side. */
export function makeWay(place: Place): void {
  const dock = document.querySelector<HTMLElement>("[data-engineer-dock]");
  const card = dock?.querySelector<HTMLElement>("[data-testid=engineer-job]");
  const target = place()?.getBoundingClientRect();
  if (!dock || !card || !target) return;
  const hides = () => {
    const box = card.getBoundingClientRect();
    return (
      box.left < target.right + 8 &&
      box.right > target.left - 8 &&
      box.top < target.bottom + 8 &&
      box.bottom > target.top - 8
    );
  };
  if (!hides()) return;
  const was = dock.dataset.side;
  for (const side of ["left", "top", "right"]) {
    dock.dataset.side = side;
    if (!hides()) return;
  }
  if (was) dock.dataset.side = was;
  else delete dock.dataset.side;
}

async function travel(place: Place, pace: number): Promise<void> {
  const top = () => place()?.getBoundingClientRect().top ?? 0;
  const box = place()?.getBoundingClientRect();
  if (!box) return;
  // Many places go by faster, and then the arrow has to be faster too.
  theHand().root.style.setProperty("--travel", `${Math.round(TRAVEL_MS * pace)}ms`);
  if (box.top < 60 || box.bottom > window.innerHeight - 40) {
    place()?.scrollIntoView({ block: "center", behavior: pace > 0 ? "smooth" : "auto" });
    // The mouse arrives when the page has stopped moving.
    let before = NaN;
    for (let looks = 0; looks < 12 && top() !== before; looks += 1) {
      before = top();
      await pause(45);
    }
  }
  makeWay(place);
  await arrive(place, pace);
}

/** What is pressed shows it itself, as a button does under a finger. A form the engineer does not fill in would look dead. */
function pressed(place: HTMLElement | null, ms: number): void {
  const button = place?.closest<HTMLElement>("button, a, label, summary, [role=radio]");
  if (!button) return;
  button.dataset.engineerPress = "";
  setTimeout(() => delete button.dataset.engineerPress, ms);
}

async function press(pace: number, place?: Place): Promise<void> {
  if (pace <= 0) return;
  const { root, arrow, mouse } = theHand();
  const wave = make("div", "engineer-wave", root);
  wave.style.transform = mouse.style.transform;
  arrow.dataset.down = "true";
  pressed(place?.() ?? null, PRESS_MS * pace + 220);
  await pause(PRESS_MS * pace);
  delete arrow.dataset.down;
  setTimeout(() => wave.remove(), 450);
}

/** The text in the field, drawn the way the field would show it. */
function sheetFor(place: HTMLElement): HTMLElement {
  const { root, typed } = theHand();
  const sheet = make("div", "engineer-typed", root);
  const look = window.getComputedStyle(place);
  for (const name of [
    "font",
    "color",
    "paddingLeft",
    "paddingRight",
    "borderRadius",
    "letterSpacing",
  ] as const) {
    sheet.style[name] = look[name];
  }
  typed.push(sheet);
  return sheet;
}

async function type(place: Place, text: string, pace: number): Promise<void> {
  const field = place();
  if (!field) return;
  const sheet = sheetFor(field);
  goTo(place, sheet);
  sheet.dataset.writing = "true";
  const total = Math.min(text.length * LETTER_MS, LONGEST_TYPING_MS) * pace;
  const beats = Math.max(1, Math.min(text.length, Math.round(total / 16)));
  for (let beat = 1; beat <= beats; beat += 1) {
    sheet.textContent = text.slice(0, Math.ceil((text.length * beat) / beats));
    goTo(place, sheet);
    await pause(total / beats);
  }
  delete sheet.dataset.writing;
}

/** Goes to a page the way a person does, through the menu. Returns when it has been pressed. */
export async function pressMenu(path: string): Promise<void> {
  if (document.hidden) return;
  present("Opening the page");
  const entry = find(`menu:${menuOf(path)}`);
  if (!entry || entry.getClientRects().length === 0) return;
  const pace = still() ? 0 : 1;
  const there = () => find(`menu:${menuOf(path)}`);
  await travel(there, pace);
  await press(pace, there);
}

const isChosen = (option: HTMLElement | null) => option?.querySelector("input")?.checked ?? false;

/** The options of the same question that are ticked and do not belong to the answers. A radio button gives way by itself. */
function chosenBeside(option: HTMLElement, picks: Set<string>): HTMLElement[] {
  const all = option.closest("fieldset")?.querySelectorAll<HTMLElement>("label[data-testid]") ?? [];
  return [...all].filter(
    (one) =>
      !picks.has(`pick:${one.dataset.testid}`) &&
      one.querySelector<HTMLInputElement>("input[type=checkbox]")?.checked,
  );
}

/**
 * Goes from spot to spot. One that is not on the page is passed over: the work is done either way. With `only looking`, it
 * goes there and presses nothing.
 */
export async function point(
  spots: Spot[],
  stop: () => boolean,
  onlyLooking = false,
): Promise<void> {
  if (spots.length === 0 || document.hidden) return;
  // Many of them go by faster, so that twenty values do not take a minute to show.
  const pace = still() ? 0 : Math.max(0.35, Math.min(1, 7 / spots.length));
  let first = true;
  const picks = new Set(spots.filter((one) => one.at.startsWith("pick:")).map((one) => one.at));
  /** Goes to one option and really presses it. */
  const choose = async (option: () => HTMLElement | null) => {
    present("Choosing");
    await travel(option, pace);
    if (stop()) return;
    await press(pace, option);
    option()?.click();
  };
  for (const spot of spots) {
    const found = await appears(spot.at, first ? FIRST_MS : NEXT_MS);
    if (stop()) return;
    if (!found) continue;
    let last: HTMLElement | null = found;
    const place = () => (last?.isConnected ? last : (last = find(spot.at)));
    first = false;
    if (spot.at.startsWith("pick:") && !onlyLooking) {
      // What is chosen in the same question and is not among the answers goes first.
      for (const other of chosenBeside(found, picks)) {
        await choose(() => other);
        if (stop()) return;
      }
      if (!isChosen(place())) await choose(place);
      if (stop()) return;
      continue;
    }
    present(onlyLooking ? "Watching" : spot.text ? "Typing" : "Pressing");
    await travel(place, pace);
    if (stop()) return;
    if (onlyLooking) continue;
    await press(pace, place);
    // Like an option, this is really pressed. Nothing is stored by it, and without it the next fields are not there.
    if (spot.at.startsWith("open:")) place()?.click();
    else if (spot.text) await type(place, spot.text, pace);
    if (stop()) return;
  }
}
