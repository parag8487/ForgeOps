"use client";

/**
 * Everything a user needs to get an agent connected, on one screen, with nothing to edit.
 *
 * WHAT THIS REPLACES. Connecting required: open a terminal, cd into the source tree, know Go is
 * installed, `go build -o forgeops-agent.exe ./cmd/agent`, know to prefix `.\`, know the backend
 * URL, set an environment variable, and beat a five-minute clock. Building from source should not
 * be part of a first run at all.
 *
 * Now: download the signed binary for the detected platform, one command to put it on PATH, one
 * command to connect. Each is rendered for the user's shell and copied with a button.
 */

import { Section } from "@/components/ui/page";
import { useQuery } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";

import { api } from "@/lib/api";

import { CommandBlock } from "./CommandBlock";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { UninstallDialog } from "./UninstallDialog";
import {
  archiveName,
  connectCommand,
  detectPlatform,
  installOnPathCommand,
  PLATFORM_LABELS,
  renderCommand,
  SHELL_LABELS,
  shellsFor,
  type Platform,
  type Shell,
} from "./commands";
import { StartWithComputer, useStartWithComputer } from "./StartWithComputer";

/** What the backend reports about how to reach it. */
export interface AgentConnectionInfo {
  backend_ws_url: string;
  agent_ws_path: string;
  release_tag: string;
  download_base_url: string;
}

const PLATFORMS: readonly Platform[] = ["windows", "macos", "linux"];

/**
 * Read the connection details from the backend.
 *
 * NOT HARDCODED, and that is the point. The correct `--backend` for a deployment is a fact about
 * that deployment: the development stack answers on `BACKEND_PORT=18000`, so the value is
 * `ws://localhost:18000/api/v1/ws/agent`, and a literal in the UI would be wrong for anybody who
 * publishes on another port. The backend computes it from its own settings.
 */
export function useConnectionInfo() {
  return useQuery({
    queryKey: ["agents", "connection-info"] as const,
    queryFn: () => api.get<AgentConnectionInfo>("/agents/connection-info"),
    // The deployment's own port does not change while a screen is open.
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

export interface AgentConnectPanelProps {
  /** The pairing code, when one has been minted. Without it the commands are still shown, as a preview. */
  code?: string;
  /** The project to index. Optional: `connect` defaults to the project the code was minted for. */
  projectId?: string;
  /**
   * The project's recorded working-tree path, rendered as `--workspace`.
   *
   * WHY IT HAS TO BE PRINTED. `AGENT_WORKSPACE_ROOT` is what every path in a change set is resolved
   * against, so it decides where files are WRITTEN, not merely what is indexed. Unset, the agent falls
   * back to its current working directory — so a user who ran the printed command from their Downloads
   * folder indexed that folder, and an approved change set would have written into it. Printing the
   * path the user themselves typed on the create form keeps the human in the loop: the backend states
   * a value it was given, and the person who typed it is the person who runs the command.
   *
   * A running agent is told a folder in one case only: when the person who connected that computer hands it over to another
   * project (`TakeOver`). Otherwise anybody who can create a project could direct its writes. The agent refuses a whole disk,
   * the system and every place of keys all the same, and `AGENT_STAY_WITH_PROJECT=true` turns the hand-over off.
   */
  workspacePath?: string;
  /** Override platform detection. Used by tests, and by the picker below. */
  platform?: Platform;
}

/**
 * The platform this browser is on, read without a hydration mismatch.
 *
 * `useSyncExternalStore` rather than an effect that calls `setState`. `navigator` does not exist
 * during the server render, so reading it at render time would crash there, and reading it in an
 * effect causes the cascading render the lint rule objects to. This is the primitive built for
 * exactly this shape: a value that comes from outside React, never changes, and needs a distinct
 * answer on the server.
 *
 * The server snapshot is `linux`, because that is the one platform whose rendered command is
 * identical whether the guess was right or not — guessing towards Windows would flash `.exe` at a
 * macOS user before hydration corrected it.
 */
function usePlatform(override?: Platform): Platform {
  const detected = useSyncExternalStore(
    // Never changes for the life of the page, so there is nothing to subscribe to.
    () => () => {},
    () => detectPlatform(),
    () => "linux" as Platform,
  );
  return override ?? detected;
}

const noop = () => {};

export function AgentConnectPanel({
  code,
  projectId,
  workspacePath,
  platform,
}: AgentConnectPanelProps) {
  const info = useConnectionInfo();
  const detected = usePlatform(platform);
  const [picked, setPicked] = useState<Platform | undefined>(undefined);
  const [shell, setShell] = useState<Shell | undefined>(undefined);

  const active: Platform = picked ?? detected;
  const shells = shellsFor(active);
  const activeShell: Shell = shell !== undefined && shells.includes(shell) ? shell : shells[0];

  const always = useStartWithComputer(undefined);

  const connecting = connectCommand({
    code,
    backend: info.data?.backend_ws_url,
    projectId,
    folder: workspacePath,
    startWithComputer: always.on,
    platform: active,
    shell: activeShell,
  });

  const doctorCommand = renderCommand({
    verb: "doctor",
    platform: active,
    shell: activeShell,
    location: { kind: "on-path" },
  });

  const wipeCommand = renderCommand({
    verb: "pair",
    platform: active,
    shell: activeShell,
    location: { kind: "on-path" },
    flags: { wipe: true },
  });

  const uninstallCommand = renderCommand({
    verb: "uninstall",
    platform: active,
    shell: activeShell,
    location: { kind: "on-path" },
    flags: { force: true },
  });

  const [uninstallOpen, setUninstallOpen] = useState(false);

  return (
    <Section
      title="Connect an agent"
      about="Three steps. Every command is right for your computer and can be pasted as it is."
      data-testid="agent-connect-panel"
    >
      <div className="space-y-7">
        <div className="flex flex-wrap items-end gap-3">
          <label className="block min-w-40">
            <span className="fg-label">Platform</span>
            <select
              value={active}
              onChange={(event) => {
                setPicked(event.target.value as Platform);
                setShell(undefined);
              }}
              data-testid="platform-picker"
              className="fg-field"
            >
              {PLATFORMS.map((p) => (
                <option key={p} value={p}>
                  {PLATFORM_LABELS[p]}
                </option>
              ))}
            </select>
          </label>

          {shells.length > 1 ? (
            <label className="block min-w-40">
              <span className="fg-label">Shell</span>
              <select
                value={activeShell}
                onChange={(event) => setShell(event.target.value as Shell)}
                data-testid="shell-picker"
                className="fg-field"
              >
                {shells.map((s) => (
                  <option key={s} value={s}>
                    {SHELL_LABELS[s]}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
        </div>

        <ol className="space-y-7">
          <li className="space-y-2">
            <p className="fg-h3">1. Download the agent</p>
            <DownloadOffer info={info.data} platform={active} isPending={info.isPending} />
          </li>

          <li className="space-y-2">
            <p className="fg-h3">2. Unpack it and put it on your PATH</p>
            <CommandBlock
              command={installOnPathCommand(active, activeShell)}
              caption="Run this anywhere. It finds the archive in this folder or in your Downloads, installs it and adds it to your PATH."
              testId="install-command"
            />
          </li>

          <li className="space-y-2">
            <p className="fg-h3">3. Connect</p>
            <CommandBlock
              command={connecting}
              caption="Connects this computer, reads the project, and keeps running so that it can do what you approve."
              testId="connect-command"
            />
            {always.offered ? (
              <StartWithComputer
                id="start-with-computer"
                on={always.on}
                onChange={always.setWanted}
              />
            ) : null}
            {code === undefined ? (
              <p className="text-xs text-muted-foreground">
                Get a code above, and it is put into this command.
              </p>
            ) : null}
          </li>
        </ol>

        <details>
          <summary className="cursor-pointer font-medium">Something went wrong?</summary>
          <div className="mt-2 space-y-2">
            <div className="fg-note flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground">Agent Command Menu:</span>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    data-testid="agent-commands-dropdown"
                    className="h-7 text-xs"
                  >
                    Agent Commands ▾
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={noop} data-testid="dropdown-cmd-help">
                    Help
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={noop} data-testid="dropdown-cmd-doctor">
                    Doctor
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={noop} data-testid="dropdown-cmd-wipe">
                    Wipe
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onSelect={() => setUninstallOpen(true)}
                    data-testid="dropdown-cmd-uninstall"
                    className="text-destructive focus:text-destructive font-medium"
                  >
                    Uninstall All ForgeOps Agents
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>

            <CommandBlock
              command={doctorCommand}
              caption="Reports Docker, Kubernetes, OpenTofu, the credential store — including whether a device credential will fit in it — and the pairing state."
              testId="doctor-command"
            />
            <CommandBlock
              command={wipeCommand}
              caption="Wipes stored device credentials from this machine if previously paired to another project or encountering unauthenticated errors."
              testId="wipe-command"
            />
            <CommandBlock
              command={uninstallCommand}
              caption="Uninstalls all verified ForgeOps agents from this machine and cleans user PATH registrations."
              testId="uninstall-command"
            />
          </div>
        </details>

        <UninstallDialog
          open={uninstallOpen}
          onOpenChange={setUninstallOpen}
          platform={active}
          shell={activeShell}
          projectId={projectId}
        />
      </div>
    </Section>
  );
}

/**
 * Offer the signed archive for the detected platform.
 *
 * Both architectures are offered rather than guessed. A browser cannot reliably report whether it is
 * on arm64: Apple Silicon Macs running an Intel-emulated browser say `x86_64`, and Windows on ARM
 * reports amd64 for compatibility. Handing a user the wrong architecture produces a binary that will
 * not start, so the choice is theirs and is labelled.
 */
function DownloadOffer({
  info,
  platform,
  isPending,
}: {
  info: AgentConnectionInfo | undefined;
  platform: Platform;
  isPending: boolean;
}) {
  if (isPending) {
    return <p className="text-muted-foreground">Reading this deployment&rsquo;s release…</p>;
  }
  // GUARDED ON ABSENCE, not on the empty string. `info` can be `null` from an errored query, and an
  // individual field can be `undefined` if the response does not carry it — a deployment on an older
  // backend, or a proxy returning something unexpected. `=== ""` was true for neither, so both fell
  // through to `info.download_base_url.replace(...)` and threw, taking the whole panel down with them.
  //
  // A download offer failing must never remove the connect command beside it, which is the part the
  // user actually needs.
  if (!info?.release_tag || !info.download_base_url) {
    // Said plainly rather than linking to a guess. A download link built from a tag this deployment
    // does not pin would 404, and "the page is broken" is a worse first experience than "this
    // deployment does not offer one".
    return (
      <p data-testid="download-unavailable" className="text-muted-foreground">
        This deployment does not publish an agent download. Ask whoever operates it for the
        <code className="mx-1">forgeops-agent</code>
        binary, or build it from the repository with <code>make build-agent</code>.
      </p>
    );
  }

  const base = info.download_base_url.replace(/\/$/, "");
  return (
    <div data-testid="download-offer" className="space-y-1">
      <div className="flex flex-wrap gap-2">
        {(["amd64", "arm64"] as const).map((arch) => (
          <a
            key={arch}
            href={`${base}/${info.release_tag}/${archiveName(platform, info.release_tag, arch)}`}
            data-testid={`download-${platform}-${arch}`}
            className="rounded-md border border-border px-2 py-1 font-medium hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {PLATFORM_LABELS[platform]} {arch === "amd64" ? "Intel/AMD 64-bit" : "ARM 64-bit"}
          </a>
        ))}
      </div>
      <p className="text-muted-foreground">
        Release <code>{info.release_tag}</code>, signed with Cosign and published with a CycloneDX
        SBOM. Checksums and signatures are on the release page.
      </p>
    </div>
  );
}
