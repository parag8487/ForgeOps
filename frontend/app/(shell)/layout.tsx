// SPDX-License-Identifier: Apache-2.0
import { Tip } from "@/components/forge/Tip";
import { RunWatcher } from "@/components/forge/RunWatcher";
import { AuthBoundary } from "@/components/layout/auth-boundary";
import { BottomBar } from "@/components/layout/app-header";
import { SectionFrame } from "@/components/layout/section-nav";
import { ShellHeader } from "@/components/layout/shell-bars";
import { ProjectGuard } from "@/components/layout/project-guard";
import { RoleNotice } from "@/components/layout/role-notice";
import { CommandFinder } from "@/components/forge/CommandFinder";
import { RunSignal } from "@/components/forge/RunSignal";
import { EngineerPanel } from "@/features/engineer/EngineerPanel";
import { LiveUpdates } from "@/features/live/LiveUpdates";
import { AiLimitNotice } from "@/features/models/AiLimitNotice";

export default function ShellLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col overflow-x-clip">
      <a href="#main" className="fg-skip">
        Skip to main content
      </a>
      <ShellHeader />
      <main id="main" tabIndex={-1} className="fg-main">
        <AuthBoundary>
          <RoleNotice />
          <AiLimitNotice />
          <ProjectGuard>
            <SectionFrame>{children}</SectionFrame>
          </ProjectGuard>
        </AuthBoundary>
      </main>
      <BottomBar />
      <RunSignal />
      <RunWatcher />
      <Tip />
      <CommandFinder />
      <LiveUpdates />
      <EngineerPanel />
    </div>
  );
}
