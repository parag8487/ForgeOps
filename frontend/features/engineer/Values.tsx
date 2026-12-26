// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { Environment } from "@/features/environments/EnvironmentManager";
import { Problem } from "./parts";
import type { Plan } from "./types";
import { problemText } from "./useEngineerStream";

/** How the vault names each kind of environment. */
const VAULT: Record<string, string> = {
  development: "dev",
  test: "test",
  staging: "staging",
  production: "prod",
};

export function useEnvironments(projectId: string) {
  return useQuery({
    queryKey: queryKeys.environments.list(projectId),
    queryFn: () => api.get<{ environments: Environment[] }>(`/projects/${projectId}/environments`),
  });
}

/** Where it goes. A project without an environment gets one here instead of a dead end. */
export function EnvironmentChoice({
  projectId,
  value,
  onChange,
}: {
  projectId: string;
  value: string;
  onChange: (id: string) => void;
}) {
  const queryClient = useQueryClient();
  const environments = useEnvironments(projectId);
  const list = environments.data?.environments;
  const create = useMutation({
    mutationFn: (kind: string) =>
      api.post<Environment>(`/projects/${projectId}/environments`, {
        name: kind,
        kind,
        requires_approval: kind === "production",
      }),
    onSuccess: async (made) => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.environments.list(projectId) });
      onChange(made.id);
    },
  });
  useEffect(() => {
    if (value === "" && list && list.length > 0) onChange(list[0].id);
  }, [value, list, onChange]);

  if (environments.error) return <Problem text={problemText(environments.error)} />;
  if (!list) return null;
  if (list.length === 0) {
    return (
      <div className="space-y-2" data-testid="first-environment">
        <p className="text-sm font-medium">What is this deployment?</p>
        <div className="flex flex-wrap gap-2">
          {[
            ["development", "A try, on my own"],
            ["staging", "A test for others"],
            ["production", "The real thing"],
          ].map(([kind, label]) => (
            <Button
              key={kind}
              variant="outline"
              disabled={create.isPending}
              onClick={() => create.mutate(kind)}
            >
              {label} ({kind})
            </Button>
          ))}
        </div>
        {create.error ? <Problem text={problemText(create.error)} /> : null}
      </div>
    );
  }
  return (
    <label className="block max-w-md space-y-1.5 text-sm">
      <span className="font-medium">Environment</span>
      <select
        data-testid="deploy-environment"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {list.map((environment) => (
          <option key={environment.id} value={environment.id}>
            {environment.name}
            {environment.requires_approval ? " (asks for a confirmation)" : ""}
          </option>
        ))}
      </select>
    </label>
  );
}

/** Which of the values a deployment needs are stored for an environment already, and which are still open. */
export function useValues(
  projectId: string,
  environment: Environment | undefined,
  names: readonly string[],
) {
  const [elsewhere, setElsewhere] = useState(false);
  const stored = useQuery({
    queryKey: queryKeys.environments.variables(environment?.id ?? ""),
    queryFn: () =>
      api.get<{ variables: { key: string }[] }>(
        `/projects/${projectId}/environments/${environment?.id}/variables`,
      ),
    enabled: environment !== undefined && names.length > 0,
  });
  const vault = useQuery({
    queryKey: queryKeys.secrets.list(projectId),
    queryFn: () =>
      api.get<{ key: string; environment: string }[]>(`/secrets?project_id=${projectId}`),
    enabled: names.length > 0,
    retry: false,
  });
  const known = new Set([
    ...(stored.data?.variables ?? []).map((v) => v.key),
    ...(vault.data ?? [])
      .filter((s) => environment && s.environment === (VAULT[environment.kind] ?? environment.name))
      .map((s) => s.key),
  ]);
  const looked = environment !== undefined && !stored.isPending;
  const open = looked ? names.filter((name) => !known.has(name)) : [];
  return {
    names,
    looked,
    open,
    elsewhere,
    setElsewhere,
    /** Whether a step that needs these could only fail now. The agent looks into the `.env` file itself. */
    lacks: (needed: readonly string[]) =>
      needed.length > 0 && (!looked || (!elsewhere && needed.some((name) => open.includes(name)))),
  };
}

export type Values = ReturnType<typeof useValues>;

/** A value that nobody was given: it only has to be long, random and secret. */
const ONLY_RANDOM =
  /SECRET|PASSW(?:OR)?D|SALT|PEPPER|SIGNING|ENCRYPTION|SESSION|JWT|(?:^|_)APP_KEY$/i;
/** The same words in the name of something another company or a database handed out. */
const GIVEN_OUT =
  /URL|URI|DSN|CLIENT|WEBHOOK|OAUTH|OIDC|TOKEN|API|ACCESS|STRIPE|PAYPAL|AWS|AZURE|GOOGLE|GCP|GITHUB|GITLAB|SMTP|MAIL|TWILIO|SENDGRID|SENTRY|SLACK|OPENAI|ANTHROPIC|GEMINI|SUPABASE|FIREBASE/i;

const canBeMadeUp = (name: string) => ONLY_RANDOM.test(name) && !GIVEN_OUT.test(name);

/** 256 random bits in letters that need no escaping, neither in an address nor in a file. */
function madeUp(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}

/**
 * The values only the user has. Asked for before the deployment and not after it failed for want of one. They are sealed
 * on the server, and leave it only inside the signed command that needs them.
 */
export function ValuesNeeded({
  projectId,
  planId,
  environment,
  values: { names, looked, open, elsewhere, setElsewhere },
  onPlan,
}: {
  projectId: string;
  planId: string;
  environment: Environment | undefined;
  values: Values;
  onPlan: (plan: Plan) => void;
}) {
  const queryClient = useQueryClient();
  const [typed, setTyped] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: async () => {
      for (const [key, value] of Object.entries(typed)) {
        if (value === "") continue;
        await api.put(`/projects/${projectId}/environments/${environment?.id}/variables`, {
          key,
          value,
          is_secret: true,
        });
      }
    },
    onSuccess: () => setTyped({}),
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.environments.all }),
  });

  const without = useMutation({
    mutationFn: (name: string) => api.put<Plan>(`/plans/${planId}/values`, { not_needed: [name] }),
    onSuccess: (next) => onPlan(next),
  });

  if (!environment || names.length === 0 || !looked) return null;
  if (open.length === 0) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <KeyRound className="size-4" /> {names.join(", ")} {names.length === 1 ? "is" : "are"}{" "}
        stored for {environment.name}.
      </p>
    );
  }
  return (
    <div className="space-y-3 rounded-lg border border-border p-4" data-testid="values-needed">
      <div>
        <h3 className="flex items-center gap-2 text-sm font-semibold">
          <KeyRound className="size-4" />{" "}
          {open.every(canBeMadeUp) ? "Values it needs" : "Values only you have"}
        </h3>
        <p className="mt-1 text-sm text-muted-foreground">
          {open.length === 1
            ? "It does not start without this one. It is sealed here, and nobody can read it back."
            : "It does not start without these. They are sealed here, and nobody can read them back."}
          {open.some(canBeMadeUp)
            ? " One that only has to be random I can make up, unless it is in use somewhere already."
            : ""}
        </p>
      </div>
      {elsewhere ? (
        <p className="text-sm text-muted-foreground">
          Good. The agent takes {open.join(", ")} from the <code>.env</code> file in your project,
          and says so if one is missing.{" "}
          <button
            type="button"
            className="underline underline-offset-4"
            onClick={() => setElsewhere(false)}
          >
            Type them here instead
          </button>
        </p>
      ) : (
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate();
          }}
        >
          {open.map((name) => (
            <div key={name} className="space-y-1 text-sm">
              <div className="flex items-baseline justify-between gap-3">
                <label htmlFor={`value-${name}`}>
                  <code className="text-xs font-semibold">{name}</code>
                </label>
                <span className="flex gap-3">
                  {canBeMadeUp(name) ? (
                    <button
                      type="button"
                      aria-label={`Make up ${name}`}
                      onClick={() => setTyped((now) => ({ ...now, [name]: madeUp() }))}
                      className="text-xs underline underline-offset-4"
                    >
                      {typed[name] ? "Make up another" : "Make one up"}
                    </button>
                  ) : null}
                  <button
                    type="button"
                    aria-label={`It starts without ${name}`}
                    disabled={without.isPending}
                    onClick={() => without.mutate(name)}
                    className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
                  >
                    It starts without this
                  </button>
                </span>
              </div>
              <Input
                id={`value-${name}`}
                type="password"
                autoComplete="off"
                value={typed[name] ?? ""}
                onChange={(event) => setTyped((now) => ({ ...now, [name]: event.target.value }))}
              />
            </div>
          ))}
          {save.error || without.error ? (
            <Problem text={problemText(save.error ?? without.error)} />
          ) : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="submit"
              size="sm"
              data-testid="save-values"
              disabled={save.isPending || !Object.values(typed).some(Boolean)}
            >
              {save.isPending ? "Sealing…" : `Store for ${environment.name}`}
            </Button>
            <button
              type="button"
              className="text-xs text-muted-foreground underline underline-offset-4"
              onClick={() => setElsewhere(true)}
            >
              They are in my project&apos;s .env file
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
