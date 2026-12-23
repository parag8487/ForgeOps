"use client";

/**
 * What reaches the model of what a project's owner prefers, and what they were asked and answered. Phase 2 §2.13.
 * The preferences themselves are seen and changed in `features/engineer/Remembered`.
 */

import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api/client";

export interface FeedbackRow {
  id: string;
  generation_run_id: string | null;
  artifact_path: string;
  verdict: "accepted" | "rejected" | "edited";
  comment: string;
  created_at: string;
  final_content_bytes: number;
}

export interface InjectionRow {
  id: string;
  content: string;
  included_preference_ids: string[];
  excluded_preference_ids: string[];
  created_at: string;
}

export function SkillFilePanel({ projectId }: { projectId: string }) {
  const query = useQuery<{
    content: string;
    included_preference_ids: string[];
    excluded_preferences: Array<{
      id: string;
      scope: string;
      statement: string;
      evidence_count: number;
    }>;
    explanation: string;
  }>({
    queryKey: ["learning", "skill-file", projectId],
    queryFn: async () => api.get(`/projects/${projectId}/learning/skill-file`),
  });

  if (query.isLoading) return <p role="status">Compiling the skill file.</p>;
  if (query.error)
    return (
      <p role="alert" data-testid="skill-file-error">
        The skill file could not be compiled, so what would reach the model is unknown.
      </p>
    );

  return (
    <section aria-labelledby="skill-file-heading" data-testid="skill-file">
      <h2 id="skill-file-heading">What actually reaches the model</h2>

      <p data-testid="skill-file-explanation">{query.data?.explanation}</p>

      {query.data?.content ? (
        <pre data-testid="skill-file-content">
          <code>{query.data.content}</code>
        </pre>
      ) : (
        <p data-testid="skill-file-empty">
          Nothing is injected, so prompts for this project are identical to those for a project with
          no history. That is the honest state before any feedback exists -- not a failure to load.
        </p>
      )}

      {query.data && query.data.excluded_preferences.length > 0 ? (
        <div data-testid="skill-file-excluded" role="alert">
          <h3>Left out because the budget was full</h3>
          <p>
            These preferences exist and are switched on, but did not fit and so never reached the
            model. This is the answer to &ldquo;why did it ignore my preference&rdquo;.
          </p>
          <ul>
            {query.data.excluded_preferences.map((row) => (
              <li key={row.id} data-testid={`excluded-${row.id}`}>
                [{row.scope}] {row.statement.slice(0, 120)}
                {row.statement.length > 120 ? "\u2026" : ""}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

export function LearningHistoryViewer({ projectId }: { projectId: string }) {
  const query = useQuery<{
    feedback: FeedbackRow[];
    injections: InjectionRow[];
    explanation: string;
  }>({
    queryKey: ["learning", "history", projectId],
    queryFn: async () => api.get(`/projects/${projectId}/learning/history`),
  });

  return (
    <section aria-labelledby="history-heading" data-testid="learning-history">
      <h2 id="history-heading">Learning history</h2>

      {query.isLoading ? (
        <p role="status">Reading the history.</p>
      ) : query.error ? (
        <p role="alert" data-testid="history-error">
          The learning history could not be loaded.
        </p>
      ) : (
        <>
          <p data-testid="history-explanation">{query.data?.explanation}</p>

          {query.data && query.data.feedback.length > 0 ? (
            <table>
              <caption>
                What you told this system, newest first. `edited` carries the version you kept,
                which is the most informative of the three verdicts: the difference between what was
                produced and what you kept is a preference stated by demonstration.
              </caption>
              <thead>
                <tr>
                  <th scope="col">Artifact</th>
                  <th scope="col">What you did</th>
                  <th scope="col">Why</th>
                </tr>
              </thead>
              <tbody>
                {query.data.feedback.map((row) => (
                  <tr key={row.id} data-testid={`feedback-${row.id}`}>
                    <td>
                      <code>{row.artifact_path}</code>
                    </td>
                    <td data-testid={`feedback-verdict-${row.id}`}>
                      {row.verdict === "edited"
                        ? `kept it with changes (${row.final_content_bytes} bytes)`
                        : row.verdict}
                    </td>
                    <td>
                      {row.comment || (
                        // Not a blank: an absent reason is normal, and demanding one would bias the store
                        // towards whichever verdict needs no explanation.
                        <span data-testid={`feedback-no-comment-${row.id}`}>no reason given</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </>
      )}
    </section>
  );
}
