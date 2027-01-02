// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useSyncExternalStore } from "react";
import Link from "next/link";
import { problemText } from "@/features/engineer/useEngineerStream";
import { useConnectionInfo } from "./AgentConnectPanel";
import { CommandBlock } from "./CommandBlock";
import { connectCommand, detectPlatform, type Platform } from "./commands";
import { StartWithComputer, useStartWithComputer } from "./StartWithComputer";
import { stillGood, usePairingCodes } from "./pairing-code";

/**
 * The one command that connects this computer to a project, complete, with a code in it. The code is made here and renewed
 * before it runs out, so whatever is copied works.
 */
export function ConnectCommand({
  projectId,
  folder,
  installed,
  version,
}: {
  projectId: string;
  folder: string;
  installed: boolean;
  /** Of the agent that was seen here last. */
  version?: string;
}) {
  const info = useConnectionInfo();
  const code = usePairingCodes((state) => state.codes[projectId]);
  const error = usePairingCodes((state) => state.error);
  const mint = usePairingCodes((state) => state.mint);
  const platform = useSyncExternalStore(
    () => () => {},
    () => detectPlatform(),
    () => "linux" as Platform,
  );
  const always = useStartWithComputer(installed ? version : undefined);
  useEffect(() => {
    const renew = () => {
      if (!stillGood(usePairingCodes.getState().codes[projectId])) void mint(projectId);
    };
    renew();
    const timer = setInterval(renew, 5000);
    return () => clearInterval(timer);
  }, [projectId, mint]);

  if (error) {
    return (
      <p role="alert" className="text-xs text-destructive">
        {problemText(error)}
      </p>
    );
  }
  const backend = info.data?.backend_ws_url;
  if (!code || !backend) {
    return <p className="text-xs text-muted-foreground">Making a code for your computer…</p>;
  }
  return (
    <div className="space-y-2">
      <CommandBlock
        command={connectCommand({
          code: code.code,
          backend,
          projectId,
          folder,
          platform,
          startWithComputer: always.on,
        })}
        testId="job-connect-command"
      />
      {always.offered ? (
        <StartWithComputer id={`start-${projectId}`} on={always.on} onChange={always.setWanted} />
      ) : null}
      {installed ? null : (
        <p className="text-xs text-muted-foreground">
          For the first time on this computer?{" "}
          <Link
            href={`/pairing?project=${projectId}`}
            className="font-medium underline underline-offset-4"
          >
            Download the agent first
          </Link>
          .
        </p>
      )}
    </div>
  );
}
