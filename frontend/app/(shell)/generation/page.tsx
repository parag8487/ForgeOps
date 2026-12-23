// SPDX-License-Identifier: Apache-2.0
import { redirect } from "next/navigation";

/** Files are written as part of a deployment plan now. Old links and bookmarks end up there. */
export default function GenerationPage() {
  redirect("/deploy");
}
