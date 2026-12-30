// SPDX-License-Identifier: Apache-2.0
import Link from "next/link";
import { Button } from "@/components/ui/button";

export default function NotFound() {
  return (
    <div className="mx-auto flex min-h-[60vh] w-full max-w-xl flex-col items-start justify-center gap-4 px-6">
      <h1 className="fg-page-title">Page not found</h1>
      <p className="text-ink-2">
        There is nothing at this address. It may have been deleted, or the link is wrong.
      </p>
      <Button asChild>
        <Link href="/">Go to the dashboard</Link>
      </Button>
    </div>
  );
}
