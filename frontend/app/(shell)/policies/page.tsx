// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { Button } from "@/components/ui/button";
import { Problem, Switch } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { RuleEditor } from "@/features/policies/RuleEditor";
import type { Rule } from "@/features/policies/types";
import { useCapability } from "@/hooks/use-role";
import { ago } from "@/lib/when";

const PAGE_LIMIT = 100;

/** What may be changed, by whom and when: the rules the organisation wrote itself, and what ForgeOps insists on. */
export default function PoliciesPage() {
  // `null` means that no editor is open, and `{ rule: null }` that a new rule is being written.
  const [editing, setEditing] = useState<{ rule: Rule | null } | null>(null);
  const { allowed: mayWrite, reason } = useCapability("write_rules");
  const rules = useQuery({
    queryKey: queryKeys.policies.list(PAGE_LIMIT),
    queryFn: () => api.get<{ policies: Rule[] }>(`/policies?limit=${PAGE_LIMIT}`),
    retry: false,
  });
  const projects = useQuery({
    queryKey: queryKeys.projects.list(PAGE_LIMIT),
    queryFn: () =>
      api.get<{ projects: { id: string; name: string }[] }>(`/projects?limit=${PAGE_LIMIT}`),
    retry: false,
  });
  const known = projects.data?.projects ?? [];
  const nameOf = (id: string) => known.find((one) => one.id === id)?.name ?? "one project";

  return (
    <div className="max-w-4xl space-y-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-2xl">
          <h1 className="text-2xl font-bold tracking-tight">Policies</h1>
          <p className="mt-1 text-muted-foreground">
            What may be changed, by whom and when. Every change and every deployment is checked
            against these rules before it starts, whoever asks for it and also in automatic mode.
          </p>
        </div>
        {editing === null && mayWrite ? (
          <Button data-testid="new-rule" onClick={() => setEditing({ rule: null })}>
            <Plus /> New rule
          </Button>
        ) : null}
      </div>

      {editing ? (
        <RuleEditor
          // Another rule is another editor. Otherwise the text of one would stay under the name of the other.
          key={editing.rule?.id ?? "new"}
          rule={editing.rule}
          projects={known}
          onDone={() => setEditing(null)}
        />
      ) : null}

      <section className="space-y-3" aria-labelledby="own-rules">
        <h2 id="own-rules" className="text-lg font-semibold">
          Your rules
        </h2>
        {reason ? <p className="text-sm text-muted-foreground">{reason}</p> : null}
        <AsyncState
          isPending={rules.isPending}
          error={rules.error}
          isEmpty={rules.data?.policies.length === 0}
          emptyMessage="You have not written any. Say what a rule should do, in your own words, and the engineer writes it."
          label="policies"
        >
          <ul className="space-y-3" data-testid="rule-list">
            {rules.data?.policies.map((rule) => (
              <RuleCard
                key={rule.id}
                rule={rule}
                where={
                  rule.project_id === null
                    ? "In all projects"
                    : `Only in ${nameOf(rule.project_id)}`
                }
                onEdit={mayWrite ? () => setEditing({ rule }) : undefined}
              />
            ))}
          </ul>
        </AsyncState>
      </section>

      <OwnRules />
    </div>
  );
}

function RuleCard({
  rule,
  where,
  onEdit,
}: {
  rule: Rule;
  where: string;
  /** Absent for somebody who may only read it. */
  onEdit?: () => void;
}) {
  const queryClient = useQueryClient();
  const [removing, setRemoving] = useState(false);
  const settled = () => queryClient.invalidateQueries({ queryKey: queryKeys.policies.all });
  const turn = useMutation({
    mutationFn: (enabled: boolean) => api.patch<Rule>(`/policies/${rule.id}`, { enabled }),
    onSettled: settled,
  });
  const remove = useMutation({
    mutationFn: () => api.delete<void>(`/policies/${rule.id}`),
    onSuccess: settled,
  });
  const values = Object.keys(rule.parameters ?? {}).length > 0;
  return (
    <li
      className="space-y-3 rounded-xl border border-border bg-card p-4"
      data-testid={`rule-${rule.id}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 gap-3">
          <span className="pt-0.5">
            <Switch
              checked={rule.enabled}
              disabled={turn.isPending || !onEdit}
              label={`${rule.name} is in force`}
              onChange={(next) => turn.mutate(next)}
            />
          </span>
          <div className="min-w-0 space-y-1">
            <h3 className="text-sm font-semibold">{rule.name}</h3>
            {rule.description ? (
              <p className="text-sm text-muted-foreground">{rule.description}</p>
            ) : (
              <p className="text-sm text-muted-foreground">
                Nobody has said yet what it does. Its text is below.
              </p>
            )}
            <p className="text-xs text-muted-foreground">
              {where}
              {rule.enabled ? "" : ", switched off"}
              {rule.updated_at ? `, changed ${ago(rule.updated_at)}` : ""}
            </p>
          </div>
        </div>
        {onEdit ? (
          <div className="flex gap-1">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              data-testid={`edit-${rule.id}`}
              onClick={onEdit}
            >
              Change
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              data-testid={`delete-${rule.id}`}
              onClick={() => setRemoving(true)}
            >
              Delete
            </Button>
          </div>
        ) : null}
      </div>
      {turn.error ? <Problem text={problemText(turn.error)} /> : null}
      {removing ? (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm">
          <span className="min-w-0 flex-1">
            Delete it? What it stops now is possible again. That it was there stays in the audit
            log.
          </span>
          <Button
            type="button"
            size="sm"
            variant="destructive"
            data-testid="confirm-delete"
            disabled={remove.isPending}
            onClick={() => remove.mutate()}
          >
            {remove.isPending ? "Deleting…" : "Delete"}
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setRemoving(false)}>
            Keep it
          </Button>
        </div>
      ) : null}
      {remove.error ? <Problem text={problemText(remove.error)} /> : null}
      {rule.rego_rules.trim() ? (
        <details open={!rule.description}>
          <summary className="cursor-pointer text-xs text-muted-foreground">
            The rule itself, in Rego
          </summary>
          <pre className="mt-2 max-h-56 overflow-auto rounded-lg bg-muted p-3 text-xs">
            <code>{rule.rego_rules}</code>
          </pre>
        </details>
      ) : null}
      {values ? (
        <p className="text-xs text-muted-foreground">
          It gives ForgeOps&apos; own rules these values:{" "}
          <code className="break-words">{JSON.stringify(rule.parameters)}</code>
        </p>
      ) : null}
    </li>
  );
}

/** What holds everywhere, whatever anybody writes. */
function OwnRules() {
  const publish = useMutation({
    mutationFn: () => api.post<{ digest: string }>("/policies/publish"),
  });
  return (
    <section className="space-y-3" aria-labelledby="forgeops-rules">
      <h2 id="forgeops-rules" className="text-lg font-semibold">
        What ForgeOps insists on
      </h2>
      <p className="text-sm text-muted-foreground">None of your rules can loosen these.</p>
      <ul className="list-disc space-y-1.5 pl-5 text-sm">
        <li>An environment that asks for a confirmation always gets one.</li>
        <li>
          Files are written into your project only after a yes. Starting an automatic run is that
          yes for the files of its plan, and for no others.
        </li>
        <li>A change that deletes many files at once is stopped, however it was asked for.</li>
        <li>
          Infrastructure is created only after somebody has seen what it is and what it costs.
        </li>
        <li>Your agent checks every command against these a second time, on your own computer.</li>
      </ul>
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">
          You run ForgeOps yourself and changed the files of its own rules?
        </summary>
        <div className="mt-3 space-y-3 rounded-lg border border-border p-3">
          <p className="text-muted-foreground">
            They are in <code>policies/agent</code>. ForgeOps gives them to your agents when it
            starts. To do that now, publish them. An agent takes them when it connects the next
            time, and until then nothing is sent to it.
          </p>
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="publish-bundle"
            disabled={publish.isPending}
            onClick={() => publish.mutate()}
          >
            {publish.isPending ? "Publishing…" : "Publish them now"}
          </Button>
          {publish.data ? (
            <p role="status" data-testid="publish-result">
              Published as <code className="break-all">{publish.data.digest}</code>.
            </p>
          ) : null}
          {publish.error ? <Problem text={problemText(publish.error)} /> : null}
        </div>
      </details>
    </section>
  );
}
