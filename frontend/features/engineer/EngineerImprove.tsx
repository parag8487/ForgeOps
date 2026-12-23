// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { dollars } from "@/lib/money";
import { EngineerSays, Problem, Thinking } from "./parts";
import type { Idea, Improvement, Plan } from "./types";
import { problemText, useEngineerStream } from "./useEngineerStream";
import { useWriting, WritingView } from "./WriteStep";

/** The newest ideas about this deployment, unless something else has been done with the plan since. */
function ideasAbout(plan: Plan | undefined, deploymentId: string): Improvement | null {
  const last = plan?.history.at(-1);
  return last?.kind === "improvement" && last.source?.deployment_id === deploymentId ? last : null;
}

/**
 * Changing something that runs. The user says what should be different, or asks what the engineer would do about it after
 * looking at how busy it is and what it costs. What they choose is written into the files and delivered like anything else.
 */
export function EngineerImprove({
  projectId,
  deploymentId,
  inAws,
  onDeploy,
}: {
  projectId: string;
  deploymentId: string;
  inAws: boolean;
  /** Deliver the same step again, with the files as they are then. */
  onDeploy: () => void;
}) {
  const stream = useEngineerStream();
  const queryClient = useQueryClient();
  const [wish, setWish] = useState("");
  const [asked, setAsked] = useState<Plan | null>(null);
  const plans = useQuery({
    queryKey: queryKeys.plans.list(projectId),
    queryFn: () => api.get<{ plans: Plan[] }>(`/projects/${projectId}/plans?limit=5`),
  });
  const plan = asked ?? plans.data?.plans.find((one) => ideasAbout(one, deploymentId) !== null);
  const found = ideasAbout(plan ?? undefined, deploymentId);

  const ask = async (text: string) => {
    const done = await stream.run(`/projects/${projectId}/improve`, {
      deployment_id: deploymentId,
      wish: text,
      bill: inAws && text === "",
    });
    if (!done) return;
    setAsked(done.plan as Plan);
    setWish("");
    await queryClient.invalidateQueries({ queryKey: queryKeys.plans.all });
  };

  return (
    <div className="space-y-5" data-testid="engineer-improve">
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          void ask(wish.trim());
        }}
      >
        <label className="block space-y-1.5 text-sm">
          <span className="font-medium">What should be different?</span>
          <Textarea
            data-testid="improve-wish"
            rows={2}
            value={wish}
            placeholder="It should cost less at night. Put it on shop.example.com. Tell me by e-mail when it breaks."
            onChange={(event) => setWish(event.target.value)}
          />
        </label>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="submit"
            size="sm"
            data-testid="request-change"
            disabled={stream.running || wish.trim().length < 3}
          >
            Work it out
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            data-testid="request-ideas"
            disabled={stream.running}
            onClick={() => void ask("")}
          >
            <Sparkles /> What would you do about it?
          </Button>
          {inAws ? (
            <span className="text-xs text-muted-foreground">
              For that I look at the last two weeks and at your bill. AWS charges one cent for the
              bill.
            </span>
          ) : null}
        </div>
      </form>
      <Thinking stream={stream} idle="Looking at how it is doing" />
      {found && plan && !stream.running ? (
        <Ideas key={found.at} plan={plan} found={found} projectId={projectId} onDeploy={onDeploy} />
      ) : null}
    </div>
  );
}

function Ideas({
  plan,
  found,
  projectId,
  onDeploy,
}: {
  plan: Plan;
  found: Improvement;
  projectId: string;
  onDeploy: () => void;
}) {
  const [chosen, setChosen] = useState<string[]>(() =>
    found.chosen.length > 0
      ? found.chosen
      : found.ideas.filter((one) => one.recommended && !one.new_plan).map((one) => one.id),
  );
  const written = found.corrected_by ?? null;
  const writing = useWriting(
    { ...plan, stage: written ? "generated" : plan.stage, generation_run_id: written },
    () => undefined,
  );
  const choose = useMutation({
    mutationFn: () => api.put<Plan>(`/plans/${plan.id}/ideas`, { ideas: chosen }),
    onSuccess: () => void writing.write(true),
  });
  const started = writing.stream.running || writing.result !== null || written !== null;
  const saved = found.ideas
    .filter((one) => chosen.includes(one.id))
    .reduce((sum, one) => sum + (one.saves_monthly ?? 0), 0);
  return (
    <div className="space-y-4">
      <EngineerSays>
        <p>{found.summary}</p>
        {found.ideas.length === 0 ? (
          <p className="font-medium">I would leave it as it is.</p>
        ) : null}
      </EngineerSays>
      <ul className="space-y-3">
        {found.ideas.map((idea) => (
          <IdeaCard
            key={idea.id}
            idea={idea}
            projectId={projectId}
            checked={chosen.includes(idea.id)}
            disabled={started || choose.isPending}
            onCheck={(on) =>
              setChosen((now) => (on ? [...now, idea.id] : now.filter((id) => id !== idea.id)))
            }
          />
        ))}
      </ul>
      {choose.error ? <Problem text={problemText(choose.error)} /> : null}
      {!started && found.ideas.some((one) => !one.new_plan) ? (
        <Button
          data-testid="do-ideas"
          disabled={chosen.length === 0 || choose.isPending}
          onClick={() => choose.mutate()}
        >
          Write {chosen.length === 1 ? "this change" : "these changes"}
          {saved >= 0.5 ? `, saving about ${dollars(saved)} a month` : ""}
        </Button>
      ) : null}
      <WritingView writing={writing} />
      {writing.inPlace ? (
        <Button data-testid="deploy-change" onClick={onDeploy}>
          Deliver it
        </Button>
      ) : null}
    </div>
  );
}

function IdeaCard({
  idea,
  projectId,
  checked,
  disabled,
  onCheck,
}: {
  idea: Idea;
  projectId: string;
  checked: boolean;
  disabled: boolean;
  onCheck: (on: boolean) => void;
}) {
  const money =
    idea.saves_monthly === null || Math.abs(idea.saves_monthly) < 0.01
      ? null
      : idea.saves_monthly > 0
        ? `saves about ${dollars(idea.saves_monthly)} a month`
        : `costs about ${dollars(-idea.saves_monthly)} a month more`;
  const text = (
    <span className="min-w-0 space-y-1">
      <span className="block font-medium">
        {idea.title}
        {money ? <span className="ml-2 text-xs text-muted-foreground">{money}</span> : null}
      </span>
      <span className="block text-muted-foreground">{idea.why}</span>
      {idea.while_it_changes ? (
        <span className="block text-xs text-muted-foreground">
          While it is done: {idea.while_it_changes}
        </span>
      ) : null}
      {idea.changes.length > 0 ? (
        <span className="block text-xs">
          {idea.changes.map((change) => (
            <code key={change.path} title={change.why} className="mr-2">
              {change.path}
            </code>
          ))}
        </span>
      ) : null}
    </span>
  );
  return (
    <li className="rounded-lg border border-border p-3 text-sm" data-testid={`idea-${idea.id}`}>
      {idea.new_plan ? (
        <div className="space-y-2">
          {text}
          <Link
            className="inline-block font-medium underline underline-offset-4"
            href={`/projects/${projectId}/deploy?wish=${encodeURIComponent(idea.title)}`}
          >
            Plan this anew
          </Link>
        </div>
      ) : (
        <label className="flex cursor-pointer gap-3">
          <input
            type="checkbox"
            checked={checked}
            disabled={disabled}
            onChange={(event) => onCheck(event.target.checked)}
            className="mt-1 size-4 shrink-0"
          />
          {text}
        </label>
      )}
    </li>
  );
}
