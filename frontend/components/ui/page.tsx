// SPDX-License-Identifier: Apache-2.0
import { useId } from "react";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { cn } from "@/lib/utils";

/**
 * What every page is made of, so that a person who knows one page knows all of them: a head that says what it is and has
 * the one main action at its right, then sections with their topic at the left and what belongs to it at the right.
 */

export function PageHead({
  title,
  children,
  actions,
  back,
  aside,
  id,
}: {
  title: React.ReactNode;
  id?: string;
  /** One or two sentences. */
  children?: React.ReactNode;
  actions?: React.ReactNode;
  back?: { href: string; label: string };
  /** A state beside the title. */
  aside?: React.ReactNode;
}) {
  return (
    <header className="fg-head">
      {back ? <BackLink {...back} /> : null}
      <div className="flex flex-wrap items-start justify-between gap-x-8 gap-y-4">
        <div className="min-w-0 flex-1 basis-80">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <h1 id={id} className="fg-page-title">
              {title}
            </h1>
            {aside}
          </div>
          {children ? <div className="fg-lead">{children}</div> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
    </header>
  );
}

export function BackLink({ href, label }: { href: string; label: string }) {
  return (
    <Link href={href} className="fg-back">
      <ArrowLeft className="size-4" aria-hidden /> {label}
    </Link>
  );
}

export function Section({
  title,
  about,
  actions,
  wide = false,
  first = false,
  id,
  children,
  className,
  ...rest
}: {
  title: React.ReactNode;
  about?: React.ReactNode;
  actions?: React.ReactNode;
  /** The topic above and the whole width below it, for lists and tables. */
  wide?: boolean;
  /** Directly below the head, which has its own space. */
  first?: boolean;
  id?: string;
  children: React.ReactNode;
  className?: string;
} & Omit<React.HTMLAttributes<HTMLElement>, "title">) {
  const heading = useId();
  return (
    <section
      id={id}
      aria-labelledby={rest["aria-label"] ? undefined : heading}
      className={cn("fg-section", wide && "is-wide", first && "is-first", className)}
      {...rest}
    >
      <div className="fg-section-head">
        <div className="min-w-0">
          <h2 id={heading} className="fg-h2">
            {title}
          </h2>
          {about ? <div className="fg-about">{about}</div> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      <div className="min-w-0">{children}</div>
    </section>
  );
}

/** Lines of a list. Each is a title with what there is to say about it, and at the right what can be done. */
export function Rows({ className, ...props }: React.HTMLAttributes<HTMLUListElement>) {
  return <ul className={cn("fg-rows", className)} {...props} />;
}

export function Row({
  title,
  children,
  meta,
  actions,
  className,
  ...rest
}: {
  title: React.ReactNode;
  children?: React.ReactNode;
  /** Short and quiet, before the actions: when, how much, how many. */
  meta?: React.ReactNode;
  actions?: React.ReactNode;
} & Omit<React.LiHTMLAttributes<HTMLLIElement>, "title">) {
  return (
    <li className={cn("fg-row", className)} {...rest}>
      <div className="min-w-0 flex-1 basis-64">
        <div className="fg-row-title">{title}</div>
        {children ? <div className="fg-row-text">{children}</div> : null}
      </div>
      {meta ? <div className="fg-row-meta">{meta}</div> : null}
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </li>
  );
}

/** Nothing there yet: what would be here, and the way to get it. */
export function Empty({
  title,
  children,
  action,
  className,
  ...rest
}: {
  title: React.ReactNode;
  children?: React.ReactNode;
  action?: React.ReactNode;
} & Omit<React.HTMLAttributes<HTMLDivElement>, "title">) {
  return (
    <div className={cn("fg-empty", className)} {...rest}>
      <p className="font-medium text-ink">{title}</p>
      {children ? <div className="mt-1 max-w-[58ch] text-ink-2">{children}</div> : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function Facts({
  items,
  className,
}: {
  items: readonly { label: React.ReactNode; value: React.ReactNode }[];
  className?: string;
}) {
  return (
    <dl className={cn("fg-facts", className)}>
      {items.map((item, index) => (
        <div key={index}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Long explanations stay out of the way until somebody wants them. */
export function More({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="fg-more">
      <summary>{title}</summary>
      <div className="mt-3 max-w-[65ch] space-y-3 text-sm text-ink-2">{children}</div>
    </details>
  );
}
