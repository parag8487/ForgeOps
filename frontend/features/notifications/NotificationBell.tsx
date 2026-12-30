// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * §2.6's bell and preferences.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, queryKeys } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export type DeliveryOutcome = { delivered: boolean; detail: string };

export type Notification = {
  id: string;
  kind: string;
  subject: string;
  body: string;
  resource_kind: string | null;
  resource_id: string | null;
  delivery: Record<string, DeliveryOutcome>;
  read_at: string | null;
  created_at: string | null;
};

type NotificationList = { notifications: Notification[]; unread: number; kinds: string[] };

export type Preference = {
  channel: string;
  kind: string;
  enabled: boolean;
  /** Whether a webhook or address is set. Never the value. */
  target_configured: boolean;
};

type PreferenceList = { preferences: Preference[]; channels: string[]; kinds: string[] };

/** A sentence describing where one notification actually got to. */
export function deliverySentence(delivery: Record<string, DeliveryOutcome>): string {
  const entries = Object.entries(delivery);
  if (entries.length === 0) return "no channel was configured, so this was only recorded here";
  const delivered = entries.filter(([, outcome]) => outcome.delivered).map(([channel]) => channel);
  const failed = entries.filter(([, outcome]) => !outcome.delivered).map(([channel]) => channel);
  if (failed.length === 0) return `delivered to ${delivered.join(", ")}`;
  if (delivered.length === 0) return `delivered nowhere; ${failed.join(", ")} failed`;
  return `delivered to ${delivered.join(", ")}; ${failed.join(", ")} failed`;
}

export function NotificationBell({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);

  const list = useQuery<NotificationList>({
    queryKey: queryKeys.notifications.list(projectId),
    queryFn: () => api.get<NotificationList>(`/projects/${projectId}/notifications`),
  });

  const markRead = useMutation<unknown, Error, string>({
    mutationFn: (id) => api.post(`/projects/${projectId}/notifications/${id}/read`, {}),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.notifications.all });
    },
  });

  const unread = list.data?.unread ?? 0;

  return (
    <div data-testid="notification-bell" className="mb-8 space-y-4">
      <Button
        type="button"
        variant="outline"
        size="sm"
        data-testid="bell-toggle"
        onClick={() => setOpen(!open)}
        className="flex items-center gap-2"
      >
        <span>Notifications</span>
        {list.isLoading ? (
          <span data-testid="bell-count-unknown" className="fg-tag">
            checking
          </span>
        ) : list.isError ? (
          <span data-testid="bell-count-error" className="fg-tag">
            error
          </span>
        ) : (
          <span data-testid="bell-count" className="fg-tag">
            {unread} unread
          </span>
        )}
      </Button>

      {open && (
        <Card data-testid="bell-dropdown">
          <CardHeader>
            <CardTitle>Project Notifications</CardTitle>
          </CardHeader>
          <CardContent>
            {list.isError ? (
              <p data-testid="bell-error" role="alert" className="text-sm text-destructive">
                The notifications could not be read. This is not the same as there being none.
              </p>
            ) : (list.data?.notifications.length ?? 0) === 0 ? (
              <p data-testid="bell-empty" className="text-sm text-muted-foreground">
                Nothing has been raised for this project.
              </p>
            ) : (
              <ul data-testid="bell-list" className="divide-y divide-border space-y-3">
                {list.data?.notifications.map((notification) => (
                  <li
                    key={notification.id}
                    data-testid={`bell-item-${notification.id}`}
                    className="pt-3 first:pt-0 space-y-1.5"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <strong className="text-sm font-medium">{notification.subject}</strong>
                      {notification.read_at === null && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          data-testid={`bell-read-${notification.id}`}
                          onClick={() => markRead.mutate(notification.id)}
                          className="h-7 text-xs text-primary"
                        >
                          mark read
                        </Button>
                      )}
                    </div>
                    <p className="text-xs text-muted-foreground">{notification.body}</p>
                    <div className="text-xs text-muted-foreground font-mono">
                      <span data-testid={`bell-delivery-${notification.id}`}>
                        {deliverySentence(notification.delivery)}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export function NotificationPreferences({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const [target, setTarget] = useState("");
  const [channel, setChannel] = useState("slack");
  const [kind, setKind] = useState("deploy_failed");
  const [message, setMessage] = useState<string | null>(null);

  const preferences = useQuery<PreferenceList>({
    queryKey: queryKeys.notifications.preferences(projectId),
    queryFn: () => api.get<PreferenceList>(`/projects/${projectId}/notifications/preferences`),
  });

  const save = useMutation<unknown, Error, Preference & { target: string | null }>({
    mutationFn: (body) =>
      api.put(`/projects/${projectId}/notifications/preferences`, {
        channel: body.channel,
        kind: body.kind,
        enabled: body.enabled,
        target: body.target,
      }),
    onSuccess: () => {
      setMessage("saved");
      setTarget("");
      void queryClient.invalidateQueries({ queryKey: queryKeys.notifications.all });
    },
  });

  return (
    <Card aria-label="Notification preferences" data-testid="notification-preferences">
      <CardHeader>
        <CardTitle>Notification channels</CardTitle>
        <CardDescription data-testid="preferences-credential-note">
          A webhook URL is a credential, so it is never shown again after it is saved — only whether
          one is set.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        <form className="space-y-4" onSubmit={(event) => event.preventDefault()}>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="pref-channel" className="fg-label">
                Channel
              </label>
              <select
                id="pref-channel"
                data-testid="pref-channel"
                value={channel}
                onChange={(event) => setChannel(event.target.value)}
                className="fg-field"
              >
                {(preferences.data?.channels ?? ["in_app", "slack", "discord", "email"]).map(
                  (name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ),
                )}
              </select>
            </div>

            <div>
              <label htmlFor="pref-kind" className="fg-label">
                When
              </label>
              <select
                id="pref-kind"
                data-testid="pref-kind"
                value={kind}
                onChange={(event) => setKind(event.target.value)}
                className="fg-field"
              >
                {(preferences.data?.kinds ?? []).map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {channel !== "in_app" && (
            <div>
              <label htmlFor="pref-target" className="fg-label">
                Webhook URL or address
              </label>
              <input
                id="pref-target"
                data-testid="pref-target"
                value={target}
                onChange={(event) => setTarget(event.target.value)}
                placeholder="https://hooks.slack.com/services/..."
                className="fg-field font-mono"
              />
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Button
              type="button"
              data-testid="pref-save"
              disabled={save.isPending || (channel !== "in_app" && target.trim() === "")}
              onClick={() =>
                save.mutate({
                  channel,
                  kind,
                  enabled: true,
                  target_configured: true,
                  target: target || null,
                })
              }
              className="px-4 py-2 font-medium"
            >
              {save.isPending ? "Saving…" : "Enable"}
            </Button>
            {channel !== "in_app" && target.trim() === "" && (
              <span data-testid="pref-target-required" className="text-xs text-ink-2">
                this channel needs somewhere to deliver
              </span>
            )}
            {message && (
              <span data-testid="pref-message" className="fg-tag">
                {message}
              </span>
            )}
          </div>
        </form>

        <div className="space-y-3">
          <h3 className="fg-h3">Configured channels</h3>
          {preferences.data && (
            <ul data-testid="pref-list" className="fg-rows">
              {preferences.data.preferences.length === 0 ? (
                <li className="py-3 text-ink-2">
                  No channels are configured, so notifications are recorded here only.
                </li>
              ) : (
                preferences.data.preferences.map((preference) => (
                  <li
                    key={`${preference.channel}-${preference.kind}`}
                    className="fg-row justify-between"
                  >
                    <div className="flex items-center gap-2">
                      <strong className="font-mono">{preference.channel}</strong>
                      <span className="text-muted-foreground">on {preference.kind}</span>
                    </div>
                    <div className="flex items-center gap-2">
                      <Badge variant={preference.enabled ? "success" : "outline"}>
                        {preference.enabled ? "enabled" : "disabled"}
                      </Badge>
                      <span
                        data-testid={`pref-target-${preference.channel}-${preference.kind}`}
                        className="fg-tag"
                      >
                        {preference.target_configured ? "target configured" : "no target set"}
                      </span>
                    </div>
                  </li>
                ))
              )}
            </ul>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
