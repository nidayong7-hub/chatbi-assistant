// StrictMode replays effects before the next microtask. Only the surviving
// effect may consume the URL or start a session.
export function scheduleUrlAsk(
  consumed: { current: string },
  signature: string,
  start: () => void
) {
  let cancelled = false;
  queueMicrotask(() => {
    if (cancelled || consumed.current === signature) return;
    consumed.current = signature;
    start();
  });
  return () => { cancelled = true; };
}
