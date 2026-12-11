"use strict";

let sessionPromise = null;

async function getSession(forceRefresh = false) {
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

async function apiFetch(url, options = {}, retrySession = true) {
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
    return apiFetch(url, options, false);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}
