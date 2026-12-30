// SPDX-License-Identifier: Apache-2.0
"use client";

import { Eye } from "lucide-react";
import { useCapability } from "@/hooks/use-role";

/** Said once at the top, instead of by every button that would be refused. */
export function RoleNotice() {
  const { allowed } = useCapability("make_changes");
  if (allowed) return null;
  return (
    <p
      role="note"
      data-testid="role-notice"
      className="mb-6 flex items-start gap-2.5 rounded-xl border border-rule-2 bg-surface px-4 py-3 text-sm text-ink"
    >
      <Eye className="mt-0.5 size-4 shrink-0 text-ink-2" aria-hidden />
      <span>
        You are signed in as a viewer. You can look at everything and ask the engineer about it, and
        you cannot change anything. An administrator can give you another role.
      </span>
    </p>
  );
}
