// SPDX-License-Identifier: Apache-2.0
"use client";

import type { Understood as What } from "./types";

/** What a deployment was understood to be: the project, and one line that splits to every place it goes to. */
export function Understood({ what }: { what: What }) {
  const name = what.from_github || what.project || (what.folder ? lastOf(what.folder) : "");
  const facts = [
    what.from_github ? "From your GitHub" : name ? "" : "The project that is open",
    what.folder ? `in ${what.folder}` : "",
  ].filter(Boolean);
  return (
    <div data-testid="job-understood" className="fg-heard">
      <p className="fg-heard-from">
        {name ? <strong>{name}</strong> : null}
        {facts.length > 0 ? <span>{facts.join(", ")}</span> : null}
      </p>
      {what.places.length > 0 ? (
        <ul aria-label="It goes to">
          {what.places.map((place) => (
            <li key={place.id}>
              {place.name}
              {place.id === "github" && what.repository ? (
                <span>
                  {what.repository}, {what.visibility}
                </span>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-1 text-ink-2">Where it goes, I work out from your project.</p>
      )}
    </div>
  );
}

const lastOf = (folder: string) =>
  folder
    .replace(/[\\/]+$/, "")
    .split(/[\\/]/)
    .at(-1) ?? folder;
