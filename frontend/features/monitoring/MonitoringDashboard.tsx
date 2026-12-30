"use client";

/**
 * The unified monitoring dashboard. Phase 2 §2.10.
 *
 * "UNIFIED" MEANS ONE PAGE THAT STATES ITS OWN TRUSTWORTHINESS FIRST, then shows figures. The order is the
 * design: readiness, then pipeline health, then application, then cost. An operator who reads top to bottom
 * cannot arrive at a cost figure without having passed the reason it might be wrong.
 *
 * EXEMPLAR SUPPORT IS A LINK INTO GRAFANA RATHER THAN A CHART HERE. An exemplar is a trace id attached to a
 * histogram bucket, and clicking one must open a trace -- which means a trace viewer. Grafana already has
 * one that understands span links and service graphs; a partial reimplementation would omit them silently,
 * and the omission would be discovered during an incident. So this page links out, and it says whether the
 * link will work instead of rendering a button that might not.
 */

import { PageHead, Section } from "@/components/ui/page";
import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api/client";

import { AiCostPanel } from "./AiCostPanel";
import { ApplicationMetricsPanel, InfrastructureHealthPanel } from "./InfrastructurePanels";

interface MonitoringReadiness {
  metrics_store_configured: boolean;
  explanation: string;
}

export function MonitoringDashboard({
  grafanaUrl,
  tempoUrl,
}: {
  grafanaUrl?: string;
  tempoUrl?: string;
}) {
  const readiness = useQuery<MonitoringReadiness>({
    queryKey: ["monitoring", "readiness"],
    queryFn: async () => api.get<MonitoringReadiness>("/monitoring/readiness"),
    refetchInterval: 60_000,
  });

  return (
    <div data-testid="monitoring-dashboard" className="fg-page">
      <PageHead title="Monitoring" id="monitoring-heading">
        How ForgeOps itself is doing, and what the AI models have cost.
      </PageHead>

      <Section title="Can this page tell you anything?" data-testid="monitoring-readiness">
        {readiness.isLoading ? (
          <p role="status" className="text-sm text-ink-2">
            Asking whether a metrics store is configured.
          </p>
        ) : readiness.error ? (
          <p role="alert" data-testid="monitoring-readiness-error" className="text-sm text-bad">
            This application did not answer, so it is not known whether monitoring is configured.
            Nothing below can be relied on.
          </p>
        ) : (
          <p
            role={readiness.data?.metrics_store_configured ? "status" : "alert"}
            data-testid="monitoring-readiness-verdict"
            className="text-sm text-ink-2"
          >
            {readiness.data?.explanation}
          </p>
        )}
      </Section>

      {/* Rendered even when unconfigured. Hiding the panels would leave a page that looked broken rather
          than one that explains itself, and each panel states its own verdict anyway. */}
      <InfrastructureHealthPanel />
      <ApplicationMetricsPanel tempoUrl={tempoUrl} />
      <AiCostPanel />

      <Section title="Exemplars and traces">
        <div className="space-y-3">
          {grafanaUrl ? (
            <>
              <p className="max-w-prose text-ink-2">
                Latency histograms carry exemplars: a trace id attached to the bucket a slow request
                landed in. Clicking one in Grafana opens a request that was <em>actually</em> that
                slow, rather than searching the same time window and hoping.
              </p>
              <ul className="space-y-1.5">
                <li>
                  <a
                    href={`${grafanaUrl}/d/forgeops-infrastructure`}
                    rel="noreferrer noopener"
                    target="_blank"
                    data-testid="monitoring-grafana-infra"
                    className="underline underline-offset-4 hover:text-ink-2"
                  >
                    Infrastructure and application health, with exemplars on the latency panel
                  </a>
                </li>
                <li>
                  <a
                    href={`${grafanaUrl}/d/forgeops-ai-cost`}
                    rel="noreferrer noopener"
                    target="_blank"
                    data-testid="monitoring-grafana-cost"
                    className="underline underline-offset-4 hover:text-ink-2"
                  >
                    AI cost, across all tenants (operator view)
                  </a>
                </li>
              </ul>
              <p className="monitoring-caveat max-w-prose text-xs text-ink-2">
                Those dashboards are an <strong>operator</strong> surface and are not scoped to one
                tenant. Grafana queries with its own credentials, so a tenant selector there is a
                convenience and not a boundary. The figures on this page are scoped by this
                application to the tenant you are signed in as.
              </p>
            </>
          ) : (
            <p data-testid="monitoring-no-grafana" className="max-w-prose text-ink-2">
              No Grafana is configured for this deployment, so exemplars cannot be followed to a
              trace. The figures above are unaffected: they come from this application&apos;s own
              read route.
            </p>
          )}
        </div>
      </Section>
    </div>
  );
}
