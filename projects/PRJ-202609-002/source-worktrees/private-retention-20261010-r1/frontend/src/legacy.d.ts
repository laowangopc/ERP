/** Globals provided by the classic workbench scripts (app.js and modules). */
export {};

declare global {
  interface LegacyState {
    page: string;
    csrf: string;
    navigationGeneration: number;
    identity?: { identity_mode?: string; roles?: string[]; display_name?: string };
  }

  /** app.js declares `const state` at top level: a global binding, not a window property. */
  // eslint-disable-next-line no-var
  var state: LegacyState | undefined;

  interface Window {
    state?: LegacyState;
    showLogin?: () => void;
    ErpReact?: import('./bridge').ReactBridge;
  }
}
