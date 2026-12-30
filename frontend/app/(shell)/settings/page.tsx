// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { SETTINGS_GROUPS } from "@/components/layout/nav-routes";
import { PageHead, Section } from "@/components/ui/page";
import { useAccounts } from "@/features/cloud/useCloud";
import { useModels } from "@/features/engineer/parts";
import { api, queryKeys } from "@/lib/api";

/** What is set up and what is not. A state is said only when the server answered. Otherwise the line has none. */
function useStates(): Record<string, string | null> {
  const models = useModels();
  const accounts = useAccounts();
  const devices = useQuery({
    queryKey: queryKeys.devices.list(),
    queryFn: () =>
      api.get<{ devices: { status: string; heartbeat_fresh: boolean | null }[] }>(
        "/agents/devices?limit=100",
      ),
    retry: false,
  });
  const github = useConnected("github", queryKeys.integrations.github());
  const vercel = useConnected("vercel", queryKeys.integrations.vercel());
  const cloudflare = useConnected("cloudflare", queryKeys.integrations.cloudflare());

  const online = devices.data?.devices.filter((one) => one.heartbeat_fresh === true).length;
  const answers = [github, vercel, cloudflare];
  const connected = [
    github ? "GitHub" : null,
    vercel ? "Vercel" : null,
    cloudflare ? "Cloudflare" : null,
    accounts.data && accounts.data.accounts.length > 0 ? "AWS" : null,
  ].filter((name) => name !== null);
  const allAnswered = answers.every((one) => one !== undefined) && accounts.isSuccess;

  return {
    "/models": !models.data
      ? null
      : models.data.some((model) => model.available)
        ? "A model is ready"
        : "Needs a key",
    "/pairing":
      online === undefined
        ? null
        : online === 0
          ? "No agent is running"
          : `${online} ${online === 1 ? "agent is" : "agents are"} running`,
    "/settings/integrations":
      connected.length > 0 ? connected.join(", ") : allAnswered ? "Nothing connected" : null,
  };
}

function useConnected(name: string, queryKey: readonly unknown[]): boolean | undefined {
  return useQuery({
    queryKey,
    queryFn: () => api.get<{ connected: boolean }>(`/integrations/${name}`),
    retry: false,
  }).data?.connected;
}

export default function SettingsPage() {
  const states = useStates();
  return (
    <div className="fg-page">
      <PageHead title="Settings">
        What ForgeOps needs to work for you, and the rules it keeps to.
      </PageHead>
      {SETTINGS_GROUPS.map((group) => (
        <Section key={group.label} title={group.label} wide>
          <ul className="fg-rows">
            {group.items.map((item) => (
              <li key={item.href}>
                <Link href={item.href} className="fg-row fg-row-link">
                  <span className="min-w-0 flex-1 basis-64">
                    <span className="fg-row-title block">{item.label}</span>
                    <span className="fg-row-text block">{item.about}</span>
                  </span>
                  {states[item.href] ? (
                    <span className="fg-row-meta" data-testid={`state-${item.href}`}>
                      {states[item.href]}
                    </span>
                  ) : null}
                  <ChevronRight className="size-4 shrink-0 text-ink-2" aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
        </Section>
      ))}
    </div>
  );
}
