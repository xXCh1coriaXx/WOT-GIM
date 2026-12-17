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

export async function apiFetch(url, options = {}) {
  if (url === "/api/game-running" || url === "/api/ui-state" ||
      (url === "/api/inspector" && !options.method)) return request(url, options);
  if (++pendingRequests === 1) document.documentElement.classList.add("request-pending");
  try {
    return await request(url, options);
  } finally {
    if (--pendingRequests === 0) document.documentElement.classList.remove("request-pending");
  }
}

async function request(url, options, retrySession = true) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.method && opts.method !== "GET") {
    opts.headers["X-Session-Token"] = await getSession();
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    } else if (opts.body && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }
  }
  const res = await fetch(url, opts);
  if (res.status === 403 && retrySession && opts.method && opts.method !== "GET") {
    sessionPromise = null;
    return request(url, options, false);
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
