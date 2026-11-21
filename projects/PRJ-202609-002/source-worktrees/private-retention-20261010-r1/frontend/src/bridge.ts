/** Mounts React pages into the classic shell (strangler pattern).
 *
 *  A legacy module asks `window.ErpReact.has(page)` and, when true, calls
 *  `mount(page, host, props)` instead of rendering its own HTML, and
 *  `unmount(page)` from its leave() hook. Several pages can be mounted at the
 *  same time in different hosts (e.g. a document list and its detail drawer).
 *  Navigation, the dialog element, permissions and all writes keep going
 *  through the existing app.js flows. */
import { createElement, StrictMode, type ComponentType } from 'react';
import { createRoot, type Root } from 'react-dom/client';

export interface ReactBridge {
  version: string;
  has(page: string): boolean;
  /** `props`: plain data from the legacy module (e.g. labels, current filters, callbacks). */
  mount(page: string, host: HTMLElement, props?: Record<string, unknown>): void;
  /** Unmount one page; without a name, every mounted page. */
  unmount(page?: string): void;
  /** Names of the currently mounted pages (diagnostics and tests). */
  mounted(): string[];
}

interface Mounted { root: Root; container: HTMLElement }

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function createBridge(pages: Record<string, ComponentType<any>>): ReactBridge {
  const roots = new Map<string, Mounted>();

  const drop = (page: string) => {
    const entry = roots.get(page);
    if (!entry) return;
    roots.delete(page);
    entry.root.unmount();
    entry.container.remove();
  };
  // Legacy code may replace a host's innerHTML (e.g. reopening the dialog) without
  // telling us; release roots whose container left the document.
  const sweep = () => {
    for (const [page, entry] of roots) if (!entry.container.isConnected) drop(page);
  };

  return {
    version: '0.4.0',
    has: (page) => Object.prototype.hasOwnProperty.call(pages, page),
    mount(page, host, props = {}) {
      const Page = pages[page];
      if (!Page) throw new Error('unknown React page: ' + page);
      drop(page);
      // A host holds one page: anything mounted inside it is about to be replaced.
      for (const [other, entry] of roots) if (host.contains(entry.container)) drop(other);
      sweep();
      const container = document.createElement('div');
      container.className = 'react-page';
      container.dataset.reactPage = page;
      host.replaceChildren(container);
      const root = createRoot(container);
      roots.set(page, { root, container });
      root.render(createElement(StrictMode, null, createElement(Page, props)));
    },
    unmount(page) {
      if (page === undefined) [...roots.keys()].forEach(drop);
      else drop(page);
    },
    mounted: () => [...roots.keys()],
  };
}
