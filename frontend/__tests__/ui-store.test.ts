import { describe, expect, it, beforeEach } from "vitest";
import { useUiStore } from "@/stores/ui-store";

describe("ui-store", () => {
  beforeEach(() => {
    useUiStore.setState({ commandPaletteOpen: false });
    localStorage.clear();
  });

  it("starts with the finder closed", () => {
    expect(useUiStore.getState().commandPaletteOpen).toBe(false);
  });

  it("setCommandPaletteOpen sets the state", () => {
    useUiStore.getState().setCommandPaletteOpen(true);
    expect(useUiStore.getState().commandPaletteOpen).toBe(true);
    useUiStore.getState().setCommandPaletteOpen(false);
    expect(useUiStore.getState().commandPaletteOpen).toBe(false);
  });

  it("contains ONLY client UI state, no server-derived data fields", () => {
    const state = useUiStore.getState();
    const stateKeys = Object.keys(state).filter(
      (k) => typeof state[k as keyof typeof state] !== "function",
    );
    expect(stateKeys).toEqual(["commandPaletteOpen"]);
  });

  it("stores nothing, so that no page comes up with the finder over it", () => {
    // It was stored once, and a page that was loaded while the finder was open opened it again.
    useUiStore.getState().setCommandPaletteOpen(true);
    expect(localStorage).toHaveLength(0);
  });
});
