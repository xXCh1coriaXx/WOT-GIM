let sessionPromise = null;

export async function getSession(forceRefresh = false) {
  if (!sessionPromise || forceRefresh) {
    const pending = fetch("/api/session").then((response) => {
      if (!response.ok) throw new Error("Could not establish local session");
      return response.json();
    });
    sessionPromise = pending;
  }
  try {
    const data = await sessionPromise;
    return data.token;
  } catch (err) {
    sessionPromise = null;
    throw err;
  }
}

let pendingRequests = 0;
const DEFAULT_REQUEST_TIMEOUT_MS = 30000;

export async function apiFetch(url, options = {}) {
  if (url === "/api/game-running" || url === "/api/ui-state" ||
      (url === "/api/inspector" && !options.method)) return request(url, options);
  if (++pendingRequests === 1) document.documentElement.classList.add("request-pending");
  try {
    return await request(url, options);
  } finally {
    pendingRequests = Math.max(0, pendingRequests - 1);
    if (pendingRequests === 0) document.documentElement.classList.remove("request-pending");
  }
}

function makeTimeoutError() {
  const timeoutErr = new Error("Request timed out. The app is still running — try again.");
  timeoutErr.code = "timeout";
  return timeoutErr;
}

async function request(url, options, retrySession = true, deadlineMs = null) {
  const { timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS, signal: userSignal, ...rest } = options;
  const effectiveDeadline = deadlineMs ?? (timeoutMs > 0 ? Date.now() + timeoutMs : null);
  if (effectiveDeadline !== null && Date.now() >= effectiveDeadline) {
    throw makeTimeoutError();
  }
  const remainingMs = effectiveDeadline !== null ? effectiveDeadline - Date.now() : 0;
  const opts = { ...rest, headers: { ...(rest.headers || {}) } };
  if (opts.method && opts.method !== "GET") {
    opts.headers["X-Session-Token"] = await getSession();
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    } else if (opts.body && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }
  }
  const controller = typeof AbortController === "function" && effectiveDeadline !== null ? new AbortController() : null;
  let timedOut = false;
  let timer = null;
  let onUserAbort = null;
  if (controller) {
    if (userSignal) {
      if (userSignal.aborted) {
        controller.abort(userSignal.reason);
      } else {
        onUserAbort = () => controller.abort(userSignal.reason);
        userSignal.addEventListener("abort", onUserAbort, { once: true });
      }
    }
    opts.signal = controller.signal;
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, remainingMs);
  } else if (userSignal) {
    opts.signal = userSignal;
  }
  let res;
  try {
    res = await fetch(url, opts);
  } catch (err) {
    if (err?.name === "AbortError" && timedOut) {
      throw makeTimeoutError();
    }
    throw err;
  } finally {
    if (timer !== null) clearTimeout(timer);
    if (userSignal && onUserAbort) userSignal.removeEventListener("abort", onUserAbort);
  }
  if (res.status === 403 && retrySession && opts.method && opts.method !== "GET") {
    sessionPromise = null;
    return request(url, options, false, effectiveDeadline);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    err.code = data.code || "";
    err.details = data.details ?? null;
    throw err;
  }
  return data;
}
