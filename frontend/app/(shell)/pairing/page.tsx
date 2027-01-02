// SPDX-License-Identifier: Apache-2.0
"use client";

import { Button } from "@/components/ui/button";
import { More, PageHead, Section } from "@/components/ui/page";
import { Suspense, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, queryKeys } from "@/lib/api";
import { AsyncState } from "@/components/ui/async-state";
import { GovernanceRefusal } from "@/components/ui/governance-refusal";
import { ProjectPicker } from "@/components/ui/project-picker";
import { useCapability } from "@/hooks/use-role";
import { useProjectSelection } from "@/lib/current-project";
import { AgentConnectPanel } from "@/features/agent/AgentConnectPanel";
import { TakeOver } from "@/features/agent/TakeOver";
import type { ProjectPage } from "@/features/projects/types";
import { CodeCountdown } from "@/features/agent/CodeCountdown";
import { usePairingCodes } from "@/features/agent/pairing-code";
import { onDay } from "@/lib/when";

/**
 * Mirrors `DeviceRead` in `backend/src/auth/device_read_routes.py`.
 *
 * `heartbeat_fresh` is tri-state on purpose and this screen exists because of it.
 * `features/pairing/AgentPairing.tsx` displayed a fixed `SPIFFE Trust Domain: spiffe://cluster.local`
 * and the status "Connected & Attested" with no props and no fetch — a security control reported as
 * passing by a component that could not observe it. `null` here means the device has never reported,
 * which is different from `false` ("it reported, and that was too long ago"), and a boolean cannot
 * carry that difference.
 */
interface DeviceRead {
  id: string;
  project_id: string;
  status: "pending" | "active" | "policy_stale" | "revoked" | "abandoned";
  agent_version: string;
  platform: string;
  cert_serial: string | null;
  cert_fingerprint: string | null;
  cert_not_after: string | null;
  last_seq: number;
  last_seen: string | null;
  pairing_expires_at: string | null;
  revoked_at: string | null;
  created_at: string;
  seconds_since_last_seen: number | null;
  heartbeat_fresh: boolean | null;
  heartbeat_timeout_seconds: number;
}

interface DevicePage {
  devices: DeviceRead[];
  next_cursor: string | null;
}

/** What §3.7's five states mean, so the screen explains rather than colour-codes. */
const STATUS_MEANING: Record<DeviceRead["status"], string> = {
  pending: "Waiting: its code was made and not used yet.",
  active: "Connected once, and allowed to work.",
  policy_stale: "Allowed to work, but it still has older rules. It gets the new ones by itself.",
  revoked: "Removed. ForgeOps does not talk to it any more.",
  abandoned: "Its code ran out before it was used.",
};

/**
 * The page size `ProjectPicker` fetches with.
 *
 * Declared here so the query below shares the picker's cache entry exactly. A different number is a
 * different key, which would mean a second request and two lists that could disagree.
 */
const PICKER_PAGE_SIZE = 100;

/** How long ago, in the largest unit that says it. */
function spoken(seconds: number | null): string {
  const s = seconds ?? 0;
  const [n, unit] =
    s < 120
      ? [s, "second"]
      : s < 7200
        ? [Math.round(s / 60), "minute"]
        : s < 172_800
          ? [Math.round(s / 3600), "hour"]
          : [Math.round(s / 86_400), "day"];
  return `${n} ${unit}${n === 1 ? "" : "s"}`;
}

export default function PairingPage() {
  const [detailId, setDetailId] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<DeviceRead | null>(null);

  const devices = useQuery({
    queryKey: queryKeys.devices.list(),
    queryFn: () => api.get<DevicePage>("/agents/devices?limit=100"),
    // Devices heartbeat, so a stale panel is misleading in exactly the way this screen exists to
    // avoid. Refetched on an interval rather than once on mount.
    refetchInterval: 15_000,
    retry: false,
  });

  const revoke = useCapability("revoke_device");

  return (
    <div className="fg-page">
      <PageHead title="Your computers">
        A small program, the agent, runs on the computer where your project is. Connect it here, and
        see when it was last heard from.
      </PageHead>

      <Suspense fallback={null}>
        <MintPairingCode />
      </Suspense>

      <Section
        title="Connected computers"
        about="Every computer that was ever connected, and when it was last heard from."
      >
        <AsyncState
          isPending={devices.isPending}
          error={devices.error}
          isEmpty={devices.data?.devices.length === 0}
          emptyMessage="No computer is connected yet. Get a code above to connect this one."
          label="computers"
        >
          <ul className="fg-rows">
            {devices.data?.devices.map((device) => (
              <li key={device.id} className="py-6">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h3 className="fg-h3">
                    {device.platform} · {device.agent_version}
                  </h3>
                  <code className="text-xs text-muted-foreground">{device.id}</code>
                </div>

                <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
                  <dt className="font-medium">Status</dt>
                  <dd>
                    <span data-testid={`status-${device.id}`}>{device.status}</span>
                    <span className="ml-2 text-muted-foreground">
                      {STATUS_MEANING[device.status]}
                    </span>
                  </dd>

                  <dt className="font-medium">Last sign of life</dt>
                  <dd data-testid={`heartbeat-${device.id}`}>
                    {device.heartbeat_fresh === null ? (
                      // The case the old component could not express. Not "disconnected" — unobserved.
                      <span>None yet, so nobody knows whether the agent runs there.</span>
                    ) : device.heartbeat_fresh ? (
                      <span>Running: {device.seconds_since_last_seen} seconds ago.</span>
                    ) : (
                      <span>
                        Not running: {spoken(device.seconds_since_last_seen)} ago. Start the agent
                        on that computer.
                      </span>
                    )}
                  </dd>

                  <dt className="font-medium">Certificate</dt>
                  <dd>
                    {device.cert_fingerprint ? (
                      <>
                        <code className="break-all text-xs">{device.cert_fingerprint}</code>
                        {device.cert_not_after ? (
                          <span className="ml-2 text-ink-2">
                            expires{" "}
                            <time dateTime={device.cert_not_after} title={device.cert_not_after}>
                              {onDay(device.cert_not_after)}
                            </time>
                          </span>
                        ) : null}
                      </>
                    ) : (
                      <span className="text-muted-foreground">
                        None yet. It gets one when it connects.
                      </span>
                    )}
                  </dd>

                  <dt className="font-medium">Orders received</dt>
                  <dd>{device.last_seq}</dd>

                  {device.revoked_at ? (
                    <>
                      <dt className="font-medium">Removed</dt>
                      <dd>
                        <time dateTime={device.revoked_at} title={device.revoked_at}>
                          {onDay(device.revoked_at)}
                        </time>
                      </dd>
                    </>
                  ) : null}
                </dl>

                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    aria-expanded={detailId === device.id}
                    onClick={() => setDetailId((c) => (c === device.id ? null : device.id))}
                    data-testid={`device-detail-${device.id}`}
                    variant="outline"
                    size="sm"
                  >
                    {detailId === device.id ? "Hide details" : "Show details"}
                  </Button>

                  {/*
                  Removed entirely for a viewer rather than disabled, because there is nothing useful
                  a viewer can do with a revoke control — and a permanently greyed button on every row
                  is visual noise that teaches people to ignore disabled states. The reason is stated
                  once below the list instead of once per row.
                */}
                  {device.revoked_at === null && revoke.allowed ? (
                    <Button
                      type="button"
                      onClick={() => setRevoking(device)}
                      data-testid={`revoke-${device.id}`}
                      variant="outline"
                      size="sm"
                      className="text-bad"
                    >
                      Remove
                    </Button>
                  ) : null}
                </div>

                {detailId === device.id ? <DeviceDetail deviceId={device.id} /> : null}
              </li>
            ))}
          </ul>
        </AsyncState>
      </Section>

      {!revoke.allowed && revoke.reason ? (
        <p role="status" className="text-xs text-ink-2">
          {revoke.reason}
        </p>
      ) : null}

      {revoking ? (
        <RevokeDialog
          device={revoking}
          onDone={() => setRevoking(null)}
          onCancel={() => setRevoking(null)}
        />
      ) : null}

      <More title="How this works">
        <p>
          The agent tells ForgeOps every few seconds that it is there. When it stops, this page says
          when it was last heard from. A code works once, for five minutes, and ForgeOps keeps only
          a fingerprint of it.
        </p>
      </More>
    </div>
  );
}

/**
 * Mint a pairing code — the endpoint whose absence made this screen's empty state a set of
 * instructions for using curl.
 *
 * THE CODE IS SHOWN ONCE, AND THAT IS A PROPERTY OF THE SYSTEM RATHER THAN A UI CHOICE. It exists in
 * the clear in exactly one place: the body of this 201. No log line carries it, no audit row carries
 * it, and the database stores only `HMAC(pepper, code)` — so there is no endpoint that could show it
 * again, and a "reveal" control would have nothing to reveal. The component therefore says so
 * plainly, keeps it in component state that dies with the panel, and never writes it anywhere.
 *
 * It is deliberately NOT put on the clipboard automatically. A credential silently placed on the
 * clipboard is a credential in every clipboard-reading application on the machine, and the operator
 * did not ask for that.
 */
function MintPairingCode() {
  const queryClient = useQueryClient();
  // Whoever is sent here to start the agent of one project does not have to look for it again.
  const [projectId, setProjectId] = useProjectSelection();

  // The chosen project's recorded working-tree path, so the printed `connect` command can carry
  // `--workspace`. Unset, the agent falls back to its current working directory — which is what every
  // path in a change set is resolved against, so it decides where an applied change WRITES rather than
  // merely what is indexed.
  //
  // THE SAME QUERY KEY `ProjectPicker` USES, so React Query serves both from one cache entry and this
  // costs no extra request. Duplicating the key with a different page size would silently double the
  // fetch and could disagree about which projects exist.
  const projects = useQuery({
    queryKey: queryKeys.projects.list(PICKER_PAGE_SIZE),
    queryFn: () => api.get<ProjectPage>(`/projects?limit=${PICKER_PAGE_SIZE}`),
    retry: false,
  });
  const selectedProjectPath = projects.data?.projects?.find((p) => p.id === projectId)?.path;
  // The same code the engineer shows, because a new one would make it worthless.
  const codes = usePairingCodes();
  const issued = codes.codes[projectId] ?? null;
  const { allowed, reason } = useCapability("mint_pairing_code");

  const mint = useMutation({
    mutationFn: () => codes.mint(projectId),
    // A pending device row now exists, so the list below is stale.
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.devices.all }),
  });

  if (!allowed) {
    return (
      <Section title="Connect a computer" first>
        <p className="text-sm text-ink-2">{reason}</p>
      </Section>
    );
  }

  return (
    <>
      <Section
        title="Connect a computer"
        about="A code connects one computer to one project. It works for five minutes."
        first
      >
        <div className="space-y-5">
          <ProjectPicker value={projectId} onChange={setProjectId} id="pairing-project" />
          <TakeOver projectId={projectId} />

          <Button
            type="button"
            onClick={() => mint.mutate()}
            disabled={projectId === "" || mint.isPending}
            data-testid="mint-code"
          >
            {mint.isPending ? "Getting it…" : "Get a code"}
          </Button>

          {issued ? (
            <div
              // `role="alert"` and `aria-live="assertive"`: this is shown once and cannot be recovered, so
              // a screen-reader user must hear it now rather than on next focus.
              role="alert"
              aria-live="assertive"
              data-testid="pairing-code"
              className="fg-note space-y-2"
            >
              <p className="text-sm font-semibold">Copy this now. It is shown only once.</p>
              <p className="font-mono text-2xl tracking-widest" data-testid="pairing-code-value">
                {issued.code}
              </p>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
                <dt className="font-medium">For</dt>
                <dd>
                  <code>{issued.device_id}</code>
                </dd>
              </dl>
              <p className="text-xs text-muted-foreground">
                ForgeOps has not saved it and cannot show it again. If you lose it, get a new one.
              </p>
              <CodeCountdown
                expiresAt={issued.expires_at}
                onRemint={() => mint.mutate()}
                isReminting={mint.isPending}
              />
            </div>
          ) : null}
        </div>
      </Section>

      {/* The whole connect flow, with every command correct for the reader's platform.
       *
       * Rendered whether or not a code exists: a user can download the binary and put it on PATH
       * before minting, which is what makes the five-minute window comfortable instead of a race.
       * That ordering is the actual fix for code expiry — the countdown only tells you about it. */}
      <AgentConnectPanel
        code={issued?.code}
        projectId={projectId === "" ? undefined : projectId}
        workspacePath={selectedProjectPath}
      />

      <GovernanceRefusal error={codes.error} action="get a code" />
    </>
  );
}

/**
 * Re-read one device from `GET /api/v1/agents/devices/{id}`.
 *
 * `queryKeys.devices.detail` existed and was unused, and so was the route. Worth having beside the
 * list rather than instead of it: the list is polled on an interval, and after a revoke or a pairing
 * an operator wants to know the state of ONE device right now rather than waiting up to fifteen
 * seconds for the next poll of all of them.
 */
function DeviceDetail({ deviceId }: { deviceId: string }) {
  const device = useQuery({
    queryKey: queryKeys.devices.detail(deviceId),
    queryFn: () => api.get<DeviceRead>(`/agents/devices/${deviceId}`),
    retry: false,
  });

  return (
    <div className="mt-3 border-t border-border pt-3">
      <AsyncState isPending={device.isPending} error={device.error} label="this computer">
        {device.data ? (
          <dl
            data-testid={`device-detail-panel-${deviceId}`}
            className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs"
          >
            <dt className="font-medium">Project</dt>
            <dd>
              <code>{device.data.project_id}</code>
            </dd>
            <dt className="font-medium">First connected</dt>
            <dd>
              <time dateTime={device.data.created_at} title={device.data.created_at}>
                {onDay(device.data.created_at)}
              </time>
            </dd>
            <dt className="font-medium">Certificate number</dt>
            <dd>
              <code>{device.data.cert_serial ?? "none yet"}</code>
            </dd>
            <dt className="font-medium">Code works until</dt>
            <dd>
              {device.data.pairing_expires_at ? (
                <time
                  dateTime={device.data.pairing_expires_at}
                  title={device.data.pairing_expires_at}
                >
                  {onDay(device.data.pairing_expires_at)}
                </time>
              ) : (
                "used already"
              )}
            </dd>
            <dt className="font-medium">Orders received</dt>
            <dd>{device.data.last_seq}</dd>
          </dl>
        ) : null}
      </AsyncState>
    </div>
  );
}

/** Revoke a device. ADMIN only, and the reason is required for the same NFR-14 reason as elsewhere. */
function RevokeDialog({
  device,
  onDone,
  onCancel,
}: {
  device: DeviceRead;
  onDone: () => void;
  onCancel: () => void;
}) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");

  const revoke = useMutation({
    mutationFn: () => api.deleteWith<void>(`/agents/${device.id}`, { reason: reason.trim() }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.devices.all });
      onDone();
    },
  });

  return (
    <section aria-labelledby="revoke-heading" className="fg-note is-bad space-y-3">
      <h2 id="revoke-heading" className="fg-h2">
        Remove {device.platform} · {device.agent_version}
      </h2>
      <p className="text-xs text-muted-foreground">
        ForgeOps stops talking to this computer at once, even in the middle of its work. To connect
        it again you need a new code.
      </p>
      <div>
        <label htmlFor="revoke-reason" className="fg-label">
          Reason
        </label>
        <input
          id="revoke-reason"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          required
          maxLength={500}
          aria-describedby="revoke-reason-help"
          className="fg-field"
        />
        <p id="revoke-reason-help" className="mt-1 text-xs text-muted-foreground">
          It is written into the audit log, so that somebody can still understand it in half a year.
        </p>
      </div>
      <div className="flex gap-3">
        <Button
          type="button"
          onClick={() => revoke.mutate()}
          disabled={reason.trim() === "" || revoke.isPending}
          data-testid="confirm-revoke"
          variant="destructive"
          size="sm"
        >
          {revoke.isPending ? "Removing…" : "Remove this computer"}
        </Button>
        <Button type="button" onClick={onCancel} variant="outline" size="sm">
          Cancel
        </Button>
      </div>
      <GovernanceRefusal error={revoke.error} action="remove this computer" />
    </section>
  );
}
