import { useEffect, useRef } from 'react';
import { ApiError } from '../lib/api';

/** Re-check every 15 s that the viewer still has the access an open record was shown with
 *  (the classic pages' `probe`). Calls `onLost` with the message to show when it changed. */
export function useAccessProbe(
  check: () => Promise<{ mode: string; actions: string[] }>,
  shown: { mode: string; actions: string[] } | null,
  openAction: string | undefined,
  onLost: (text: string) => void,
  messages: { changed: string; gone: string },
) {
  const latest = useRef({ check, shown, openAction, onLost, messages });
  latest.current = { check, shown, openAction, onLost, messages };
  useEffect(() => {
    const timer = window.setInterval(() => {
      const { check: read, shown: was, openAction: open, onLost: lost, messages: text } = latest.current;
      if (!was) return;
      read().then((now) => {
        const actionLost = open && open !== 'report' && !now.actions.includes(open);
        if (now.mode !== was.mode || actionLost || was.actions.some((x) => !now.actions.includes(x))) lost(text.changed);
      }).catch((err) => { if (err instanceof ApiError && [401, 403, 404].includes(err.status)) lost(text.gone); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, []);
}
