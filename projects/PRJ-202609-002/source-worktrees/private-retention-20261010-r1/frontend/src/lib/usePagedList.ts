import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, type Page } from './api';

export type ListState = { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready' };

/** Cursor-paged list with search, "load more", abort-on-change and Chinese error text. */
/** `page`: reload when the classic modules report a saved change for it
 *  (document event `erp:changed` with detail.page). */
export function usePagedList<T>(fetchPage: (q: string, before: string | undefined, signal: AbortSignal) => Promise<Page<T>>,
                                fallbackError: string, page?: string, initialQuery = '') {
  const [items, setItems] = useState<T[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [query, setQuery] = useState(initialQuery);
  const [state, setState] = useState<ListState>({ status: 'loading' });
  const [loadingMore, setLoadingMore] = useState(false);
  const [meta, setMeta] = useState<Page<T> | null>(null);
  const controller = useRef<AbortController | null>(null);

  const request = useCallback((q: string, before?: string) => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    return fetchPage(q, before, abort.signal);
  }, [fetchPage]);

  const message = (error: unknown) => (error instanceof ApiError ? error.message : fallbackError);

  const reload = useCallback(async (q: string) => {
    setState({ status: 'loading' });
    try {
      const page = await request(q);
      setItems(page.items);
      setNext(page.next);
      setMeta(page);
      setState({ status: 'ready' });
    } catch (error) {
      if ((error as Error).name !== 'AbortError') setState({ status: 'error', message: message(error) });
    }
  }, [request]);

  useEffect(() => {
    void reload(query);
    return () => controller.current?.abort();
  }, [query, reload]);

  useEffect(() => {
    if (!page) return undefined;
    const onChanged = (event: Event) => {
      if ((event as CustomEvent<{ page?: string }>).detail?.page === page) void reload(query);
    };
    document.addEventListener('erp:changed', onChanged);
    return () => document.removeEventListener('erp:changed', onChanged);
  }, [page, query, reload]);

  const loadMore = async () => {
    if (!next) return;
    setLoadingMore(true);
    try {
      const page = await request(query, next);
      setItems((current) => [...current, ...page.items]);
      setNext(page.next);
    } catch (error) {
      if ((error as Error).name !== 'AbortError') setState({ status: 'error', message: message(error) });
    } finally {
      setLoadingMore(false);
    }
  };

  return { items, next, query, setQuery, state, loadingMore, loadMore, reload: () => reload(query), meta };
}
