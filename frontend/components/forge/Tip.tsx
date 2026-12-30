// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useState } from "react";

/** The word beside whatever carries `data-tip`, at once instead of after the second a browser waits. */
export function Tip() {
  const [tip, setTip] = useState<{ text: string; x: number; y: number } | null>(null);
  useEffect(() => {
    const over = (event: Event) => {
      const at = (event.target as Element | null)?.closest?.("[data-tip]");
      if (!at) return setTip(null);
      const box = at.getBoundingClientRect();
      const x = Math.max(70, Math.min(window.innerWidth - 70, box.left + box.width / 2));
      setTip({ text: at.getAttribute("data-tip") ?? "", x, y: box.top });
    };
    const away = () => setTip(null);
    document.addEventListener("pointerover", over);
    document.addEventListener("focusin", over);
    window.addEventListener("scroll", away, true);
    return () => {
      document.removeEventListener("pointerover", over);
      document.removeEventListener("focusin", over);
      window.removeEventListener("scroll", away, true);
    };
  }, []);
  // The same words are in the element's own label, so nobody has to be told twice.
  return tip ? (
    <div className="fg-tip" aria-hidden style={{ left: tip.x, top: tip.y }}>
      {tip.text}
    </div>
  ) : null;
}
