// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { Problem, Switch } from "./parts";
import { problemText } from "./useEngineerStream";

interface Remembrance {
  id: string;
  statement: string;
  source: "stated" | "reflected";
  evidence_count: number;
  active: boolean;
}

/** Tells the engineer to keep something in mind for a project, from now on. */
export function useRemember(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (statement: string) =>
      api.post(`/projects/${projectId}/learning/preferences`, { scope: "general", statement }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.remembered(projectId) }),
  });
}

/**
 * What the engineer keeps in mind about a project. It is part of everything it thinks about this project, so the user
 * can see it, add to it, and take back what is wrong.
 */
export function Remembered({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");
  const list = useQuery({
    queryKey: queryKeys.remembered(projectId),
    queryFn: () =>
      api.get<{ preferences: Remembrance[] }>(`/projects/${projectId}/learning/preferences`),
  });
  const remember = useRemember(projectId);
  const settle = {
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.remembered(projectId) }),
  };
  const change = useMutation({
    mutationFn: (to: { id: string; active: boolean }) =>
      api.patch(`/learning/preferences/${to.id}`, { active: to.active }),
    ...settle,
  });
  const forget = useMutation({
    mutationFn: (id: string) => api.delete(`/learning/preferences/${id}`),
    ...settle,
  });
  const problem = remember.error ?? change.error ?? forget.error ?? list.error;
  const known = list.data?.preferences ?? [];
  const used = known.filter((one) => one.active).length;

  return (
    <details className="rounded-xl border border-border bg-card" data-testid="remembered">
      <summary className="cursor-pointer px-5 py-3 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        What I remember about this project
        {list.data ? (
          <span className="ml-2 font-normal text-muted-foreground">
            {used === 0 ? "nothing yet" : used}
          </span>
        ) : null}
      </summary>
      <div className="space-y-4 px-5 pb-5">
        <p className="text-sm text-muted-foreground">
          I keep to this in every plan and every file, until you take it back. What you decided in
          your last plan I remember by myself.
        </p>
        {known.length > 0 ? (
          <ul className="divide-y divide-border rounded-lg border border-border">
            {known.map((one) => (
              <li key={one.id} className="flex items-start gap-3 px-3 py-2.5 text-sm">
                <Switch
                  checked={one.active}
                  onChange={(active) => change.mutate({ id: one.id, active })}
                  label={`Keep to: ${one.statement}`}
                />
                <div className="min-w-0 flex-1">
                  <p className={cn("break-words", !one.active && "text-muted-foreground")}>
                    {one.statement}
                  </p>
                  {one.source === "reflected" ? (
                    <p className="text-xs text-muted-foreground">
                      Worked out from {one.evidence_count}{" "}
                      {one.evidence_count === 1 ? "decision" : "decisions"} of yours.
                    </p>
                  ) : null}
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Forget: ${one.statement}`}
                  onClick={() => forget.mutate(one.id)}
                >
                  <Trash2 />
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            remember.mutate(draft.trim(), { onSuccess: () => setDraft("") });
          }}
        >
          <Input
            aria-label="Something to remember"
            placeholder="For example: always use pnpm, never Alpine images"
            maxLength={1000}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <Button
            type="submit"
            variant="outline"
            disabled={draft.trim() === "" || remember.isPending}
          >
            Remember
          </Button>
        </form>
        {problem ? <Problem text={problemText(problem)} /> : null}
      </div>
    </details>
  );
}
