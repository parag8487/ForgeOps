"use client";

/**
 * Incidents, their evidence and root-cause analysis, and the engineer to put them right. Phase 2 §2.11.
 *
 * THE PANEL MUST NOT PRESENT A CONCLUSION MORE CONFIDENTLY THAN THE PIPELINE REACHED IT. An RCA is something
 * an operator acts on -- they restart a service, roll back a release, spend an outage reading one set of
 * logs -- so the five analysis states get five different renderings, and only one of them shows a cause.
 *
 * The specific lie this is written to prevent: an analysis with state `insufficient_evidence` or
 * `unavailable` has empty problem/location/fix fields. Rendering those fields unconditionally would draw
 * three empty rows under a heading reading "Root cause", which a human reads as "analysed, nothing found".
 * So the STATE is rendered, and the fields only appear when the state is `analysed`.
 *
 * THE EVIDENCE TABLE SHOWS UNREACHABLE SOURCES AS PROMINENTLY AS REACHABLE ONES, for the same reason the
 * backend records them: a conclusion drawn from two of five sources is not wrong but is differently
 * trustworthy, and hiding the three would make the two look like the whole picture.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { EngineerFix } from "@/features/engineer/EngineerFix";
import { HealingActivityLog } from "@/features/incidents/HealingPanels";
import { problemText } from "@/features/engineer/useEngineerStream";
import { api } from "@/lib/api/client";

export type AnalysisState =
  "not_analysed" | "unavailable" | "insufficient_evidence" | "analysed" | "inconclusive";

export interface IncidentListRow {
  id: string;
  source: string;
  severity: "info" | "warning" | "critical";
  title: string;
  occurrences: number;
  detected_at: string;
  last_seen_at: string;
  resolved_at: string | null;
  origin_kind: string;
  origin_id: string;
  analysis_state: AnalysisState;
  evidence_reachable: number | null;
  evidence_consulted: number | null;
}

export interface EvidenceRow {
  kind: string;
  reachable: boolean;
  summary: string;
  detail: Record<string, unknown>;
  collected_at: string;
}

export interface AnalysisRow {
  id: string;
  state: AnalysisState;
  problem: string;
  location: string;
  fix: string;
  evidence_reachable: number;
  evidence_consulted: number;
  model: string;
  served_from: string;
  created_at: string;
}

/** One sentence per state. Only `analysed` may sound like a cause, because only then there is one. */
const STATE_SENTENCE: Record<AnalysisState, string> = {
  not_analysed: "Nobody has looked into this yet, which does not mean that nothing is wrong.",
  unavailable: "No AI model could be reached when this was looked into, so nothing was concluded.",
  insufficient_evidence: "Too little could be read to say what caused it.",
  inconclusive: "What could be read does not prove a cause.",
  analysed: "This is what caused it.",
};

const STATE_LABEL: Record<AnalysisState, string> = {
  not_analysed: "Not looked into yet",
  unavailable: "No model available",
  insufficient_evidence: "Not enough evidence",
  inconclusive: "No proven cause",
  analysed: "Cause found",
};

export function IncidentList({
  projectId,
  onSelect,
}: {
  projectId: string;
  onSelect?: (incidentId: string) => void;
}) {
  const [includeResolved, setIncludeResolved] = useState(false);
  const query = useQuery<{ incidents: IncidentListRow[]; explanation: string }>({
    queryKey: ["incidents", projectId, includeResolved],
    queryFn: async () =>
      api.get(`/projects/${projectId}/incidents?include_resolved=${includeResolved}`),
    refetchInterval: 30_000,
  });

  return (
    <section aria-labelledby="incidents-heading" data-testid="incident-list" className="space-y-4">
      <h2 id="incidents-heading" className="text-lg font-semibold">
        What happened
      </h2>

      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={includeResolved}
          onChange={(event) => setIncludeResolved(event.target.checked)}
        />{" "}
        Include resolved
      </label>

      {query.isLoading ? (
        <p role="status">Reading incidents.</p>
      ) : query.error ? (
        <p role="alert" data-testid="incident-list-error">
          The incident list could not be loaded, so it is not known whether anything has failed. An
          empty list is not being shown in its place.
        </p>
      ) : query.data && query.data.incidents.length > 0 ? (
        <table className="w-full text-left text-sm [&_caption]:pb-2 [&_caption]:text-left [&_caption]:text-xs [&_caption]:text-muted-foreground [&_td]:border-t [&_td]:border-border [&_td]:py-2 [&_td]:pr-4 [&_td]:align-top [&_th]:py-2 [&_th]:pr-4 [&_th]:font-medium">
          <caption>Most recently seen first.</caption>
          <thead>
            <tr>
              <th scope="col">Severity</th>
              <th scope="col">What happened</th>
              <th scope="col">Seen</th>
              <th scope="col">Cause</th>
            </tr>
          </thead>
          <tbody>
            {query.data.incidents.map((incident) => (
              <tr key={incident.id} data-testid={`incident-row-${incident.id}`}>
                <td>{incident.severity}</td>
                <td>
                  {onSelect ? (
                    <button
                      type="button"
                      className="text-left font-medium underline underline-offset-4"
                      onClick={() => onSelect(incident.id)}
                    >
                      {incident.title}
                    </button>
                  ) : (
                    incident.title
                  )}
                  <span> ({incident.source.replace(/_/g, " ")})</span>
                  {incident.resolved_at ? <span> &middot; over</span> : null}
                </td>
                <td data-testid={`incident-occurrences-${incident.id}`}>
                  {/* "47 times" rather than 47 rows. A count of one is stated as once, so the column never
                      reads as a bare number whose unit a reader has to infer. */}
                  {incident.occurrences === 1 ? "once" : `${incident.occurrences} times`}
                </td>
                <td data-testid={`incident-analysis-${incident.id}`}>
                  {STATE_LABEL[incident.analysis_state]}
                  {incident.evidence_consulted ? (
                    <span>
                      {" "}
                      ({incident.evidence_reachable} of {incident.evidence_consulted} sources)
                    </span>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        // Not an empty table. The backend's own sentence is rendered, which says that no incident has been
        // INGESTED -- not that nothing has failed.
        <p data-testid="incident-list-empty">{query.data?.explanation}</p>
      )}
    </section>
  );
}

export function IncidentDetail({
  incidentId,
  projectId,
}: {
  incidentId: string;
  projectId: string;
}) {
  const router = useRouter();
  const query = useQuery<{
    incident: IncidentListRow & { detail: Record<string, unknown>; fingerprint: string };
    evidence: EvidenceRow[];
    analyses: AnalysisRow[];
    evidence_caveat: string;
  }>({
    queryKey: ["incident", incidentId],
    queryFn: async () => api.get(`/incidents/${incidentId}`),
  });

  if (query.isLoading) return <p role="status">Reading the incident.</p>;
  if (query.error)
    return (
      <p role="alert" data-testid="incident-detail-error">
        This incident could not be loaded.
      </p>
    );
  if (!query.data) return null;

  const { incident, evidence, analyses, evidence_caveat } = query.data;
  const latest = analyses[0];

  return (
    <article
      aria-labelledby="incident-detail-heading"
      data-testid="incident-detail"
      className="space-y-5 rounded-xl border border-border bg-card p-6"
    >
      <h2 id="incident-detail-heading" className="text-lg font-semibold">
        {incident.title}
      </h2>
      <p className="text-sm text-muted-foreground">
        {incident.severity} &middot; observed by {incident.source.replace(/_/g, " ")} &middot;{" "}
        {incident.occurrences === 1 ? "seen once" : `seen ${incident.occurrences} times`}
      </p>

      {/* THE CAVEAT COMES FIRST, above any conclusion. An operator reading top to bottom cannot reach the
          cause without passing how much of the picture was available. */}
      <p
        data-testid="incident-evidence-caveat"
        role={evidence.some((record) => !record.reachable) ? "alert" : "status"}
      >
        {evidence_caveat}
      </p>

      <section
        aria-labelledby="fix-heading"
        data-testid="incident-rca"
        className="space-y-3 border-t border-border pt-5"
      >
        <h3 id="fix-heading" className="text-base font-semibold">
          What caused it
        </h3>
        <EngineerFix
          projectId={projectId}
          source={{ incident_id: incident.id }}
          retryLabel="Deploy the correction"
          onRetry={() => router.push(`/projects/${projectId}/deploy`)}
          before={
            latest ? (
              <Earlier analysis={latest} />
            ) : (
              <p
                className="max-w-prose text-sm text-muted-foreground"
                data-testid="incident-rca-none"
              >
                {STATE_SENTENCE.not_analysed} The engineer reads the exact error next to your
                project&apos;s own code, says what caused it, and corrects the files that did.
                Nothing changes in your project until you say so.
              </p>
            )
          }
        />
      </section>

      <HealingActivityLog incidentId={incidentId} />

      <section
        aria-labelledby="evidence-heading"
        data-testid="incident-evidence"
        className="space-y-2 text-sm"
      >
        <h3 id="evidence-heading" className="text-base font-semibold">
          What was looked at
        </h3>
        {evidence.length === 0 ? (
          <p data-testid="incident-evidence-none">
            Nothing yet. The incident itself was observed and recorded.
          </p>
        ) : (
          <table className="w-full text-left text-sm [&_caption]:pb-2 [&_caption]:text-left [&_caption]:text-xs [&_caption]:text-muted-foreground [&_td]:border-t [&_td]:border-border [&_td]:py-2 [&_td]:pr-4 [&_td]:align-top [&_th]:py-2 [&_th]:pr-4 [&_th]:font-medium">
            <caption>
              With the sources that did not answer, because a conclusion was drawn without them.
            </caption>
            <thead>
              <tr>
                <th scope="col">Source</th>
                <th scope="col">Answered</th>
                <th scope="col">What it said</th>
              </tr>
            </thead>
            <tbody>
              {evidence.map((record, index) => (
                <tr
                  key={`${record.kind}-${index}`}
                  data-testid={`evidence-${record.kind}-${index}`}
                >
                  <td>{record.kind}</td>
                  <td>{record.reachable ? "yes" : "no"}</td>
                  <td>{record.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {incident.resolved_at ? (
        <p role="status" className="text-sm text-muted-foreground" data-testid="incident-over">
          This is over. If it happens again, it is a new incident.
        </p>
      ) : (
        <Close incidentId={incidentId} />
      )}
    </article>
  );
}

/** What was concluded the last time somebody looked. A cause is shown only when one was found. */
function Earlier({ analysis }: { analysis: AnalysisRow }) {
  return (
    <div className="space-y-2 text-sm">
      <p data-testid="incident-rca-state">
        <strong>{STATE_LABEL[analysis.state]}.</strong> {STATE_SENTENCE[analysis.state]}
      </p>
      {analysis.state === "analysed" ? (
        <dl
          data-testid="incident-rca-content"
          className="grid gap-x-4 gap-y-1 sm:grid-cols-[auto_1fr] [&_dt]:font-medium"
        >
          <dt>Problem</dt>
          <dd>{analysis.problem}</dd>
          <dt>Where</dt>
          <dd>{analysis.location}</dd>
          <dt>What puts it right</dt>
          <dd className="whitespace-pre-line">
            {analysis.fix || (
              <span data-testid="incident-rca-no-fix">
                The cause was found, and what to do about it was not.
              </span>
            )}
          </dd>
        </dl>
      ) : null}
      <p className="text-xs text-muted-foreground" data-testid="incident-rca-provenance">
        {analysis.evidence_reachable} of {analysis.evidence_consulted} sources could be read.{" "}
        {analysis.model
          ? `Answered by ${analysis.model}.`
          : "No model answered, so nothing here was inferred by one."}
      </p>
    </div>
  );
}

/** A deployment that works closes its own failures. Everything else is over when somebody says so. */
function Close({ incidentId }: { incidentId: string }) {
  const queryClient = useQueryClient();
  const close = useMutation({
    mutationFn: () => api.post(`/incidents/${incidentId}/resolve`),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["incident", incidentId] });
      await queryClient.invalidateQueries({ queryKey: ["incidents"] });
    },
  });
  return (
    <div className="flex flex-wrap items-center gap-3 border-t border-border pt-5">
      <Button
        variant="outline"
        data-testid="close-incident"
        disabled={close.isPending}
        onClick={() => close.mutate()}
      >
        This is over
      </Button>
      <p className="text-sm text-muted-foreground">
        A deployment that works closes its own failures. Use this for anything else.
      </p>
      {close.error ? (
        <p role="alert" className="text-sm text-destructive">
          {problemText(close.error)}
        </p>
      ) : null}
    </div>
  );
}
