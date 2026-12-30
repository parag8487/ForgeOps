// SPDX-License-Identifier: Apache-2.0
import type { LineNodeDef } from "./DeployLine";

export interface SentenceProject {
  id: string;
  name: string;
  repo_url?: string | null;
}

export interface PlaceDef {
  id: string;
  name: string;
  pattern: RegExp;
}

export const SUPPORTED_PLACES: readonly PlaceDef[] = [
  { id: "vercel", name: "Vercel", pattern: /\bvercel\b/gi },
  {
    id: "docker",
    name: "Docker",
    pattern: /\b(docker(?: container)?|compose|this pc|my pc|locally)\b/gi,
  },
  { id: "aws", name: "AWS", pattern: /\b(aws|ec2|ecs|app runner|lambda|opentofu|terraform)\b/gi },
  { id: "cloudflare", name: "Cloudflare Pages", pattern: /\bcloudflare(?: pages)?\b/gi },
  { id: "kubernetes", name: "Kubernetes", pattern: /\b(kubernetes|k8s|helm)\b/gi },
  {
    id: "github",
    name: "GitHub",
    pattern: /\b(github|push(?: it)? to|private repo(?:sitory)?|public repo(?:sitory)?)\b/gi,
  },
];

export const PIPELINE_STEPS: readonly LineNodeDef[] = [
  { id: "read", name: "Read" },
  { id: "ask", name: "Ask" },
  { id: "files", name: "Files" },
  { id: "prompt", name: "Prompt" },
  { id: "check", name: "Checks" },
];

export const PLACE_NODES: readonly LineNodeDef[] = SUPPORTED_PLACES.map((p) => ({
  id: p.id,
  name: p.name,
}));
export const PLACE_IDS = SUPPORTED_PLACES.map((p) => p.id);

function normalize(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function similarity(a: string, b: string): number {
  if (!a || !b) return 0;
  const d = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i += 1) {
    let prev = d[0];
    d[0] = i;
    for (let j = 1; j <= b.length; j += 1) {
      const keep = d[j];
      d[j] = Math.min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = keep;
    }
  }
  return 1 - d[b.length] / Math.max(a.length, b.length);
}

function repoSlug(url: string | null | undefined): string {
  if (!url) return "";
  const cleaned = url.replace(/\.git$/, "");
  const parts = cleaned.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? "";
}

export interface UnderstoodSentence {
  project: SentenceProject | null;
  typedProject: string;
  places: string[];
  marks: [number, number][];
}

export function understandSentence(
  text: string,
  projects: readonly SentenceProject[],
): UnderstoodSentence {
  const marks: [number, number][] = [];
  const places: string[] = [];
  let project: SentenceProject | null = null;
  let best = 0;
  let bestSpan: [number, number] | null = null;
  const tokens = [...text.matchAll(/[\w-]+/g)];

  for (const candidate of projects) {
    const names = [candidate.name, repoSlug(candidate.repo_url)].filter(Boolean);
    for (const rawName of names) {
      const flatName = normalize(rawName);
      if (flatName.length < 2) continue;
      for (let len = 1; len <= 4; len += 1) {
        for (let i = 0; i + len <= tokens.length; i += 1) {
          const start = tokens[i].index ?? 0;
          const endToken = tokens[i + len - 1];
          const end = (endToken.index ?? 0) + endToken[0].length;
          const slice = text.slice(start, end);
          const score = similarity(normalize(slice), flatName);
          if (score > 0.74 && score > best) {
            best = score;
            project = candidate;
            bestSpan = [start, end];
          }
        }
      }
    }
  }

  if (bestSpan) marks.push(bestSpan);

  for (const place of SUPPORTED_PLACES) {
    const matches = [...text.matchAll(place.pattern)];
    if (matches.length === 0) continue;
    for (const match of matches) {
      if (match.index !== undefined) {
        marks.push([match.index, match.index + match[0].length]);
      }
    }
    places.push(place.id);
  }

  return {
    project,
    typedProject: bestSpan ? text.slice(bestSpan[0], bestSpan[1]) : "",
    places,
    marks: marks.sort((a, b) => a[0] - b[0]),
  };
}

export function suggestSuffix(
  text: string,
  projects: readonly SentenceProject[],
  matchedProject: SentenceProject | null,
): string {
  if (!/[a-z0-9]$/i.test(text)) return "";
  const skip = /^(to|on|it|my|in|do|an|and|the|put|run|get|deploy)$/i;
  const words = [...projects.map((p) => p.name), ...SUPPORTED_PLACES.map((p) => p.name)];
  const parts = text.split(/\s+/);
  for (const n of [3, 2, 1]) {
    if (parts.length < n) continue;
    const tail = parts.slice(-n).join(" ");
    if (tail.length < 2 || skip.test(tail)) continue;
    const hit = words.find(
      (word) =>
        word.length > tail.length &&
        word.toLowerCase().startsWith(tail.toLowerCase()) &&
        !(matchedProject && word.toLowerCase() === matchedProject.name.toLowerCase()),
    );
    if (hit) return hit.slice(tail.length);
  }
  return "";
}

export function joinList(items: readonly string[]): string {
  if (items.length <= 1) return items[0] ?? "";
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

export function rewriteSentence(
  project: SentenceProject | null,
  placeIds: readonly string[],
): string {
  const runNames = placeIds
    .filter((id) => id !== "github")
    .map((id) => SUPPORTED_PLACES.find((p) => p.id === id)?.name ?? id);
  const who = project ? project.name : "";
  if (placeIds.length === 0) return who ? `Deploy ${who}` : "";
  if (runNames.length === 0) return who ? `Push ${who} to GitHub` : "Push to GitHub";
  const base = `Deploy ${who ? `${who} ` : ""}to ${joinList(runNames)}`;
  return placeIds.includes("github") ? `${base}, and push it to GitHub` : base;
}

/** Asks for more than a deployment of something that is already here: fetching, a folder, a repository of its own. */
const MORE =
  /\b(get|fetch|clone|download|import|create|named|called)\b|https?:\/\/|github\.com|\b[a-z]:\\|(?:^|\s)[~.]?\/\w/i;

/** Words that name nothing. Whatever is left over beside them may be the name of something not known here. */
const PLAIN =
  /^(please|can|could|you|i|we|want|need|would|like|deploy|deploys|run|put|push|send|ship|start|release|publish|bring|it|this|that|my|the|a|an|our|project|app|application|site|website|service|to|on|in|into|at|for|from|with|and|also|then|again|now|online|live|only|both|all|as|of|version|latest|current|production|staging|preview)$/i;

/** Where a sentence goes. A project that is merely selected may never stand in for one that was named. */
export function destinationOf(
  text: string,
  understood: UnderstoodSentence,
  selected: SentenceProject | null,
): { project: SentenceProject | null; engineer: boolean } {
  let rest = "";
  let at = 0;
  for (const [start, end] of understood.marks) {
    if (start >= at) rest += `${text.slice(at, start)} `;
    at = Math.max(at, end);
  }
  rest += text.slice(at);
  const unknown = (rest.match(/[\p{L}\p{N}][\p{L}\p{N}_.-]*/gu) ?? []).some((w) => !PLAIN.test(w));
  const more = MORE.test(text);
  const project = understood.project ?? (unknown || more ? null : selected);
  return { project, engineer: text.trim().length > 0 && (project === null || more) };
}
