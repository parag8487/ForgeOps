// SPDX-License-Identifier: Apache-2.0
"use client";

import { Fragment } from "react";
import Link from "next/link";

const PART = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\([^)\s]+\))/g;

/** Code between fences. The last fence is still open while the answer arrives. */
const FENCE = /^```[^\n]*\n([\s\S]*?)(?:\n?^```[ \t]*$|$(?![\s\S]))/gm;

/**
 * The engineer's answer, in the little Markdown it uses: paragraphs, lists, code, bold and links. Built from React
 * elements, so nothing in an answer can become markup. A link is one only when it stays inside ForgeOps.
 */
export function Said({ text }: { text: string }) {
  const plain = text.replaceAll("\r\n", "\n");
  const parts: { code: boolean; text: string }[] = [];
  const prose = (part: string) => {
    for (const block of part.split(/\n{2,}/)) {
      if (block.trim() !== "") parts.push({ code: false, text: block });
    }
  };
  let at = 0;
  for (const match of plain.matchAll(FENCE)) {
    prose(plain.slice(at, match.index));
    parts.push({ code: true, text: match[1] });
    at = match.index + match[0].length;
  }
  prose(plain.slice(at));
  return (
    <div className="space-y-2.5 text-sm leading-relaxed">
      {parts.map((part, index) =>
        part.code ? (
          <pre key={index} className="fg-code">
            {part.text}
          </pre>
        ) : (
          <Block key={index} text={part.text} />
        ),
      )}
    </div>
  );
}

function Block({ text }: { text: string }) {
  const lines = text.trim().split("\n");
  if (lines.every((line) => /^\s*(?:[-*]|\d+[.)])\s+/.test(line))) {
    const items = lines.map((line) => line.replace(/^\s*(?:[-*]|\d+[.)])\s+/, ""));
    const List = /^\s*\d/.test(lines[0]) ? "ol" : "ul";
    return (
      <List className={List === "ol" ? "list-decimal space-y-1 pl-5" : "list-disc space-y-1 pl-5"}>
        {items.map((item, index) => (
          <li key={index}>
            <Inline text={item} />
          </li>
        ))}
      </List>
    );
  }
  return (
    <p className="whitespace-pre-wrap">
      <Inline text={text.trim().replace(/^#{1,6}\s+/, "")} />
    </p>
  );
}

function Inline({ text }: { text: string }) {
  return (
    <>
      {text.split(PART).map((part, index) => {
        if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
          return (
            <code key={index} className="fg-tag">
              {part.slice(1, -1)}
            </code>
          );
        }
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          return <strong key={index}>{part.slice(2, -2)}</strong>;
        }
        const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
        if (link) {
          // A model sometimes writes the slash of a path the long way.
          const href = link[2].replace(/%2F/gi, "/");
          return /^\/(?!\/)/.test(href) ? (
            <Link key={index} href={href} className="font-medium underline underline-offset-4">
              {link[1]}
            </Link>
          ) : (
            <Fragment key={index}>{link[1]}</Fragment>
          );
        }
        return <Fragment key={index}>{part}</Fragment>;
      })}
    </>
  );
}
