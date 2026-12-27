// SPDX-License-Identifier: Apache-2.0
import { create } from "zustand";
import { api } from "@/lib/api";

export interface PairingCode {
  code: string;
  device_id: string;
  expires_at: string;
}

interface State {
  /** The newest code of each project. In memory only: it is stored nowhere, and gone when the page is loaded again. */
  codes: Record<string, PairingCode>;
  minting: string;
  error: unknown;
  mint: (projectId: string) => Promise<void>;
}

/**
 * The pairing codes of this page. One place for them, because a new code makes the one before it worthless: the Pairing page
 * and the engineer have to show the same one.
 */
export const usePairingCodes = create<State>()((set, get) => ({
  codes: {},
  minting: "",
  error: null,
  mint: async (projectId) => {
    if (!projectId || get().minting === projectId) return;
    set({ minting: projectId, error: null });
    try {
      const made = await api.post<PairingCode>("/agents/pairing-codes", { project_id: projectId });
      set((now) => ({ codes: { ...now.codes, [projectId]: made } }));
    } catch (error) {
      set({ error });
    } finally {
      set({ minting: "" });
    }
  },
}));

/** Whether a code can still be typed into a terminal in time. */
export function stillGood(code: PairingCode | undefined, spare = 20_000): boolean {
  return code !== undefined && Date.parse(code.expires_at) - Date.now() > spare;
}
