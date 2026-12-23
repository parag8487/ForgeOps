// SPDX-License-Identifier: Apache-2.0
"use client";

import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { EngineerSays, Problem, Thinking } from "@/features/engineer/parts";
import { problemText, useEngineerStream } from "@/features/engineer/useEngineerStream";
import { onDay } from "@/lib/when";
import { cn } from "@/lib/utils";
import { ANSWERS, type Change, type Example, type Rule, type WrittenRule } from "./types";

const FIELD =
  "h-9 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** Only what was asked travels, without what was answered to it. */
const asked = ({ operation, environment, now, files, role }: Example) => ({
  operation,
  environment: environment || null,
  now,
  files,
  role,
});

/**
 * A rule from what it should do. The engineer writes it and shows what it answers in a few situations; the user asks about
 * others, and keeps it when it does what they meant. Whoever knows Rego can write it, or change it, themselves.
 */
export function RuleEditor({
  rule,
  projects,
  onDone,
}: {
  /** Null for a new one. */
  rule: Rule | null;
  projects: { id: string; name: string }[];
  onDone: () => void;
}) {
  const stream = useEngineerStream();
  const queryClient = useQueryClient();
  const [wish, setWish] = useState("");
  const [name, setName] = useState(rule?.name ?? "");
  const [says, setSays] = useState(rule?.description ?? "");
  const [rego, setRego] = useState(rule?.rego_rules ?? "");
  const [cannot, setCannot] = useState("");
  const [project, setProject] = useState(rule?.project_id ?? "");
  const [examples, setExamples] = useState<Example[]>([]);
  /** The text the answers on the page belong to. */
  const [answered, setAnswered] = useState("");
  const written = rego.trim() !== "";
  const stale = examples.length > 0 && answered !== rego;

  const write = async () => {
    const done = await stream.run("/engineer/rule", {
      wish: wish.trim(),
      current: rego,
      project_id: project || null,
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    });
    if (!done) return;
    const made = done.rule as WrittenRule;
    setCannot(made.cannot);
    if (!made.possible) return;
    setName((current) => current || made.name);
    setSays(made.says);
    setRego(made.rego);
    setExamples(made.examples);
    setAnswered(made.rego);
    setWish("");
  };

  const ask = useMutation({
    mutationFn: async (about: Example[]) => {
      const result = await api.post<{ answers: Pick<Example, "decision" | "reason">[] }>(
        "/policies/try",
        { rego_rules: rego, examples: about.map(asked) },
      );
      return about.map((one, index) => ({ ...one, ...result.answers[index] }));
    },
    onSuccess: (answers) => {
      setExamples(answers);
      setAnswered(rego);
    },
  });

  const keep = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: says.trim(), rego_rules: rego };
      return rule === null
        ? api.post<Rule>(`/policies${project ? `?project_id=${project}` : ""}`, body)
        : api.patch<Rule>(`/policies/${rule.id}`, body);
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.policies.all });
      onDone();
    },
  });

  return (
    <section
      aria-label={rule === null ? "A new rule" : `Change ${rule.name}`}
      data-testid="rule-editor"
      className="space-y-6 rounded-xl border border-border bg-card p-5 shadow-sm"
    >
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          void write();
        }}
      >
        <label className="block space-y-1.5 text-sm">
          <span className="font-medium">
            {written ? "What should be different about it?" : "What should the rule do?"}
          </span>
          <Textarea
            data-testid="rule-wish"
            rows={2}
            value={wish}
            placeholder="Nothing goes to production on Friday afternoons. Two people have to agree before a database is deleted. Only administrators change files in infra."
            onChange={(event) => setWish(event.target.value)}
          />
        </label>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="submit"
            size="sm"
            data-testid="write-rule"
            disabled={stream.running || wish.trim().length < 3}
          >
            {written ? "Change it" : "Write the rule"}
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={onDone}>
            Cancel
          </Button>
        </div>
      </form>

      <Thinking stream={stream} idle="Thinking about the rule" />
      {cannot && !stream.running ? (
        <EngineerSays tone="warning">
          <p data-testid="rule-cannot">{cannot}</p>
        </EngineerSays>
      ) : null}

      {written && !stream.running ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block space-y-1.5 text-sm">
              <span className="font-medium">Name</span>
              <Input
                data-testid="rule-name"
                value={name}
                maxLength={200}
                onChange={(event) => setName(event.target.value)}
              />
            </label>
            <label className="block space-y-1.5 text-sm">
              <span className="font-medium">Where it holds</span>
              <select
                data-testid="rule-project"
                value={project}
                disabled={rule !== null}
                onChange={(event) => setProject(event.target.value)}
                className={FIELD}
              >
                <option value="">In all projects</option>
                {projects.map((one) => (
                  <option key={one.id} value={one.id}>
                    Only in {one.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label className="block space-y-1.5 text-sm">
            <span className="font-medium">What it does</span>
            <Textarea
              data-testid="rule-says"
              rows={2}
              maxLength={2000}
              value={says}
              onChange={(event) => setSays(event.target.value)}
            />
          </label>

          <Situations
            examples={examples}
            stale={stale}
            busy={ask.isPending}
            onAsk={(about) => ask.mutate(about)}
          />
          {ask.error ? <Problem text={problemText(ask.error)} /> : null}

          <RuleText value={rego} onChange={setRego} />
          {keep.error ? <Problem text={problemText(keep.error)} /> : null}
          <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
            <Button
              type="button"
              data-testid="keep-rule"
              disabled={keep.isPending || name.trim() === ""}
              onClick={() => keep.mutate()}
            >
              {keep.isPending ? "Checking it…" : rule === null ? "Put it in force" : "Save"}
            </Button>
            <span className="text-xs text-muted-foreground">
              {rule?.enabled === false
                ? "It is switched off. Saving does not switch it on."
                : "It counts from that moment on, for every change and every deployment."}
            </span>
          </div>
        </>
      ) : !stream.running ? (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">Write it in Rego</summary>
          <div className="mt-3">
            <RuleText value={rego} onChange={setRego} open />
          </div>
        </details>
      ) : null}
    </section>
  );
}

function RuleText({
  value,
  onChange,
  open = false,
}: {
  value: string;
  onChange: (next: string) => void;
  open?: boolean;
}) {
  const field = (
    <Textarea
      aria-label="The rule in Rego"
      data-testid="rule-rego"
      rows={12}
      value={value}
      spellCheck={false}
      // An editor that puts a capital where it thinks a sentence begins writes Rego that does not compile.
      autoCapitalize="off"
      autoCorrect="off"
      autoComplete="off"
      className="font-mono text-xs"
      onChange={(event) => onChange(event.target.value)}
    />
  );
  const help = (
    <p className="text-xs text-muted-foreground">
      It answers <code>decision</code> with <code>allow</code>, <code>deny</code>,{" "}
      <code>require_approval</code> or <code>require_second_person</code>, for everything it is
      asked. It sees only <code>input</code>. It is checked before it is kept.
    </p>
  );
  if (open) {
    return (
      <div className="space-y-2">
        {field}
        {help}
      </div>
    );
  }
  return (
    <details data-testid="rule-text">
      <summary className="cursor-pointer text-sm text-muted-foreground">
        The rule itself, in Rego
      </summary>
      <div className="mt-3 space-y-2">
        {field}
        {help}
      </div>
    </details>
  );
}

/** What the rule answers, situation by situation. The answers come from the engine that will decide. */
function Situations({
  examples,
  stale,
  busy,
  onAsk,
}: {
  examples: Example[];
  stale: boolean;
  busy: boolean;
  onAsk: (about: Example[]) => void;
}) {
  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-sm font-medium">What it answers</h3>
        <p className="text-xs text-muted-foreground">
          Not what it is meant to answer: the rule was asked, by the same engine that decides.
        </p>
      </div>
      {stale ? (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span>The rule has changed since.</span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="try-again"
            disabled={busy}
            onClick={() => onAsk(examples)}
          >
            Ask it again
          </Button>
        </div>
      ) : null}
      {examples.length > 0 ? (
        <ul className={cn("space-y-2", stale && "opacity-50")} data-testid="rule-examples">
          {examples.map((one, index) => {
            const answer = ANSWERS[one.decision ?? "none"] ?? ANSWERS.none;
            const meant = one.expected && one.expected !== one.decision ? one.expected : null;
            return (
              <li
                key={`${index}-${one.says}`}
                className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm"
              >
                <span
                  className={cn(
                    "shrink-0 rounded-full border px-2.5 py-0.5 text-xs font-medium",
                    answer.tone,
                  )}
                >
                  {answer.label}
                </span>
                <span className="min-w-0">
                  {one.says}
                  {one.reason && one.decision !== "allow" ? (
                    <span className="text-muted-foreground"> “{one.reason}”</span>
                  ) : null}
                  {meant && !stale ? (
                    <span className="text-amber-700 dark:text-amber-400">
                      {" "}
                      It was meant to be: {ANSWERS[meant]?.label.toLowerCase()}.
                    </span>
                  ) : null}
                </span>
              </li>
            );
          })}
        </ul>
      ) : null}
      <AskAbout busy={busy} onAsk={(one) => onAsk([...examples, one])} />
    </div>
  );
}

/** Now, as an input for a moment wants it. */
function clock(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** One more situation, of the user's own. */
function AskAbout({ busy, onAsk }: { busy: boolean; onAsk: (one: Example) => void }) {
  const id = useId();
  const changes = useQuery({
    queryKey: queryKeys.policies.changes(),
    queryFn: () => api.get<Change[]>("/policies/changes"),
    staleTime: Infinity,
  });
  const [operation, setOperation] = useState("deployment.apply_manifests");
  const [environment, setEnvironment] = useState("");
  const [when, setWhen] = useState(clock);
  const [path, setPath] = useState("");
  const [role, setRole] = useState<Example["role"]>("developer");
  const what = changes.data?.find((one) => one.operation === operation)?.what ?? operation;
  const files = operation.startsWith("changeset.");
  return (
    <details>
      <summary className="cursor-pointer text-sm text-muted-foreground">
        And what does it say when…
      </summary>
      <div className="mt-3 grid gap-3 rounded-lg border border-border p-3 text-sm sm:grid-cols-2">
        <label className="space-y-1 sm:col-span-2" htmlFor={`${id}-what`}>
          <span className="text-xs text-muted-foreground">What happens</span>
          <select
            id={`${id}-what`}
            data-testid="trial-what"
            className={FIELD}
            value={operation}
            onChange={(event) => setOperation(event.target.value)}
          >
            {(changes.data ?? [{ operation, what }]).map((one) => (
              <option key={one.operation} value={one.operation}>
                {one.what}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-xs text-muted-foreground">In the environment</span>
          <Input
            data-testid="trial-environment"
            value={environment}
            placeholder="production"
            onChange={(event) => setEnvironment(event.target.value)}
          />
        </label>
        <label className="space-y-1">
          <span className="text-xs text-muted-foreground">At this moment</span>
          <Input
            type="datetime-local"
            data-testid="trial-when"
            value={when}
            onChange={(event) => setWhen(event.target.value)}
          />
        </label>
        {files ? (
          <label className="space-y-1">
            <span className="text-xs text-muted-foreground">The file</span>
            <Input
              data-testid="trial-file"
              value={path}
              placeholder="infra/main.tf"
              onChange={(event) => setPath(event.target.value)}
            />
          </label>
        ) : null}
        <label className="space-y-1">
          <span className="text-xs text-muted-foreground">Asked for by</span>
          <select
            className={FIELD}
            value={role}
            onChange={(event) => setRole(event.target.value as Example["role"])}
          >
            <option value="developer">a developer</option>
            <option value="admin">an administrator</option>
          </select>
        </label>
        <div className="sm:col-span-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="trial-rule"
            disabled={busy || !when}
            onClick={() => {
              const moment = new Date(when);
              const about = [
                what,
                environment && `in ${environment}`,
                files && path && `(${path})`,
                `on ${moment.toLocaleDateString(undefined, { weekday: "long" })}, ${onDay(moment.toISOString())}`,
              ];
              onAsk({
                says: about.filter(Boolean).join(" "),
                operation,
                environment: environment.trim(),
                now: moment.toISOString(),
                files: files && path ? [{ path: path.trim(), action: "update" }] : [],
                role,
              });
            }}
          >
            {busy ? "Asking…" : "Ask the rule"}
          </Button>
        </div>
      </div>
    </details>
  );
}
