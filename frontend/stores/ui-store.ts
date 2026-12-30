// SPDX-License-Identifier: Apache-2.0
import { create } from "zustand";

interface UiState {
  commandPaletteOpen: boolean;
  setCommandPaletteOpen: (open: boolean) => void;
}

/**
 * Client-only UI state. Never holds server data, which belongs in TanStack Query. Nothing here is stored: it was, and a
 * page loaded while the finder was open came up with the finder over it.
 */
export const useUiStore = create<UiState>()((set) => ({
  commandPaletteOpen: false,
  setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),
}));
