/** Globals provided by the classic workbench scripts (app.js and modules). */
export {};

declare global {
  interface LegacyState {
    page: string;
    csrf: string;
    navigationGeneration: number;
    identity?: { identity_mode?: string; roles?: string[]; display_name?: string };
  }

  interface Window {
    state?: LegacyState;
    showLogin?: () => void;
    ErpReact?: import('./bridge').ReactBridge;
  }
}
