// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { EngineerSays, Problem, Section, Switch } from "./parts";
import type { Plan, PlannedFile } from "./types";

export interface FileDecision {
  files: { path: string; include: boolean; details: Record<string, boolean>; note: string }[];
  add: { path: string; purpose: string }[];
}

function isOn(detail: PlannedFile["details"][number]): boolean {
  return detail.on ?? detail.recommended;
}

/** Which files, and what goes into each. Everything that is optional is a switch, and nothing is written that is off. */
export function FilesStep({
  plan,
  open,
  saving,
  problem,
  onDecide,
  onReopen,
}: {
  plan: Plan;
  open: boolean;
  saving: boolean;
  problem: string | null;
  onDecide: (decision: FileDecision) => void;
  onReopen: () => void;
}) {
  const [files, setFiles] = useState<PlannedFile[]>(plan.files);
  const [added, setAdded] = useState<{ path: string; purpose: string }[]>([]);
  const [path, setPath] = useState("");
  const [purpose, setPurpose] = useState("");
  const kept = plan.files.filter((f) => f.include);

  const change = (target: string, next: (file: PlannedFile) => PlannedFile) =>
    setFiles((current) => current.map((f) => (f.path === target ? next(f) : f)));

  const switchedOff = files.filter((f) => !f.include);
  const decide = () =>
    onDecide({
      files: files.map((f) => ({
        path: f.path,
        include: f.include,
        details: Object.fromEntries(f.details.map((d) => [d.id, isOn(d)])),
        note: f.note,
      })),
      add: added,
    });

  return (
    <Section
      number={3}
      title="Which files, and what goes into them?"
      state={open ? "open" : "done"}
      onChange={onReopen}
      summary={
        kept.length === 0 ? (
          "No file is needed. What is there already does the job."
        ) : (
          <span className="font-mono text-xs">{kept.map((f) => f.path).join("  ")}</span>
        )
      }
    >
      <EngineerSays>
        <p>
          {files.length === 0
            ? "Your project already has everything this needs, so I would not write any file."
            : `This is what your answers need: ${files.length} ${files.length === 1 ? "file" : "files"}. Switch off what you do not want, in a file or as a whole.`}
        </p>
      </EngineerSays>

      <ul className="space-y-3">
        {files.map((file) => (
          <li key={file.path}>
            <FileCard file={file} onChange={(next) => change(file.path, next)} />
          </li>
        ))}
        {added.map((file) => (
          <li
            key={file.path}
            className="flex items-center justify-between gap-3 rounded-lg border border-dashed border-border p-4 text-sm"
          >
            <span className="min-w-0">
              <code className="font-medium">{file.path}</code>
              <span className="block text-muted-foreground">{file.purpose}</span>
            </span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setAdded((current) => current.filter((f) => f.path !== file.path))}
            >
              Remove
            </Button>
          </li>
        ))}
      </ul>

      <details className="rounded-lg border border-border/70">
        <summary className="cursor-pointer px-4 py-3 text-sm font-medium">Add another file</summary>
        <form
          className="space-y-3 px-4 pb-4"
          onSubmit={(event) => {
            event.preventDefault();
            setAdded((current) => [
              ...current.filter((f) => f.path !== path.trim()),
              { path: path.trim(), purpose: purpose.trim() },
            ]);
            setPath("");
            setPurpose("");
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              aria-label="Path of the file"
              required
              maxLength={400}
              value={path}
              placeholder="path/in/the/project"
              onChange={(event) => setPath(event.target.value)}
            />
            <Input
              aria-label="What it is for"
              required
              minLength={3}
              maxLength={500}
              value={purpose}
              placeholder="What it should do"
              onChange={(event) => setPurpose(event.target.value)}
            />
          </div>
          <Button type="submit" variant="outline" size="sm">
            Add it
          </Button>
        </form>
      </details>

      {plan.left_out.length > 0 ? (
        <div className="space-y-2">
          <h3 className="text-sm font-semibold">What I left out, and why</h3>
          <ul className="space-y-1.5 text-sm">
            {plan.left_out.map((item) => (
              <li key={item.what}>
                <span className="font-medium">{item.what}.</span>{" "}
                <span className="text-muted-foreground">{item.because}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <Delivery plan={plan} off={new Set(switchedOff.map((f) => f.path))} />

      {problem ? <Problem text={problem} /> : null}
      <div className="border-t border-border pt-5">
        <Button data-testid="files-done" disabled={saving} onClick={decide}>
          {files.some((f) => f.include) || added.length > 0
            ? "These files are right"
            : "Go on without writing a file"}
        </Button>
      </div>
    </Section>
  );
}

function FileCard({
  file,
  onChange,
}: {
  file: PlannedFile;
  onChange: (next: (file: PlannedFile) => PlannedFile) => void;
}) {
  return (
    <article
      data-testid={`file-${file.path}`}
      className={cn(
        "space-y-3 rounded-lg border p-4 transition-opacity",
        file.include ? "border-border" : "border-dashed border-border opacity-60",
      )}
    >
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="break-all font-mono text-sm font-semibold">{file.path}</h3>
            <Badge variant="outline">{file.action === "replace" ? "changes yours" : "new"}</Badge>
            {file.kind === "application" ? (
              <Badge variant="warning">your application&apos;s own code</Badge>
            ) : null}
            {file.fixes.length > 0 ? (
              <Badge variant="success">
                fixes {file.fixes.length} {file.fixes.length === 1 ? "finding" : "findings"}
              </Badge>
            ) : null}
          </div>
          <p className="text-sm">{file.purpose}</p>
          {file.because ? <p className="text-sm text-muted-foreground">{file.because}</p> : null}
        </div>
        <Switch
          checked={file.include}
          label={`Write ${file.path}`}
          onChange={(include) => onChange((f) => ({ ...f, include }))}
        />
      </div>
      {file.needed && !file.include ? (
        <p className="text-sm text-amber-700 dark:text-amber-400">
          The deployment cannot work without this file.
        </p>
      ) : null}
      {file.include ? (
        <>
          {file.details.length > 0 ? (
            <ul className="space-y-2.5 border-t border-border/70 pt-3">
              {file.details.map((detail) => (
                <li key={detail.id} className="flex items-start justify-between gap-4 text-sm">
                  <span className="min-w-0">
                    <span className="font-medium">{detail.label}</span>
                    {detail.recommended ? null : (
                      <span className="text-muted-foreground"> (I would leave it out)</span>
                    )}
                    {detail.why ? (
                      <span className="block text-muted-foreground">{detail.why}</span>
                    ) : null}
                  </span>
                  <Switch
                    checked={isOn(detail)}
                    label={`${detail.label} in ${file.path}`}
                    onChange={(on) =>
                      onChange((f) => ({
                        ...f,
                        details: f.details.map((d) => (d.id === detail.id ? { ...d, on } : d)),
                      }))
                    }
                  />
                </li>
              ))}
            </ul>
          ) : null}
          <Input
            aria-label={`Anything else for ${file.path}`}
            value={file.note}
            maxLength={1000}
            placeholder="Anything else you want in this file?"
            onChange={(event) => onChange((f) => ({ ...f, note: event.target.value }))}
          />
        </>
      ) : null}
    </article>
  );
}

/** How it will be delivered, with a step that lost a file marked before anybody relies on it. */
function Delivery({ plan, off }: { plan: Plan; off: ReadonlySet<string> }) {
  if (plan.delivery.length === 0) return null;
  return (
    <div className="space-y-2">
      <h3 className="text-sm font-semibold">How it will be delivered</h3>
      <ol className="space-y-2 text-sm">
        {plan.delivery.map((step, index) => {
          const lost = step.files.filter((f) => off.has(f));
          return (
            <li key={`${index}-${step.title}`} className="flex gap-3">
              <span className="w-5 shrink-0 text-right text-muted-foreground">{index + 1}.</span>
              <span className="min-w-0">
                <span className="font-medium">{step.title}</span>
                {step.what_happens ? (
                  <span className="block text-muted-foreground">{step.what_happens}</span>
                ) : null}
                {lost.length > 0 ? (
                  <span className="block text-amber-700 dark:text-amber-400">
                    Cannot run while {lost.join(", ")} is off.
                  </span>
                ) : null}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
