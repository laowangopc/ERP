/** Mounts React pages into the classic shell, one page at a time (strangler pattern).
 *
 *  A legacy module asks `window.ErpReact.has(page)` and, when true, calls
 *  `mount(page, host)` instead of rendering its own HTML, and `unmount()`
 *  from its leave() hook. Navigation, the detail drawer, permissions and all
 *  writes keep going through the existing app.js flows. */
import { createElement, StrictMode, type ComponentType } from 'react';
import { createRoot, type Root } from 'react-dom/client';

export interface ReactBridge {
  version: string;
  has(page: string): boolean;
  mount(page: string, host: HTMLElement): void;
  /** Unmount; with a page name, only if that page is the one mounted. */
  unmount(page?: string): void;
}

export function createBridge(pages: Record<string, ComponentType>): ReactBridge {
  let root: Root | null = null;
  let container: HTMLElement | null = null;
  let mounted: string | null = null;

  const unmount = (page?: string) => {
    if (page !== undefined && page !== mounted) return;
    root?.unmount();
    container?.remove();
    root = null;
    container = null;
    mounted = null;
  };

  return {
    version: '0.2.0',
    has: (page) => Object.prototype.hasOwnProperty.call(pages, page),
    mount(page, host) {
      const Page = pages[page];
      if (!Page) throw new Error('unknown React page: ' + page);
      unmount();
      container = document.createElement('div');
      container.className = 'react-page';
      container.dataset.reactPage = page;
      host.replaceChildren(container);
      root = createRoot(container);
      mounted = page;
      root.render(createElement(StrictMode, null, createElement(Page)));
    },
    unmount,
  };
}
