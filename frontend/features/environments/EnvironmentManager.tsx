// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * §2.1's two frontend deliverables: environment management, and the selector the rest of the dashboard
 * uses.
 */

import { Section } from "@/components/ui/page";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { usePlaces } from "@/features/cloud/useCloud";

/** One environment as `GET /projects/{id}/environments` reports it. */
export type Environment = {
  id: string;
  name: string;
  kind: string;
  k8s_context: string | null;
  requires_approval: boolean;
  position: number;
};

type EnvironmentList = { environments: Environment[] };

type Variable = { key: string; value: string | null; is_secret: boolean };
type VariableList = { variables: Variable[] };

/** The closed set the backend enforces. Mirrored here so the form cannot offer an invalid kind. */
const KINDS = ["development", "test", "staging", "production", "custom"] as const;

/**
 * The environment selector, for every screen that acts on one environment at a time.
 */
export function EnvironmentSelector({
  projectId,
  value,
  onChange,
  label = "Environment",
}: {
  projectId: string;
  value: string | null;
  onChange: (environmentId: string) => void;
  label?: string;
}) {
  const selectId = useId();
  const environments = useQuery<EnvironmentList>({
    queryKey: queryKeys.environments.list(projectId),
    queryFn: () => api.get<EnvironmentList>(`/projects/${projectId}/environments`),
  });

  if (environments.isPending) {
    return (
      <div className="fg-note">
        <p data-testid="environment-selector-loading">Loading environments…</p>
      </div>
    );
  }
  if (environments.isError) {
    return (
      <div className="fg-note is-bad">
        <p role="alert" data-testid="environment-selector-error">
          Environments could not be loaded, so no deployment target can be chosen. This is not the
          same as having none configured — retry, or check the server.
        </p>
      </div>
    );
  }

  const list = environments.data?.environments ?? [];
  if (list.length === 0) {
    return (
      <div className="fg-note">
        <p data-testid="environment-selector-empty">
          This project has no environments yet. Add one below before deploying.
        </p>
      </div>
    );
  }

  return (
    <div>
      <label htmlFor={selectId} className="fg-label">
        {label}
      </label>
      <select
        id={selectId}
        data-testid="environment-selector"
        value={value ?? ""}
        onChange={(event) => onChange(event.target.value)}
        className="fg-field"
      >
        <option value="" disabled>
          Choose an environment
        </option>
        {list.map((environment) => (
          <option key={environment.id} value={environment.id}>
            {environment.name} ({environment.kind}) —{" "}
            {environment.requires_approval ? "needs approval" : "deploys unattended"}
          </option>
        ))}
      </select>
    </div>
  );
}

/** The management screen: the pipeline in order, plus the form that appends to it. */
export function EnvironmentManager({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const nameId = useId();
  const kindId = useId();
  const contextId = useId();

  const [name, setName] = useState("");
  const [kind, setKind] = useState<string>("development");
  const [context, setContext] = useState("");
  const [waiveApproval, setWaiveApproval] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const environments = useQuery<EnvironmentList>({
    queryKey: queryKeys.environments.list(projectId),
    queryFn: () => api.get<EnvironmentList>(`/projects/${projectId}/environments`),
  });
  const places = usePlaces(projectId);
  const placeOf = (id: string) => places.data?.environments.find((one) => one.id === id);

  const create = useMutation({
    mutationFn: () =>
      api.post<Environment>(`/projects/${projectId}/environments`, {
        name,
        kind,
        k8s_context: context.trim() || null,
        requires_approval: waiveApproval ? false : null,
      }),
    onSuccess: async () => {
      setName("");
      setContext("");
      setWaiveApproval(false);
      setProblem(null);
      await queryClient.invalidateQueries({ queryKey: queryKeys.environments.list(projectId) });
    },
    onError: (error: unknown) => setProblem(errorText(error)),
  });

  const remove = useMutation({
    mutationFn: (environmentId: string) =>
      api.delete<{ deleted: string }>(`/projects/${projectId}/environments/${environmentId}`),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.environments.list(projectId) });
    },
    onError: (error: unknown) => setProblem(errorText(error)),
  });

  if (environments.isError) {
    return (
      <section aria-label="Environments" className="border-l-2 border-bad pl-4 text-sm">
        <p role="alert" data-testid="environments-error" className="text-sm text-destructive">
          Environments could not be loaded. Nothing has been changed.
        </p>
      </section>
    );
  }

  const list = environments.data?.environments ?? [];

  return (
    <div>
      <Section
        title="Environments"
        about="Where this project is deployed to, in the order a release goes through them."
        wide
        first
      >
        {environments.isPending ? (
          <div className="border-t border-rule py-4 text-sm text-ink-2">
            <p data-testid="environments-loading">Loading…</p>
          </div>
        ) : list.length === 0 ? (
          <div className="border-t border-rule py-6 text-sm text-ink-2">
            <p data-testid="environments-empty">
              No environments configured yet. The first one you add becomes the start of the
              pipeline.
            </p>
          </div>
        ) : (
          <ol data-testid="environment-list" className="fg-rows">
            {list.map((environment, index) => (
              <li
                key={environment.id}
                data-testid={`environment-${environment.name}`}
                className="fg-row justify-between"
              >
                <div className="flex flex-wrap items-center gap-3">
                  <span className="flex h-6 w-6 items-center justify-center rounded-full bg-muted text-xs font-semibold text-muted-foreground">
                    {index + 1}
                  </span>
                  <strong className="font-semibold">{environment.name}</strong>
                  <Badge variant="outline">{environment.kind}</Badge>
                  <Badge
                    variant={environment.requires_approval ? "warning" : "success"}
                    data-testid={`environment-gate-${environment.name}`}
                  >
                    {environment.requires_approval
                      ? "Deployments here need human approval"
                      : "Deployments here run unattended"}
                  </Badge>
                  {environment.k8s_context ? (
                    <span className="fg-tag">context {environment.k8s_context}</span>
                  ) : null}
                  {placeOf(environment.id)?.account_id ? (
                    <span data-testid={`environment-place-${environment.name}`} className="fg-tag">
                      AWS {placeOf(environment.id)?.region} of{" "}
                      {placeOf(environment.id)?.account_name}
                    </span>
                  ) : null}
                </div>
                <Button
                  type="button"
                  variant="outline"
                  className="text-bad"
                  size="sm"
                  onClick={() => remove.mutate(environment.id)}
                  disabled={remove.isPending}
                  aria-label={`Remove ${environment.name}`}
                >
                  Remove
                </Button>
              </li>
            ))}
          </ol>
        )}
      </Section>

      <Card>
        <CardHeader>
          <CardTitle>Add environment</CardTitle>
          <CardDescription>
            Somewhere else this project should run. It comes last in the order.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              create.mutate();
            }}
          >
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div>
                <label htmlFor={nameId} className="fg-label">
                  Name
                </label>
                <input
                  id={nameId}
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  required
                  maxLength={64}
                  placeholder="e.g. staging"
                  className="fg-field"
                />
              </div>

              <div>
                <label htmlFor={kindId} className="fg-label">
                  Kind
                </label>
                <select
                  id={kindId}
                  value={kind}
                  onChange={(event) => setKind(event.target.value)}
                  className="fg-field"
                >
                  {KINDS.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div>
              <label htmlFor={contextId} className="fg-label">
                Kubernetes context (optional)
              </label>
              <input
                id={contextId}
                value={context}
                onChange={(event) => setContext(event.target.value)}
                placeholder="e.g. cluster-staging"
                className="fg-field font-mono"
              />
            </div>

            <div className="space-y-2 border-t border-rule pt-4">
              <label className="flex items-center gap-2.5 text-sm font-medium cursor-pointer">
                <input
                  type="checkbox"
                  checked={waiveApproval}
                  onChange={(event) => setWaiveApproval(event.target.checked)}
                  className="h-4 w-4 rounded border-input focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                />
                Deploy to this environment without human approval
              </label>
              <p className="text-xs text-muted-foreground leading-relaxed pl-6.5">
                Leaving this unticked is the safe default: every deployment to this environment will
                wait for a human. A production environment cannot waive it at all.
              </p>
            </div>

            <Button
              type="submit"
              disabled={create.isPending || name.trim().length === 0}
              className="px-5 py-2 font-medium"
            >
              {create.isPending ? "Adding…" : "Add environment"}
            </Button>
          </form>

          {problem ? (
            <div role="alert" data-testid="environment-problem" className="fg-note is-bad mt-4">
              {problem}
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}

/** One environment's variables, with secrets reported as present and withheld. */
export function EnvironmentVariables({
  projectId,
  environmentId,
}: {
  projectId: string;
  environmentId: string;
}) {
  const queryClient = useQueryClient();
  const keyId = useId();
  const valueId = useId();
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [isSecret, setIsSecret] = useState(false);

  const variables = useQuery<VariableList>({
    queryKey: queryKeys.environments.variables(environmentId),
    queryFn: () =>
      api.get<VariableList>(`/projects/${projectId}/environments/${environmentId}/variables`),
  });

  const save = useMutation({
    mutationFn: () =>
      api.put(`/projects/${projectId}/environments/${environmentId}/variables`, {
        key,
        value,
        is_secret: isSecret,
      }),
    onSuccess: async () => {
      setKey("");
      setValue("");
      setIsSecret(false);
      await queryClient.invalidateQueries({
        queryKey: queryKeys.environments.variables(environmentId),
      });
    },
  });

  return (
    <div className="space-y-4 border-t border-rule pt-4">
      <h3 className="fg-h3">Environment variables</h3>

      {variables.isPending ? (
        <p className="text-sm text-muted-foreground">Loading variables…</p>
      ) : (variables.data?.variables.length ?? 0) === 0 ? (
        <p data-testid="variables-empty" className="text-sm text-muted-foreground">
          No variables set for this environment.
        </p>
      ) : (
        <ul data-testid="variable-list" className="fg-rows">
          {variables.data?.variables.map((variable) => (
            <li
              key={variable.key}
              data-testid={`variable-${variable.key}`}
              className="flex items-center justify-between p-3 text-sm"
            >
              <span className="font-mono font-medium">{variable.key}</span>
              <span className="font-mono text-muted-foreground">
                {variable.is_secret ? "set, not shown" : variable.value}
              </span>
            </li>
          ))}
        </ul>
      )}

      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor={keyId} className="fg-label">
              Key
            </label>
            <input
              id={keyId}
              value={key}
              onChange={(event) => setKey(event.target.value)}
              required
              className="fg-field"
            />
          </div>
          <div>
            <label htmlFor={valueId} className="fg-label">
              Value
            </label>
            <input
              id={valueId}
              type={isSecret ? "password" : "text"}
              value={value}
              onChange={(event) => setValue(event.target.value)}
              required
              className="fg-field"
            />
          </div>
        </div>
        <label className="flex items-center gap-2 text-xs">
          <input
            type="checkbox"
            checked={isSecret}
            onChange={(event) => setIsSecret(event.target.checked)}
          />
          Store as a secret
        </label>
        <Button type="submit" size="sm" disabled={save.isPending || !key.trim()}>
          Save variable
        </Button>
      </form>
    </div>
  );
}

function errorText(caught: unknown): string {
  if (caught && typeof caught === "object" && "problem" in caught) {
    const problem = (caught as { problem: { detail?: string; title?: string } }).problem;
    return problem.detail || problem.title || "The request was refused";
  }
  return caught instanceof Error ? caught.message : "The request failed";
}
