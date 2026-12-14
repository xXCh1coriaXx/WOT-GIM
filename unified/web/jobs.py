"""Background job management and SSE log streaming for WOT G.I.M."""

import json
import queue
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from textures.scripts.build_mod import BuildCancelled, DEFAULT_OUT_DIR
from textures.scripts import hw_compute
from unified.unified_core import mutation_lock
from textures.scripts.wot_lock import remove_stale_build_temp_files


class _SSELogStream:
    """Thread-safe stdout/stderr interceptor forwarding lines to SSE subscribers."""

    def __init__(self, emit_fn: Callable[[str, Dict[str, Any]], None], orig_stream: Any) -> None:
        self._emit = emit_fn
        self._orig = orig_stream
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, data: str) -> int:
        if self._orig:
            try:
                self._orig.write(data)
            except Exception:
                pass
        lines: List[str] = []
        with self._lock:
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                stripped = line.rstrip("\r")
                if stripped:
                    lines.append(stripped)
        for stripped in lines:
            self._emit("log", {"line": stripped})
        return len(data)

    def flush(self) -> None:
        tail = ""
        with self._lock:
            if self._buf.strip():
                tail = self._buf.strip()
                self._buf = ""
        if tail:
            self._emit("log", {"line": tail})
        if self._orig:
            try:
                self._orig.flush()
            except Exception:
                pass


class JobManager:
    """Manages background jobs with dependency-aware concurrent execution and SSE events."""

    def __init__(self, max_parallel: Optional[int] = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        if max_parallel is None:
            recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
            max_parallel = min(3, max(1, recommended // 3))
        self.max_parallel = max(1, int(max_parallel))
        self._running = False
        self._batch_queueable = False
        self._cancel_event = threading.Event()
        self._subscribers: List[queue.Queue] = []
        self._sub_lock = threading.Lock()
        self._streams_closed = False
        self._jobs: List[Dict[str, Any]] = []
        self._pending: List[Dict[str, Any]] = []
        self._active_count = 0
        self._exclusive_running = False
        self._next_id = 1
        self._closing = False
        self._on_activity_change: Optional[Callable[[], None]] = None
        self._last_outcome = None
        self._revision = 0
        self._lock_key = None

    @staticmethod
    def _public_job(job: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": job["id"],
            "label": job["label"],
            "target": job["target"],
            "status": job["status"],
            "percent": job["percent"],
            "detail": job["detail"],
            "tank": job.get("tank"),
        }

    @staticmethod
    def _normalize_subjob(item: Any) -> Dict[str, Any]:
        if len(item) == 4:
            s_label, s_target, s_fn, s_meta = item
        elif len(item) == 3:
            s_label, s_target, s_fn = item
            s_meta = {}
        else:
            raise ValueError(f"Invalid subjob tuple length: {len(item)}")
        return {"label": s_label, "target": s_target, "fn": s_fn, "meta": dict(s_meta or {})}

    def _can_run_locked(self, item: Dict[str, Any]) -> bool:
        if self._exclusive_running:
            return False
        meta = item["meta"]
        if meta.get("exclusive", False):
            if self._active_count > 0:
                return False
        elif self._active_count >= self.max_parallel:
            return False
        # An exclusive job is a barrier: later jobs cannot pass it.
        for earlier in self._pending:
            if earlier is item:
                break
            if earlier["meta"].get("exclusive"):
                return False
        statuses = {job["id"]: job["status"] for job in self._jobs}
        if any(statuses[dep] != "done" for dep in item["prerequisites"]):
            return False
        return True

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._public_job(j) for j in self._jobs]

    def state(self) -> Dict[str, Any]:
        with self._lock:
            return {"jobs": [self._public_job(j) for j in self._jobs],
                    "running": self._running, "last_outcome": self._last_outcome,
                    "revision": self._revision}

    def _queue_payload_locked(self) -> Dict[str, Any]:
        self._revision += 1
        return {"jobs": [self._public_job(j) for j in self._jobs], "revision": self._revision}

    def close_admission(self) -> None:
        with self._cond:
            self._closing = True
        self.cancel()

    def retire(self) -> bool:
        """Refuse new jobs for good, unless one is running. Used when a reload replaces this manager."""
        with self._cond:
            if self._running:
                return False
            self._closing = True
            return True

    def close_streams(self) -> None:
        """End every SSE stream; clients reconnect to whichever handler now serves them."""
        with self._sub_lock:
            self._streams_closed = True
            for q in self._subscribers:
                while True:
                    try:
                        q.put_nowait(None)
                        break
                    except queue.Full:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass

    def shutdown(self) -> None:
        self.close_admission()
        with self._cond:
            while self._running:
                self._cond.wait()

    def subscriber_count(self) -> int:
        with self._sub_lock:
            return len(self._subscribers)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._sub_lock:
            self._subscribers.append(q)
            if self._streams_closed:
                q.put_nowait(None)
        if self._on_activity_change is not None:
            self._on_activity_change()
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)
        if self._on_activity_change is not None:
            self._on_activity_change()

    def emit(self, event: str, payload: Dict[str, Any]) -> None:
        msg = f"event: {event}\ndata: {json.dumps(payload)}\n\n"
        with self._sub_lock:
            dead: List[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    # Wake the stream and force a reconnect; dropped events cannot
                    # leave a subscriber looking live with stale state.
                    while True:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break
                    q.put_nowait(None)
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def cancel(self) -> bool:
        with self._cond:
            if not self._running:
                return False
            self._cancel_event.set()
            for item in self._pending:
                item["job"]["status"] = "cancelled"
                item["job"]["detail"] = "Cancelled"
            self._pending.clear()
            snap = self._queue_payload_locked()
            self._cond.notify_all()
        self.emit("log", {"line": "[CANCEL] Cancellation requested...", "level": "warn"})
        self.emit("queue", snap)
        return True

    def _enqueue_locked(self, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
        target_ids = {job["target"]: job["id"] for job in self._jobs if job["target"]}
        for entry in entries:
            job = {"id": self._next_id, "label": entry["label"], "target": entry["target"],
                   "status": "queued", "percent": 0, "detail": "Queued"}
            self._next_id += 1
            prerequisites = [target_ids[target] for target in entry["meta"].get("depends_on", ())]
            self._jobs.append(job)
            self._pending.append({"job": job, "fn": entry["fn"], "meta": entry["meta"],
                                  "prerequisites": prerequisites})
            if job["target"]:
                target_ids[job["target"]] = job["id"]
        return self._queue_payload_locked()

    def start(self, label: str, fn: Optional[Callable] = None, *, subjobs=None, queueable=False, target=None, lock_key=None, lock_out_dir=None) -> bool:
        if subjobs is None and fn is None:
            raise ValueError("A job function or explicit subjobs are required")
        entries = ([self._normalize_subjob(item) for item in subjobs]
                   if subjobs is not None else [{"label": label, "target": target, "fn": fn, "meta": {}}])
        if not entries:
            return False
        targets = [entry["target"] for entry in entries if entry["target"]]
        if len(targets) != len(set(targets)):
            return False
        earlier_targets = set()
        for entry in entries:
            if not earlier_targets.issuperset(entry["meta"].get("depends_on", ())):
                raise ValueError(f"Unknown prerequisite for {entry['label']}")
            if entry["target"]:
                earlier_targets.add(entry["target"])

        lock_out = DEFAULT_OUT_DIR if lock_out_dir is None else lock_out_dir
        effective_lock_key = (lock_key, lock_out) if lock_out_dir is not None else lock_key

        with self._cond:
            if self._closing or (self._running and self._cancel_event.is_set()):
                return False
            if self._running:
                if not queueable or not self._batch_queueable or effective_lock_key != self._lock_key:
                    return False
                active_targets = {
                    j["target"] for j in self._jobs
                    if j["target"] and j["status"] in ("running", "queued")
                }
                if any(e["target"] in active_targets for e in entries):
                    return False
                snap = self._enqueue_locked(entries)
                queued = True
                self._cond.notify_all()
            else:
                operation_lock = None
                if lock_key is not None:
                    operation_lock = mutation_lock(lock_key, lock_out)
                    try:
                        operation_lock.__enter__()
                    except RuntimeError:
                        return False
                    remove_stale_build_temp_files(lock_out)
                self._lock_key = effective_lock_key
                self._running = True
                self._batch_queueable = queueable
                self._cancel_event.clear()
                self._jobs = []
                self._pending = []
                self._last_outcome = None
                self._active_count = 0
                self._exclusive_running = False
                snap = self._enqueue_locked(entries)
                queued = False

        self.emit("queue", snap)
        if queued:
            self.emit("log", {"line": f"[QUEUE] Queued: {label}"})
            return True

        def _coordinator_loop() -> None:
            orig_out, orig_err = sys.stdout, sys.stderr
            stream = _SSELogStream(self.emit, orig_out)
            sys.stdout = stream  # type: ignore[assignment]
            sys.stderr = stream  # type: ignore[assignment]
            state_lock = threading.Lock()
            state: Dict[str, Any] = {
                "last_result": None,
                "had_error": False,
                "cancelled": False,
                "completed": 0,
                "data_cache_refreshed": False,
            }

            def _run_subjob(item: Dict[str, Any]) -> None:
                job = item["job"]
                job_fn = item["fn"]

                last_progress = [None, 0.0]

                def _progress_cb(ev: Dict[str, Any], active_job: Dict[str, Any] = job) -> None:
                    cur = int(ev.get("current", 0))
                    tot = int(ev.get("total", 0))
                    pct = int(round((cur / tot) * 100)) if tot > 0 else 0
                    msg = str(ev.get("message", active_job["label"]))
                    now = time.monotonic()
                    tank = ev.get("tank")
                    tank = str(tank) if tank else None
                    signature = (pct, msg, ev.get("phase"), tank)
                    previous = last_progress[0]
                    tank_changed = previous is not None and previous[3] != tank
                    if signature == previous or (now - last_progress[1] < 0.1 and not tank_changed):
                        return
                    last_progress[:] = [signature, now]
                    with self._lock:
                        active_job["percent"] = pct
                        active_job["detail"] = msg
                        active_job["tank"] = tank
                        self._revision += 1
                        revision = self._revision
                    self.emit(
                        "progress",
                        {
                            "job_id": active_job["id"],
                            "revision": revision,
                            "target": active_job["target"],
                            "current": cur,
                            "total": tot,
                            "percent": pct,
                            "tank": tank,
                            "stage": ev.get("phase", active_job["label"]),
                            "label": msg,
                        },
                    )

                try:
                    self.emit("log", {"line": f"[JOB] Starting: {job['label']}"})
                    res = job_fn(_progress_cb, self._cancel_event)
                    stream.flush()
                    with self._lock:
                        job["status"] = "done"
                        job["percent"] = 100
                        job["detail"] = "Done"
                        job["tank"] = None
                        snap_done = self._queue_payload_locked()
                    with state_lock:
                        state["last_result"] = res
                        state["completed"] += 1
                        if isinstance(res, dict) and res.get("data_cache_refreshed") is True:
                            state["data_cache_refreshed"] = True
                    self.emit("queue", snap_done)
                    self.emit("job_done", {"target": job["target"], "ok": True})
                except BuildCancelled:
                    stream.flush()
                    with state_lock:
                        state["cancelled"] = True
                    with self._cond:
                        job["status"] = "cancelled"
                        job["detail"] = "Cancelled"
                        for rem in self._pending:
                            rem["job"]["status"] = "cancelled"
                            rem["job"]["detail"] = "Cancelled"
                        self._pending.clear()
                        snap_cancel = self._queue_payload_locked()
                        self._cond.notify_all()
                    self.emit("log", {"line": f"[CANCELLED] {job['label']} was cancelled.", "level": "warn"})
                    self.emit("queue", snap_cancel)
                    self.emit("job_done", {"target": job["target"], "ok": False})
                except Exception as err:
                    stream.flush()
                    with state_lock:
                        state["had_error"] = True
                    with self._lock:
                        job["status"] = "error"
                        job["detail"] = str(err)
                        snap_err = self._queue_payload_locked()
                    self.emit("log", {"line": f"[ERROR] {err}", "level": "err"})
                    self.emit("queue", snap_err)
                    self.emit("job_done", {"target": job["target"], "ok": False})
                finally:
                    with self._cond:
                        self._active_count -= 1
                        if item["meta"].get("exclusive", False):
                            self._exclusive_running = False
                        self._cond.notify_all()

            outcome = {"ok": False, "message": "The job stopped unexpectedly"}
            try:
                while True:
                    to_launch: List[Dict[str, Any]] = []
                    snap_start: Optional[Dict[str, Any]] = None
                    with self._cond:
                        if self._cancel_event.is_set() and self._pending:
                            for rem in self._pending:
                                rem["job"]["status"] = "cancelled"
                                rem["job"]["detail"] = "Cancelled"
                            self._pending.clear()
                            snap_start = self._queue_payload_locked()
                        else:
                            idx = 0
                            while idx < len(self._pending):
                                candidate = self._pending[idx]
                                statuses = {j["id"]: j["status"] for j in self._jobs}
                                failed = [dep for dep in candidate["prerequisites"]
                                          if statuses[dep] in ("error", "cancelled", "skipped")]
                                if failed:
                                    self._pending.pop(idx)
                                    candidate["job"]["status"] = "skipped"
                                    candidate["job"]["detail"] = "Prerequisite failed or was cancelled"
                                    state["had_error"] = True
                                    snap_start = self._queue_payload_locked()
                                    continue
                                if self._can_run_locked(candidate):
                                    self._pending.pop(idx)
                                    candidate["job"]["status"] = "running"
                                    candidate["job"]["percent"] = 0
                                    candidate["job"]["detail"] = "Starting..."
                                    self._active_count += 1
                                    if candidate["meta"].get("exclusive", False):
                                        self._exclusive_running = True
                                    to_launch.append(candidate)
                                else:
                                    idx += 1
                            if to_launch:
                                snap_start = self._queue_payload_locked()

                        done_all = not to_launch and not self._pending and self._active_count == 0
                        if done_all:
                            self._batch_queueable = False
                        if not to_launch and not done_all and snap_start is None:
                            self._cond.wait()
                            continue

                    if snap_start is not None:
                        self.emit("queue", snap_start)
                    for item in to_launch:
                        threading.Thread(target=_run_subjob, args=(item,), daemon=True).start()
                    if done_all:
                        break

                last_result = state["last_result"]
                completed = state["completed"]
                if state["cancelled"] or self._cancel_event.is_set():
                    outcome = {"ok": False, "cancelled": True, "message": "Build cancelled"}
                elif isinstance(last_result, dict) and "checks" in last_result and completed == 1:
                    outcome = {"ok": bool(last_result.get("ok", False)),
                               "message": "Installation check passed" if last_result.get("ok") else "The installation check found problems",
                               "checks": last_result["checks"]}
                elif state["had_error"]:
                    failures = [job["detail"] for job in self._jobs if job["status"] == "error"]
                    outcome = {"ok": False, "message": failures[0] if len(failures) == 1 else "Some steps failed. The log has the details."}
                else:
                    msg = f"{completed} tasks completed" if completed > 1 else f"{label} completed"
                    outcome = {"ok": True, "message": msg}
                if state["data_cache_refreshed"]:
                    outcome["data_cache_refreshed"] = True
            finally:
                try:
                    stream.flush()
                except Exception:
                    pass
                sys.stdout = orig_out
                sys.stderr = orig_err
                if operation_lock is not None:
                    operation_lock.__exit__(None, None, None)
                with self._cond:
                    self._running = False
                    self._revision += 1
                    outcome["revision"] = self._revision
                    self._last_outcome = outcome
                    self.emit("done", outcome)
                    self._cond.notify_all()
                if self._on_activity_change is not None:
                    self._on_activity_change()

        threading.Thread(target=_coordinator_loop, daemon=True).start()
        return True
