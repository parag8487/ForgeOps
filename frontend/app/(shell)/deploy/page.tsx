// SPDX-License-Identifier: Apache-2.0
"use client";

import { ArrowRight } from "lucide-react";
import { PageHead, Section } from "@/components/ui/page";
import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { ProjectPicker } from "@/components/ui/project-picker";
import { DeploySentence } from "@/components/forge/DeploySentence";
import { askEngineer } from "@/features/engineer/EngineerPanel";
import { MODES } from "@/features/engineer/PlanFlow";
import type { ProjectPage } from "@/features/projects/types";
import { useProjectSelection } from "@/lib/current-project";

/** The way into a deployment from the top bar, using the real project list, PlanFlow, and EngineerPanel. */
export default function ChooseProjectPage() {
  return (
    <Suspense>
      <ChooseProject />
    </Suspense>
  );
}

function ChooseProject() {
  const router = useRouter();
  const [projectId, setProjectId] = useProjectSelection();
  const [mode, setMode] = useState<"manual" | "automatic">("manual");
  const [handedWish, setHandedWish] = useState<string | null>(null);
  const projects = useQuery({
    queryKey: queryKeys.projects.list(100),
    queryFn: () => api.get<ProjectPage>("/projects?limit=100"),
    retry: false,
  });
  const activeProjects = (projects.data?.projects ?? []).filter((p) => p.archived_at === null);

  return (
    <div className="fg-page">
      <PageHead title="What should be deployed, and where?">
        One sentence is enough. If it names a repository I do not know yet, the engineer looks for
        it on GitHub and plans the rest with you.
      </PageHead>

      <DeploySentence
        projects={activeProjects}
        selectedProjectId={projectId}
        mode={mode}
        onSelectProject={setProjectId}
        onModeChange={setMode}
        onSubmit={(id, wish, chosenMode) => {
          setHandedWish(null);
          const params = new URLSearchParams();
          if (chosenMode === "automatic") params.set("mode", "automatic");
          params.set("wish", wish);
          router.push(`/projects/${id}/deploy?${params.toString()}`);
        }}
        onAskEngineer={(wish) => {
          setHandedWish(wish);
          askEngineer({ text: wish });
        }}
      />

      {handedWish ? (
        <p
          role="status"
          data-testid="deploy-handed-to-engineer"
          className="fg-note is-now mt-6 text-ink"
        >
          I handed your sentence to the engineer: <span className="font-medium">{handedWish}</span>
        </p>
      ) : null}

      <Section
        title="Without a sentence"
        about="Choose the project and how to work, and answer the engineer's questions instead."
        className="mt-10"
      >
        <ProjectPicker value={projectId} onChange={setProjectId} id="deploy-project" />

        {projectId ? (
          <div className="fg-options">
            {MODES.map((one) => (
              <Link
                key={one.id}
                href={`/projects/${projectId}/deploy${one.id === "automatic" ? "?mode=automatic" : ""}`}
                className="fg-option is-link"
              >
                <span className="font-medium">{one.title}</span>
                <ArrowRight className="size-4 self-center text-ink-2" aria-hidden />
                <span className="col-span-2 text-sm text-ink-2">{one.detail}</span>
              </Link>
            ))}
          </div>
        ) : null}
      </Section>
    </div>
  );
}
