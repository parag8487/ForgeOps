// SPDX-License-Identifier: Apache-2.0
import { redirect } from "next/navigation";

/** An automatic deployment starts from the same plan as a manual one, so it starts on the same page. */
export default async function AutonomousDeployPage({
  params,
}: {
  params: Promise<{ projectId: string }>;
}) {
  const { projectId } = await params;
  redirect(`/projects/${projectId}/deploy?mode=automatic`);
}
