// SPDX-License-Identifier: Apache-2.0
"use client";

import { Section } from "@/components/ui/page";
import React from "react";

/**
 * One audit record as the API renders it. A subset of `AuditEventOut`: the fields this view
 * shows, rather than all of them.
 */
export interface AuditEventUI {
  seq: number;
  id: string;
  action: string;
  actor_kind: string;
  resource_kind: string;
  resource_id: string | null;
  outcome: string;
  reason: string;
}

/**
 * The event log, rendered from whatever the caller fetched.
 *
 * This component used to hardcode two lines — `USER_APPROVE cs-101 by alice` and a policy
 * evaluation — with no props and no fetch. They were invented, and in an audit viewer of all
 * places that is the worst possible thing to invent: the feature's entire claim is that the log
 * is tamper-evident, and a fabricated row undermines it more thoroughly than a missing screen
 * would. It takes real records now, and `seq` is shown because the sequence number is what the
 * hash chain is over.
 */
export function AuditViewer({ events }: { events: AuditEventUI[] }) {
  return (
    <Section title="Audit event log" about="The newest first." wide first>
      <div className="fg-table-wrap">
        <table className="fg-table">
          <caption className="sr-only">Audit events, newest first</caption>
          <thead>
            <tr>
              <th scope="col">Seq</th>
              <th scope="col">Action</th>
              <th scope="col">Actor</th>
              <th scope="col">Resource</th>
              <th scope="col">Outcome</th>
              <th scope="col">Reason</th>
            </tr>
          </thead>
          <tbody>
            {events.map((e) => (
              <tr key={e.id}>
                <td>{e.seq}</td>
                <td>{e.action}</td>
                <td>{e.actor_kind}</td>
                <td>
                  {e.resource_kind}
                  {e.resource_id ? `/${e.resource_id}` : ""}
                </td>
                <td>{e.outcome}</td>
                <td>{e.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}
