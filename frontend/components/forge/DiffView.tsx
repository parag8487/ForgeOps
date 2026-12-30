// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

export interface DiffFile {
  name: string;
  lines: readonly string[];
}

/** Tabbed diff block using the design system's hairline borders and --add / --bad tokens. */
export function DiffView({ files }: { files: readonly DiffFile[] }) {
  const [picked, setPicked] = useState(0);
  if (files.length === 0) return null;
  const active = files[Math.min(picked, files.length - 1)];

  return (
    <div className="fg-diffs">
      {files.length > 1 ? (
        <div className="fg-diff-tabs" role="tablist" aria-label="Changed files">
          {files.map((file, index) => (
            <button
              key={file.name}
              type="button"
              role="tab"
              aria-selected={index === picked}
              onClick={() => setPicked(index)}
            >
              {file.name}
            </button>
          ))}
        </div>
      ) : (
        <div className="border-b border-rule px-4 py-2 font-mono text-xs text-ink-2">
          {active.name}
        </div>
      )}
      <pre className="fg-diff" tabIndex={0}>
        {active.lines.map((line, index) => {
          const cls = line.startsWith("+") ? "p" : line.startsWith("-") ? "m" : undefined;
          return (
            <span key={index} className={cls}>
              {line}
            </span>
          );
        })}
      </pre>
    </div>
  );
}
