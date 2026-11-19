import { afterEach, describe, expect, it } from 'vitest';
import { act } from 'react';
import { createBridge } from './bridge';

const A = () => 'page A';
const B = () => 'page B';

afterEach(() => { document.body.innerHTML = ''; });

describe('bridge', () => {
  it('only the mounted page can unmount itself', async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.createElement('div');
    document.body.appendChild(host);
    const bridge = createBridge({ a: A, b: B });
    await act(async () => bridge.mount('a', host));
    expect(host.textContent).toBe('page A');
    await act(async () => bridge.unmount('b'));   // another page's leave(): no effect
    expect(host.textContent).toBe('page A');
    await act(async () => bridge.unmount('a'));
    expect(host.textContent).toBe('');
    expect(bridge.has('a') && !bridge.has('c')).toBe(true);
  });
});
