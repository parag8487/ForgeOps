// SPDX-License-Identifier: Apache-2.0
"use client";

import { More, PageHead, Section } from "@/components/ui/page";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { AsyncState } from "@/components/ui/async-state";
import { useModels } from "@/features/engineer/parts";
import { CustomEndpointForm } from "@/features/models/CustomEndpointForm";
import {
  ProviderCredentialForm,
  useProviderCredentials,
} from "@/features/models/ProviderCredentialForm";
import { api, queryKeys } from "@/lib/api";
import { onDay } from "@/lib/when";

/** Mirrors `TierInfoResponse` in `backend/src/ai/routes.py`. */
interface TierInfo {
  name: string;
  primary_endpoint: string;
  primary_protocol: string;
  available: boolean;
  /** Does ForgeOps have an adapter for this protocol at all. Static; no configuration changes it. */
  protocol_supported: boolean;
  /** Is a credential resolvable for this endpoint right now. */
  credential_configured: boolean;
  /** Does this endpoint need one. `false` for a local server, where having none is correct. */
  credential_required: boolean;
  /** Which of the above is missing, named. `null` when nothing is. */
  reason: string | null;
  /** Which credential this tier needs. Shared across tiers: several can name the same one. */
  key_ref: string | null;
  /** What the last REAL call said. `null` means never tested — not "fine". */
  last_test_ok: boolean | null;
  last_tested_at: string | null;
  last_test_detail: string;
  breaker_state: string;
}

interface TiersResponse {
  tiers: TierInfo[];
}

/**
 * What each circuit-breaker state means and what it implies for the next request.
 *
 * The lifecycle is the whole reason this screen exists: `closed → open → half_open → closed` was
 * proven end to end across two genuinely separate live endpoints — four attempts falling through to a
 * secondary, the fifth failure inside thirty seconds opening the breaker, subsequent attempts recorded
 * as `skipped(circuit_breaker_open)` with latency dropping from 4.6s to 0.7s because no connection is
 * attempted, `half_open` after the sixty-second cooldown, and a successful probe closing it. None of
 * that was observable to a user, so a generation that silently fell back to a secondary endpoint or a
 * worse answer looked identical to one that did not.
 *
 * `closed` USED TO READ AS AN ASSURANCE. It said requests go to this endpoint and failures are counted,
 * which is a description of a working endpoint — and it was shown beside hosted tiers that had never
 * completed a single call, because a breaker that has never been asked to do anything is closed. It now
 * says what closed actually means: nothing has tripped it, which on an endpoint that has never been
 * called is not evidence of anything.
 */
const BREAKER_MEANING: Record<string, string> = {
  closed:
    "Nothing has tripped it. Requests are allowed through and failures are counted — five inside thirty seconds opens it. On an endpoint that has never been called, closed is the starting state rather than a sign of health.",
  open: "Tripped. No connection is attempted at all, so requests fail fast and fall straight through to the next endpoint in the cascade. It moves to half-open after a sixty-second cooldown.",
  half_open:
    "Probing. One request is allowed through to test whether the endpoint has recovered. Success closes the breaker and returns traffic here; failure opens it again for another cooldown.",
};

/** The one line that says what is actually known, in the order a user can act on. */
function statusLabel(tier: TierInfo): { text: string; className: string } {
  if (tier.last_test_ok === true) {
    return { text: "answered a real call", className: "text-xs text-ink font-medium" };
  }
  if (tier.last_test_ok === false) {
    return { text: "failed its last real call", className: "text-xs text-bad" };
  }
  if (!tier.protocol_supported) {
    return { text: "not supported by this build", className: "text-xs text-ink-2" };
  }
  if (!tier.credential_configured) {
    return { text: "no credential configured", className: "text-xs text-ink-2" };
  }
  return { text: "configured, never tested", className: "text-xs text-ink-2" };
}

/**
 * Model tiers — `GET /api/v1/ai/tiers`, plus the setup this screen used to only describe.
 *
 * WHY A USER NEEDS THIS. When a generation degrades — a slower model, a weaker answer instead of a
 * generated artifact, or an outright `generation-unavailable` — the cause is upstream of anything the
 * generation screen can see. Without this panel the only symptom is "the output is worse than last
 * time", which is unactionable and reads as the product being unreliable rather than as one endpoint
 * being down and the cascade doing its job.
 *
 * WHAT `available` USED TO MEAN, AND WHY IT WAS WRONG. It was computed from the endpoint's protocol
 * alone — "does this codebase have an adapter for this" — and rendered here as a green `available`
 * badge. On a fresh install, where every hosted key is the placeholder `.env.example` ships, three
 * tiers reported themselves available with nothing behind them. A user asked why. The honest answer was
 * that the badge had never been about whether the endpoint would answer. The backend now reports
 * protocol support, credential presence and credential necessity as three separate facts, and this
 * screen renders them separately, because they have different remedies: a missing adapter is a gap in
 * ForgeOps that no configuration fixes, and a missing key is one only the operator can fix.
 *
 * NONE OF IT IS A PROBE. Configuration cannot prove an endpoint works, so `last_test_ok` — the result
 * of a real call somebody asked for — is shown as the only evidence on this page, and "never tested" is
 * kept visibly distinct from "working". Loading this page still probes nothing, because a dashboard that
 * called every vendor on render would put load on all of them every time somebody glanced at it.
 */
export default function ModelTiersPage() {
  const [picked, setPicked] = useState<string | null>(null);
  const models = useModels();
  const gemini = (models.data ?? []).filter((m) => m.provider === "google" && m.endpoint_id);
  const geminiModel = picked ?? gemini[0]?.endpoint_id ?? "";
  const tiers = useQuery({
    queryKey: queryKeys.ai.tiers(),
    queryFn: () => api.get<TiersResponse>("/ai/tiers"),
    // Breaker state changes on a sixty-second cooldown, so a panel refreshed less often than that
    // would routinely show a breaker as open after it had already moved to half-open.
    refetchInterval: 20_000,
    retry: false,
  });
  const credentials = useProviderCredentials();

  return (
    <div className="fg-page">
      <PageHead title="AI models">
        What the engineer thinks with. One Google Gemini key is enough; secrets are removed before
        files are sent.
      </PageHead>

      {/* GEMINI HAS ITS OWN SECTION because it is selected per run on the Manual Generation page rather
          than reached through a tier's cascade. */}
      <Section
        title="Google Gemini"
        about="One key for every Gemini model."
        data-testid="gemini-provider"
      >
        <div className="space-y-5">
          <p className="max-w-[65ch] text-sm text-ink-2">
            ForgeOps picks the first Gemini model that answers unless you choose one in your plan.
            Get a key at{" "}
            <a
              href="https://aistudio.google.com"
              target="_blank"
              rel="noreferrer"
              className="text-ink underline underline-offset-4"
            >
              Google AI Studio
            </a>
            . It is sealed here and never shown again.
          </p>
          <p className="max-w-[65ch] text-xs text-ink-2" data-testid="gemini-privacy">
            With a free key, Google may use it to improve its products. For private code, use a key
            whose project has billing turned on.{" "}
            <a
              href="https://ai.google.dev/gemini-api/terms"
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-2"
            >
              Google&apos;s terms
            </a>
          </p>
          <div className="max-w-sm">
            <label className="fg-label" htmlFor="gemini-test-model">
              Model to test
            </label>
            <select
              id="gemini-test-model"
              data-testid="gemini-test-model"
              value={geminiModel}
              onChange={(event) => setPicked(event.target.value)}
              className="fg-field"
            >
              {gemini.map((model) => (
                <option key={model.endpoint_id} value={model.endpoint_id ?? ""}>
                  {model.model}
                </option>
              ))}
            </select>
          </div>
          {/* Keyed by model so a result for one model is never shown beside another. */}
          <ProviderCredentialForm
            key={picked ?? "first"}
            keyRef="google"
            endpointId={geminiModel}
            configured={credentials.data?.find((entry) => entry.key_ref === "google")}
          />
        </div>
      </Section>

      <Section title="Other providers" about="Only for whoever wants another model or runs one.">
        <details>
          <summary className="cursor-pointer font-medium">
            Other providers, and your own model server
          </summary>
          <div className="mt-6 space-y-6">
            <AsyncState
              isPending={tiers.isPending}
              error={tiers.error}
              isEmpty={tiers.data?.tiers.length === 0}
              emptyMessage="No model tiers are configured. `config/model-tiers.yaml` defines them, and an empty registry means generation has nothing to route to."
              label="model tiers"
            >
              <ul className="divide-y divide-rule border-t border-rule" data-testid="tier-list">
                {tiers.data?.tiers.map((tier) => {
                  const status = statusLabel(tier);
                  const credential = credentials.data?.find(
                    (entry) => entry.key_ref === tier.key_ref,
                  );
                  return (
                    <li
                      key={tier.name}
                      className="space-y-3 py-5 text-sm"
                      data-testid={`tier-${tier.name}`}
                    >
                      <div className="flex flex-wrap items-baseline justify-between gap-2">
                        <h2 className="fg-h2">{tier.name}</h2>
                        {/* The words carry the state; colour only reinforces it. */}
                        <span
                          data-testid={`availability-${tier.name}`}
                          className={status.className}
                        >
                          {status.text}
                        </span>
                      </div>

                      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
                        <dt className="font-medium">Primary endpoint</dt>
                        <dd>
                          <code>{tier.primary_endpoint}</code>
                          <span className="ml-2 text-muted-foreground">
                            {tier.primary_protocol}
                          </span>
                        </dd>

                        <dt className="font-medium">Adapter</dt>
                        <dd data-testid={`protocol-${tier.name}`}>
                          {tier.protocol_supported
                            ? "This build can speak this endpoint's protocol."
                            : `This build has no adapter for ${tier.primary_protocol}. That is a gap in ForgeOps, not in your configuration — no key will make this tier work.`}
                        </dd>

                        <dt className="font-medium">Credential</dt>
                        <dd data-testid={`credential-${tier.name}`}>
                          {!tier.credential_required
                            ? "None needed. This endpoint is reached without one."
                            : tier.credential_configured
                              ? "A credential is configured. That it exists does not mean the provider accepts it."
                              : "No credential is configured, so requests to this tier are skipped and the cascade falls through to the next endpoint."}
                        </dd>

                        <dt className="font-medium">Last real call</dt>
                        <dd data-testid={`test-${tier.name}`}>
                          {tier.last_test_ok === null ? (
                            <span className="text-muted-foreground">
                              Never tested. Nothing on this page other than this line is evidence
                              that the endpoint answers.
                            </span>
                          ) : (
                            <>
                              <span
                                className={tier.last_test_ok ? "text-ink font-medium" : "text-bad"}
                              >
                                {tier.last_test_ok ? "Succeeded" : "Failed"}
                              </span>
                              {tier.last_tested_at ? (
                                <time
                                  dateTime={tier.last_tested_at}
                                  title={tier.last_tested_at}
                                  className="ml-2 text-ink-2"
                                >
                                  {onDay(tier.last_tested_at)}
                                </time>
                              ) : null}
                              {tier.last_test_detail ? (
                                <p className="mt-1 font-mono break-words">
                                  {tier.last_test_detail}
                                </p>
                              ) : null}
                            </>
                          )}
                        </dd>

                        <dt className="font-medium">Circuit breaker</dt>
                        <dd>
                          <span data-testid={`breaker-${tier.name}`} className="font-mono">
                            {tier.breaker_state}
                          </span>
                          <span className="ml-2 text-muted-foreground">
                            {BREAKER_MEANING[tier.breaker_state] ??
                              "This breaker state has no description here, so only the reported value is shown."}
                          </span>
                        </dd>
                      </dl>

                      {tier.reason ? (
                        <p className="mt-2 text-xs text-ink-2" data-testid={`reason-${tier.name}`}>
                          {tier.reason}
                        </p>
                      ) : null}

                      {/* Setting a key is only useful where an adapter exists to use it. */}
                      {tier.credential_required && tier.protocol_supported && tier.key_ref ? (
                        <ProviderCredentialForm
                          keyRef={tier.key_ref}
                          endpointId={tier.primary_endpoint}
                          configured={credential}
                        />
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </AsyncState>

            <CustomEndpointForm />
          </div>
        </details>
      </Section>

      <More title="How this works">
        <p>
          Opening this page does not probe external providers. Protocol support, key presence, and
          the last real call result are shown separately so &ldquo;never tested&rdquo; is never
          confused with &ldquo;working&rdquo;.
        </p>
      </More>
    </div>
  );
}
