// Only the custom host supplies this meta tag. Native clients still use Serve.
export const serveOrigin = document.querySelector('meta[name="tether-serve"]')?.content;
const sessionPath = "/auth/session";
const local = { mode: "same-origin", credentials: "same-origin", redirect: "error", cache: "no-store" };

async function probe() {
  const response = await fetch(sessionPath, { ...local, signal: AbortSignal.timeout(10000) });
  return response.status === 204 ? Number(response.headers.get("X-Tether-Renew-In")) : 0;
}

// Also inlined in the signed-out page. Only the POST body carries the ticket.
// Check that the browser actually accepted the cookie before loading anything.
async function signIn() {
  const response = await fetch(serveOrigin + "/auth/ticket", {
    mode: "cors", credentials: "omit", redirect: "error", cache: "no-store",
    referrerPolicy: "no-referrer", signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) return 0;
  const { ticket } = await response.json();
  if (typeof ticket !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(ticket)) return 0;
  const result = await fetch(sessionPath, {
    ...local, method: "POST", headers: { "Content-Type": "text/plain" },
    referrerPolicy: "same-origin", body: ticket, signal: AbortSignal.timeout(10000),
  });
  return result.status === 204 ? probe() : 0;
}

// Coalesce reconnect, wake and timer checks. Another tab may have renewed
// the shared cookie already. A server restart instead requires a fresh proof.
let pending, timer;
export function ensureSession() {
  if (pending) return pending;
  clearTimeout(timer);
  pending = (async () => {
    let seconds;
    try {
      seconds = await probe() || await signIn();
      return seconds > 0;
    } catch {
      return false;
    } finally {
      pending = null;
      timer = setTimeout(ensureSession, (seconds || 15) * 1000);
    }
  })();
  return pending;
}
