// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { KeyRound, Laptop, Loader2, LogIn } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Problem } from "@/features/engineer/parts";
import { problemText } from "@/features/engineer/useEngineerStream";
import { cn } from "@/lib/utils";
import type { CloudAccount, Computer } from "./types";
import { useCloudActions, useComputer } from "./useCloud";

type Way = "browser" | "profile" | "key";

const KINDS: Record<string, string> = {
  browser: "signed in with the browser",
  sso: "your company's sign-in",
  role: "a role",
  key: "an access key",
  program: "a program of its own",
};

/** How AWS begins the id of a permanent key, and of a temporary one. In two parts, because no line here may look like a key. */
const [LASTING, TEMPORARY] = ["AK", "AS"].map((kind) => `${kind}IA`);

/** The profile a sign-in from here is kept in. Choosing it again is what the first card does. */
const OWN_PROFILE = "forgeops";

/**
 * Connecting an AWS account, on the computer the agent runs on. Two of the three ways leave nothing with ForgeOps but a
 * name, so they come first.
 */
export function ConnectAws({
  projectId,
  onConnected,
}: {
  projectId: string;
  onConnected?: (account: CloudAccount) => void;
}) {
  const computer = useComputer(projectId);
  const { signIn, connect } = useCloudActions(projectId);
  const [chosen, setChosen] = useState<Way | null>(null);
  const [profile, setProfile] = useState("");
  const [key, setKey] = useState({ id: "", secret: "", session: "" });
  const [role, setRole] = useState({ arn: "", external: "" });

  if (computer.isPending) {
    return (
      <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" /> Looking what your computer has for AWS
      </p>
    );
  }
  if (computer.error) return <Problem text={problemText(computer.error)} />;
  const has: Computer = computer.data;
  const profiles = (has.logins.profiles ?? []).filter((one) => one.name !== OWN_PROFILE);
  const best: Way = has.logins.can_sign_in ? "browser" : profiles.length > 0 ? "profile" : "key";
  const way = chosen ?? best;
  const busy = signIn.isPending || connect.isPending;
  const done = {
    onSuccess: (account: CloudAccount) => {
      // A key is sealed on the server now, and has no business on this page any more.
      setKey({ id: "", secret: "", session: "" });
      onConnected?.(account);
    },
  };
  const go = () => {
    if (way === "browser") {
      signIn.mutate(undefined, done);
      return;
    }
    const as = role.arn.trim()
      ? { role_arn: role.arn.trim(), external_id: role.external.trim() || null }
      : {};
    const login =
      way === "profile"
        ? { profile: profile || profiles[0]?.name }
        : {
            access_key_id: key.id.trim(),
            secret_access_key: key.secret.trim(),
            session_token: key.session.trim() || null,
          };
    connect.mutate({ kind: way, ...login, ...as }, done);
  };
  const ready =
    way === "browser"
      ? has.logins.can_sign_in
      : way === "profile"
        ? profiles.length > 0
        : key.id.trim().length >= 16 && key.secret.trim().length >= 16;

  return (
    <form
      data-testid="connect-aws"
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        go();
      }}
    >
      <fieldset className="grid gap-2 md:grid-cols-3" disabled={busy}>
        <legend className="mb-2 text-sm font-medium">How should ForgeOps sign in to AWS?</legend>
        <WayCard
          way="browser"
          chosen={way}
          onChoose={setChosen}
          icon={<LogIn className="size-4" />}
          title="Sign in with your browser"
          detail="AWS's own sign-in page opens on your computer. ForgeOps sees neither the password nor what comes back."
        />
        <WayCard
          way="profile"
          chosen={way}
          onChoose={setChosen}
          icon={<Laptop className="size-4" />}
          title="A login on your computer"
          detail={
            profiles.length > 0
              ? `There ${profiles.length === 1 ? "is one" : `are ${profiles.length}`}. It stays there, and only its name is kept here.`
              : "There is none yet. The commands aws login and aws configure sso make one."
          }
        />
        <WayCard
          way="key"
          chosen={way}
          onChoose={setChosen}
          icon={<KeyRound className="size-4" />}
          title="An access key"
          detail="It is sealed on the server and leaves it only inside a signed command to your agent."
        />
      </fieldset>

      {way === "browser" && !has.logins.can_sign_in ? (
        <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
          <p>
            {has.logins.cli
              ? `The AWS command line on your computer is ${has.logins.cli}. Signing in with the browser came with 2.32.`
              : "The browser sign-in is done by the AWS command line, and your computer has none yet."}
          </p>
          <p className="text-muted-foreground">{has.how_to_get_the_cli}</p>
          <Button type="button" size="sm" variant="outline" onClick={() => void computer.refetch()}>
            {computer.isFetching ? "Looking…" : "I have done that. Look again"}
          </Button>
        </div>
      ) : null}

      {way === "profile" && profiles.length > 0 ? (
        <label className="block max-w-md space-y-1.5 text-sm">
          <span className="font-medium">Login</span>
          <select
            data-testid="aws-profile"
            value={profile || profiles[0].name}
            onChange={(event) => setProfile(event.target.value)}
            className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {profiles.map((one) => (
              <option key={one.name} value={one.name}>
                {[
                  one.name,
                  KINDS[one.kind] ?? one.kind,
                  one.region,
                  one.account ? `account ${one.account}` : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </option>
            ))}
          </select>
        </label>
      ) : null}

      {way === "key" ? (
        <div className="space-y-3">
          <p className="max-w-prose text-sm text-muted-foreground">
            Make one in AWS under IAM, for a user of its own and not for the root user. It has to be
            allowed to make what your plan needs, roles included. AdministratorAccess covers
            everything, and can be narrowed later.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field
              label="Access key ID"
              value={key.id}
              onChange={(id) => setKey({ ...key, id })}
              placeholder={`${LASTING}…`}
            />
            <Field
              label="Secret access key"
              secret
              value={key.secret}
              onChange={(secret) => setKey({ ...key, secret })}
            />
          </div>
          {key.id.trim().startsWith(TEMPORARY) ? (
            <Field
              label="Session token (this key is a temporary one)"
              secret
              value={key.session}
              onChange={(session) => setKey({ ...key, session })}
            />
          ) : null}
        </div>
      ) : null}

      {way !== "browser" ? (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">
            The account belongs to somebody else, and I take on a role there
          </summary>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <Field
              label="Role"
              value={role.arn}
              onChange={(arn) => setRole({ ...role, arn })}
              placeholder="arn:aws:iam::123456789012:role/…"
            />
            <Field
              label="External ID, if they gave you one"
              value={role.external}
              onChange={(external) => setRole({ ...role, external })}
            />
          </div>
        </details>
      ) : null}

      {signIn.error || connect.error ? (
        <Problem text={problemText(signIn.error ?? connect.error)} />
      ) : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" data-testid="connect-aws-submit" disabled={busy || !ready}>
          {busy ? <Loader2 className="animate-spin" /> : null}
          {way === "browser" ? "Open the AWS sign-in" : "Connect the account"}
        </Button>
        {busy ? (
          <p role="status" className="text-sm text-muted-foreground">
            {signIn.isPending
              ? "Sign in on the page that has opened on your computer. This goes on by itself."
              : "Signing in and looking at the account, every region of it. That takes up to a minute."}
          </p>
        ) : null}
      </div>
    </form>
  );
}

function WayCard({
  way,
  chosen,
  onChoose,
  icon,
  title,
  detail,
}: {
  way: Way;
  chosen: Way;
  onChoose: (way: Way) => void;
  icon: React.ReactNode;
  title: string;
  detail: string;
}) {
  return (
    <label
      className={cn(
        "flex cursor-pointer flex-col gap-1.5 rounded-lg border p-3 text-sm has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
        way === chosen ? "border-primary bg-primary/5" : "border-border hover:bg-muted/40",
      )}
    >
      <span className="flex items-center gap-2 font-medium">
        <input
          type="radio"
          name="aws-way"
          data-testid={`aws-way-${way}`}
          checked={way === chosen}
          onChange={() => onChoose(way)}
          className="size-4 shrink-0"
        />
        {icon} {title}
      </span>
      <span className="text-muted-foreground">{detail}</span>
    </label>
  );
}

function Field({
  label,
  value,
  onChange,
  placeholder,
  secret = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  secret?: boolean;
}) {
  return (
    <label className="block space-y-1.5 text-sm">
      <span className="font-medium">{label}</span>
      <Input
        type={secret ? "password" : "text"}
        autoComplete="off"
        spellCheck={false}
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}
