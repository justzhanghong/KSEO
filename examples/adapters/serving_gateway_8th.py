#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import os
import re
import select
import signal
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx
import yaml


HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def stable_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def overloaded_error_payload():
    return {
        "type": "error",
        "error": {
            "type": "overloaded_error",
            "message": "No healthy backend is currently available. Please retry later.",
            "retry_after_seconds": 30,
        },
    }


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


class RouterState:
    def __init__(self, task_root):
        self.task_root = Path(task_root)
        self.backends_file = self.task_root / "config" / "backends.yaml"
        self.backends_config = [
            self.normalize_backend(b)
            for b in load_yaml(self.backends_file)["backends"]
        ]
        self.router_config = load_yaml(self.task_root / "config" / "router.yaml")
        self.block_size = int(self.router_config["router"]["block_size_bytes"])
        self.ttl = int(self.router_config["router"]["route_ttl_seconds"])
        self.health_timeout = float(self.router_config["router"]["health_timeout_seconds"])
        self.health_interval = float(self.router_config["router"]["health_interval_seconds"])
        self.health_probe_retries = int(self.router_config["router"].get("health_probe_retries", 0))
        self.unhealthy_threshold = int(self.router_config["router"].get("unhealthy_threshold", 2))
        self.rejoin_success_threshold = int(self.router_config["router"].get("rejoin_success_threshold", 2))
        self.canary_max_tokens = int(self.router_config["router"].get("canary_max_tokens", 1))
        self.proxy_failure_cooldown = float(self.router_config["router"].get("proxy_failure_cooldown_seconds", 120))
        self.request_timeout = float(self.router_config["router"]["request_timeout_seconds"])
        self.proxy_max_concurrency = int(self.router_config["router"].get("proxy_max_concurrency", 128))
        self.proxy_queue_timeout = float(self.router_config["router"].get("proxy_queue_timeout_seconds", self.request_timeout))
        self.metrics_unknown_policy = str(self.router_config["router"].get("metrics_unknown_policy", "prefer_known_waiting"))
        self.canary_timeout = float(self.router_config["router"].get("canary_timeout_seconds", self.health_timeout))
        self.route_map_save_interval = float(self.router_config["router"].get("route_map_save_interval_seconds", 5))
        self.max_route_entries = int(self.router_config["router"].get("max_route_entries", 20000))
        self.state_file = self.task_root / self.router_config["router"]["state_file"]
        self.log_file = self.task_root / self.router_config["router"]["log_jsonl"]
        self.lock = threading.RLock()
        self.backends = {}
        self.route_map = {}
        self.last_route_map_save = 0.0
        self.rr = 0
        self.active_proxy_requests = 0
        self.proxy_semaphore = threading.BoundedSemaphore(self.proxy_max_concurrency) if self.proxy_max_concurrency > 0 else None
        self.load_route_map()
        for b in self.backends_config:
            self.backends[b["id"]] = self.initial_backend_state(b)

    def normalize_backend(self, backend):
        backend = dict(backend or {})
        backend_id = str(backend.get("id", "")).strip()
        if not re.match(r"^[A-Za-z0-9_.-]+$", backend_id):
            raise ValueError(f"invalid backend id: {backend_id!r}")

        root_url = str(backend.get("root_url") or "").rstrip("/")
        base_url = str(backend.get("base_url") or "").rstrip("/")
        if root_url.endswith("/v1") and not base_url:
            base_url = root_url
            root_url = root_url[:-3].rstrip("/")
        if not root_url and base_url.endswith("/v1"):
            root_url = base_url[:-3].rstrip("/")
        if not base_url and root_url:
            base_url = root_url + "/v1"
        if not root_url or not base_url:
            raise ValueError(f"backend {backend_id} requires root_url or base_url")
        parsed = urlsplit(root_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"backend {backend_id} has invalid root_url: {root_url!r}")

        normalized = {
            "id": backend_id,
            "root_url": root_url,
            "base_url": base_url,
            "healthcheck_url": str(backend.get("healthcheck_url") or root_url + "/healthcheck").rstrip("/"),
            "models_url": str(backend.get("models_url") or base_url + "/models").rstrip("/"),
            "metrics_url": str(backend.get("metrics_url") or root_url + "/metrics").rstrip("/"),
        }
        if backend.get("model_id"):
            normalized["model_id"] = str(backend["model_id"])
        if backend.get("service_dir"):
            normalized["service_dir"] = str(backend["service_dir"])
        return normalized

    def backend_config_record(self, backend):
        keys = [
            "id",
            "service_dir",
            "root_url",
            "base_url",
            "healthcheck_url",
            "models_url",
            "metrics_url",
            "model_id",
        ]
        return {k: backend[k] for k in keys if k in backend and backend[k] is not None}

    def initial_backend_state(self, backend):
        return {
            **backend,
            "state": "unknown",
            "waiting": None,
            "running": None,
            "metrics_parse_status": "not_collected",
            "selected_waiting_field": None,
            "last_error": None,
            "last_checked": None,
            "last_state_change": None,
            "fail_count": 0,
            "success_count": 0,
            "cooldown_until": 0,
            "dynamic": False,
            "inflight": 0,
        }

    def persist_backends_locked(self):
        self.backends_file.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "backends": [
                self.backend_config_record(b)
                for b in self.backends.values()
            ]
        }
        self.backends_file.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    def prune_routes_for_backend_locked(self, backend_id):
        before = len(self.route_map)
        self.route_map = {
            k: v for k, v in self.route_map.items()
            if v.get("backend_id") != backend_id
        }
        if len(self.route_map) != before:
            self.save_route_map()

    def add_backend(self, backend, persist=False, replace=False):
        normalized = self.normalize_backend(backend)
        backend_id = normalized["id"]
        with self.lock:
            exists = backend_id in self.backends
            if exists and not replace:
                raise ValueError(f"backend already exists: {backend_id}")
            if exists:
                current = self.backends[backend_id]
                old = self.backend_config_record(current)
                current.update(normalized)
                current.update({
                    "state": "unknown",
                    "waiting": None,
                    "running": None,
                    "metrics_parse_status": "not_collected",
                    "selected_waiting_field": None,
                    "last_error": None,
                    "last_checked": None,
                    "fail_count": 0,
                    "success_count": 0,
                    "cooldown_until": 0,
                    "dynamic": True,
                    "inflight": 0,
                })
                event = "backend_replaced"
            else:
                current = self.initial_backend_state(normalized)
                current["dynamic"] = True
                self.backends[backend_id] = current
                old = None
                event = "backend_added"
            self.backends_config = [
                self.backend_config_record(b)
                for b in self.backends.values()
            ]
            if persist:
                self.persist_backends_locked()
            self.log({
                "event": event,
                "backend_id": backend_id,
                "persist": bool(persist),
                "replace": bool(replace),
                "old_config": old,
                "new_config": self.backend_config_record(current),
            })
        self.collect_backend(normalized)
        with self.lock:
            return {
                "backend": self.backend_snapshot().get(backend_id),
                "persisted": bool(persist),
                "replaced": bool(exists),
            }

    def remove_backend(self, backend_id, persist=False):
        backend_id = str(backend_id).strip()
        with self.lock:
            removed = self.backends.pop(backend_id, None)
            if removed is None:
                raise ValueError(f"backend does not exist: {backend_id}")
            self.backends_config = [
                self.backend_config_record(b)
                for b in self.backends.values()
            ]
            self.prune_routes_for_backend_locked(backend_id)
            if persist:
                self.persist_backends_locked()
            self.log({
                "event": "backend_removed",
                "backend_id": backend_id,
                "persist": bool(persist),
                "old_config": self.backend_config_record(removed),
            })
            return {
                "removed_backend": self.backend_config_record(removed),
                "persisted": bool(persist),
            }

    def reload_backends_from_config(self):
        loaded = [
            self.normalize_backend(b)
            for b in load_yaml(self.backends_file)["backends"]
        ]
        loaded_by_id = {b["id"]: b for b in loaded}
        added = []
        updated = []
        removed = []
        with self.lock:
            for backend_id in list(self.backends):
                if backend_id not in loaded_by_id:
                    removed.append(backend_id)
                    self.backends.pop(backend_id)
                    self.prune_routes_for_backend_locked(backend_id)
            for backend in loaded:
                backend_id = backend["id"]
                if backend_id in self.backends:
                    current = self.backends[backend_id]
                    old = self.backend_config_record(current)
                    current.update(backend)
                    if old != self.backend_config_record(current):
                        updated.append(backend_id)
                        current.update({
                            "state": "unknown",
                            "waiting": None,
                            "running": None,
                            "metrics_parse_status": "not_collected",
                            "selected_waiting_field": None,
                            "last_error": None,
                            "last_checked": None,
                            "fail_count": 0,
                        "success_count": 0,
                        "cooldown_until": 0,
                        "inflight": current.get("inflight", 0),
                    })
                else:
                    self.backends[backend_id] = self.initial_backend_state(backend)
                    added.append(backend_id)
            self.backends_config = loaded
            self.log({
                "event": "backends_reloaded",
                "added": added,
                "updated": updated,
                "removed": removed,
                "source": str(self.backends_file),
            })
        self.refresh_all()
        return {
            "added": added,
            "updated": updated,
            "removed": removed,
            "backends": self.backend_snapshot(),
        }

    def load_route_map(self):
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            now = time.time()
            self.route_map = {
                k: v for k, v in data.get("routes", {}).items()
                if now - float(v.get("updated_at_epoch", 0)) <= self.ttl
            }
        except Exception:
            self.route_map = {}

    def save_route_map(self):
        if self.max_route_entries > 0 and len(self.route_map) > self.max_route_entries:
            keep = sorted(
                self.route_map.items(),
                key=lambda item: float(item[1].get("updated_at_epoch", 0)),
                reverse=True,
            )[:self.max_route_entries]
            self.route_map = dict(keep)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = {
            "updated_at": utc_now(),
            "ttl_seconds": self.ttl,
            "routes": self.route_map,
        }
        self.state_file.write_text(stable_json(tmp) + "\n", encoding="utf-8")
        self.last_route_map_save = time.time()

    def maybe_save_route_map(self):
        now = time.time()
        if now - self.last_route_map_save >= self.route_map_save_interval:
            self.save_route_map()

    def log(self, event):
        event = {"timestamp": utc_now(), **event}
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(stable_json(event) + "\n")

    def parse_metric_value(self, text, metric_name):
        pattern = re.compile(rf"^{re.escape(metric_name)}(?:\{{[^}}]*\}})?\s+([-+0-9.eE]+)\s*$")
        total = 0.0
        found = False
        for line in text.splitlines():
            m = pattern.match(line.strip())
            if m:
                total += float(m.group(1))
                found = True
        if not found or not math.isfinite(total):
            return None
        return total

    def finite_metric(self, value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def metric_sort_value(self, value):
        value = self.finite_metric(value)
        return value if value is not None else 1e18

    def set_backend_state(self, backend_id, new_state, reason, extra=None):
        with self.lock:
            backend = self.backends[backend_id]
            old_state = backend.get("state")
            backend["state"] = new_state
            if old_state != new_state:
                backend["last_state_change"] = utc_now()
                self.log({
                    "event": "backend_state_change",
                    "backend_id": backend_id,
                    "old_state": old_state,
                    "new_state": new_state,
                    "reason": reason,
                    **(extra or {}),
                })

    def run_canary(self, backend):
        payload = {
            "model": backend.get("model_id") or self.router_config["router"].get("model_id", "GLM-5.2-FP8"),
            "max_tokens": self.canary_max_tokens,
            "stream": True,
            "messages": [{"role": "user", "content": "gateway rejoin canary"}],
        }
        last_error = None
        for attempt in range(self.health_probe_retries + 1):
            try:
                read_timeout = max(1.0, min(self.canary_timeout, 15.0))
                timeout = httpx.Timeout(connect=5.0, read=read_timeout, write=10.0, pool=5.0)
                first_chunk = ""
                with httpx.Client(timeout=timeout) as client:
                    with client.stream(
                        "POST",
                        backend["root_url"] + "/v1/messages",
                        headers={"authorization": "Bearer EMPTY"},
                        json=payload,
                    ) as resp:
                        for chunk in resp.iter_bytes():
                            if chunk:
                                first_chunk = chunk[:200].decode("utf-8", "replace")
                                break
                return resp.status_code < 500 and bool(first_chunk), {
                    "status_code": resp.status_code,
                    "body_prefix": first_chunk,
                    "attempt": attempt + 1,
                }
            except Exception as exc:
                last_error = str(exc)
                if attempt < self.health_probe_retries:
                    time.sleep(0.5)
        return False, {"error": last_error, "attempts": self.health_probe_retries + 1}

    def collect_backend(self, backend):
        status = dict(backend)
        try:
            last_exc = None
            for attempt in range(self.health_probe_retries + 1):
                try:
                    with httpx.Client(timeout=self.health_timeout) as client:
                        h = client.get(backend["healthcheck_url"])
                        m = client.get(backend["models_url"])
                        metrics = client.get(backend["metrics_url"])
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt < self.health_probe_retries:
                        time.sleep(0.5)
            if last_exc is not None:
                raise last_exc
            if h.status_code >= 500 or m.status_code >= 500:
                raise RuntimeError(f"health={h.status_code} models={m.status_code}")
            waiting = None
            running = None
            selected = None
            if metrics.status_code < 500:
                text = metrics.text
                waiting = self.parse_metric_value(text, "vllm:num_requests_waiting")
                running = self.parse_metric_value(text, "vllm:num_requests_running")
                if waiting is not None:
                    selected = "vllm:num_requests_waiting"
                elif self.metrics_unknown_policy == "assume_zero_when_missing":
                    waiting = 0.0
                    selected = "assumed_zero_when_missing"
            rejoin_candidate = False
            with self.lock:
                if backend["id"] not in self.backends:
                    return False, "backend_removed"
                prev = self.backends[backend["id"]]
                old_state = prev.get("state")
                prev["fail_count"] = 0
                prev["success_count"] = prev.get("success_count", 0) + 1
                prev["waiting"] = waiting
                prev["running"] = running
                prev["metrics_parse_status"] = "ok" if selected == "vllm:num_requests_waiting" else selected or "metrics_unknown"
                prev["selected_waiting_field"] = selected
                prev["last_error"] = None
                prev["last_checked"] = utc_now()
                cooldown_until = float(prev.get("cooldown_until") or 0)
                if cooldown_until > time.time():
                    prev["state"] = "unhealthy"
                    prev["last_error"] = f"proxy_failure_cooldown_until={cooldown_until:.3f}"
                elif old_state in {"unhealthy", "rejoining"}:
                    if prev["success_count"] >= self.rejoin_success_threshold:
                        prev["state"] = "rejoining"
                        rejoin_candidate = True
                    else:
                        prev["state"] = "unhealthy"
                else:
                    prev["state"] = "healthy"
                    prev["cooldown_until"] = 0
                if old_state != prev["state"]:
                    prev["last_state_change"] = utc_now()
                    self.log({
                        "event": "backend_state_change",
                        "backend_id": backend["id"],
                        "old_state": old_state,
                        "new_state": prev["state"],
                        "reason": "health_probe_success",
                        "healthcheck_status": h.status_code,
                        "models_status": m.status_code,
                        "metrics_status": metrics.status_code,
                    })
            if rejoin_candidate:
                canary_ok, canary_evidence = self.run_canary(backend)
                self.set_backend_state(
                    backend["id"],
                    "healthy" if canary_ok else "unhealthy",
                    "rejoin_canary_pass" if canary_ok else "rejoin_canary_fail",
                    {"canary_evidence": canary_evidence},
                )
            return True, None
        except Exception as exc:
            with self.lock:
                if backend["id"] not in self.backends:
                    return False, "backend_removed"
                prev = self.backends[backend["id"]]
                old_state = prev.get("state")
                prev["fail_count"] = prev.get("fail_count", 0) + 1
                prev["success_count"] = 0
                prev["state"] = "unhealthy" if prev["fail_count"] >= self.unhealthy_threshold else "unknown"
                prev["last_error"] = str(exc)
                prev["last_checked"] = utc_now()
                if prev["state"] == "unhealthy":
                    self.prune_routes_for_backend_locked(backend["id"])
                if old_state != prev["state"]:
                    prev["last_state_change"] = utc_now()
                    self.log({
                        "event": "backend_state_change",
                        "backend_id": backend["id"],
                        "old_state": old_state,
                        "new_state": prev["state"],
                        "reason": "health_probe_failure",
                        "error": str(exc),
                    })
            return False, str(exc)

    def refresh_all(self):
        with self.lock:
            backends = [
                self.backend_config_record(b)
                for b in self.backends.values()
            ]
        for backend in backends:
            self.collect_backend(backend)

    def health_loop(self):
        while True:
            try:
                self.refresh_all()
            except Exception as exc:
                self.log({"event": "health_loop_error", "error": str(exc)})
            time.sleep(self.health_interval)

    def backend_snapshot(self):
        with self.lock:
            return {bid: {k: v for k, v in b.items() if k not in {"service_dir"}} for bid, b in self.backends.items()}

    def backend_route_snapshot(self):
        with self.lock:
            return {
                bid: {
                    "state": b.get("state"),
                    "waiting": b.get("waiting"),
                    "running": b.get("running"),
                    "selected_waiting_field": b.get("selected_waiting_field"),
                    "fail_count": b.get("fail_count"),
                    "cooldown_until": b.get("cooldown_until"),
                    "last_error": b.get("last_error"),
                    "inflight": b.get("inflight", 0),
                }
                for bid, b in self.backends.items()
            }

    def gateway_snapshot(self):
        with self.lock:
            return {
                "active_proxy_requests": self.active_proxy_requests,
                "proxy_max_concurrency": self.proxy_max_concurrency,
                "proxy_queue_timeout_seconds": self.proxy_queue_timeout,
            }

    def acquire_proxy_slot(self, request_id, method, path):
        if self.proxy_semaphore is None:
            return True
        acquired = self.proxy_semaphore.acquire(timeout=self.proxy_queue_timeout)
        if not acquired:
            self.log({
                "event": "gateway_proxy_queue_timeout",
                "request_id": request_id,
                "method": method,
                "path": path,
                "active_proxy_requests": self.active_proxy_requests,
                "proxy_max_concurrency": self.proxy_max_concurrency,
                "proxy_queue_timeout_seconds": self.proxy_queue_timeout,
            })
            return False
        with self.lock:
            self.active_proxy_requests += 1
        return True

    def release_proxy_slot(self):
        if self.proxy_semaphore is None:
            return
        with self.lock:
            self.active_proxy_requests = max(0, self.active_proxy_requests - 1)
        self.proxy_semaphore.release()

    def mark_inflight(self, backend_id, delta):
        with self.lock:
            backend = self.backends.get(backend_id)
            if not backend:
                return
            backend["inflight"] = max(0, int(backend.get("inflight", 0)) + int(delta))

    def healthy_backends(self):
        with self.lock:
            now = time.time()
            return [
                b for b in self.backends.values()
                if b["state"] == "healthy" and float(b.get("cooldown_until") or 0) <= now
            ]

    def least_waiting_backend(self):
        candidates = self.healthy_backends()
        if not candidates:
            return None
        known = [b for b in candidates if self.finite_metric(b.get("waiting")) is not None]
        pool = known if known else candidates
        ranked = sorted(
            pool,
            key=lambda b: (
                self.metric_sort_value(b.get("waiting")),
                int(b.get("inflight", 0)),
                self.metric_sort_value(b.get("running")),
                str(b.get("id", "")),
            ),
        )
        if not ranked:
            return None
        best = ranked[0]
        best_key = (
            self.metric_sort_value(best.get("waiting")),
            int(best.get("inflight", 0)),
            self.metric_sort_value(best.get("running")),
        )
        tied = [b for b in ranked if (
            self.metric_sort_value(b.get("waiting")),
            int(b.get("inflight", 0)),
            self.metric_sort_value(b.get("running")),
        ) == best_key]
        if not tied:
            return best
        with self.lock:
            chosen = tied[self.rr % len(tied)]
            self.rr += 1
            return chosen

    def route_waiting_summary(self, chosen_id):
        with self.lock:
            now = time.time()
            healthy = {
                bid: b.get("waiting")
                for bid, b in self.backends.items()
                if b["state"] == "healthy" and float(b.get("cooldown_until") or 0) <= now
            }
        known = {
            bid: self.finite_metric(val)
            for bid, val in healthy.items()
            if self.finite_metric(val) is not None
        }
        selected = known.get(chosen_id)
        return {
            "healthy_waiting": healthy,
            "selected_waiting": selected,
            "min_waiting": min(known.values()) if known else None,
        }

    def record_backend_proxy_failure(self, backend_id, reason, error, status_code=None):
        canary_evidence = None
        if status_code is not None and status_code >= 500 and reason == "proxy_response_5xx":
            with self.lock:
                backend_config = self.backend_config_record(self.backends.get(backend_id, {}))
            if backend_config:
                canary_ok, canary_evidence = self.run_canary(backend_config)
                if canary_ok:
                    with self.lock:
                        backend = self.backends.get(backend_id)
                        if not backend:
                            return
                        backend["fail_count"] = 0
                        backend["success_count"] = backend.get("success_count", 0) + 1
                        backend["last_error"] = None
                        backend["last_checked"] = utc_now()
                        backend["state"] = "healthy"
                        backend["cooldown_until"] = 0
                    self.log({
                        "event": "backend_transient_5xx_ignored",
                        "backend_id": backend_id,
                        "reason": reason,
                        "error": error,
                        "status_code": status_code,
                        "canary_evidence": canary_evidence,
                    })
                    return
                self.log({
                    "event": "backend_5xx_observed_without_cooldown",
                    "backend_id": backend_id,
                    "reason": reason,
                    "error": error,
                    "status_code": status_code,
                    "canary_evidence": canary_evidence,
                    "policy": "keep_backend_candidate_until_health_models_metrics_fail",
                })
                return
        with self.lock:
            backend = self.backends.get(backend_id)
            if not backend:
                return
            old_state = backend.get("state")
            backend["fail_count"] = backend.get("fail_count", 0) + 1
            backend["success_count"] = 0
            backend["last_error"] = error
            backend["last_checked"] = utc_now()
            confirmed_failure = backend["fail_count"] >= self.unhealthy_threshold
            if confirmed_failure:
                backend["state"] = "unhealthy"
                backend["cooldown_until"] = time.time() + self.proxy_failure_cooldown
                self.prune_routes_for_backend_locked(backend_id)
            else:
                backend["state"] = old_state
            if old_state != backend.get("state"):
                backend["last_state_change"] = utc_now()
            self.log({
                "event": "backend_state_change",
                "backend_id": backend_id,
                "old_state": old_state,
                "new_state": backend.get("state"),
                "reason": reason,
                "error": error,
                "status_code": status_code,
                "fail_count": backend["fail_count"],
                "confirmed_failure": confirmed_failure,
                "cooldown_seconds": self.proxy_failure_cooldown if confirmed_failure else 0,
                "canary_evidence": canary_evidence,
            })

    def canonical_for_hash(self, body):
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            return body.decode("utf-8", errors="replace")
        keys = [
            "model",
            "system",
            "messages",
            "prompt",
            "tools",
            "tool_choice",
            "response_format",
            "thinking",
            "max_tokens",
        ]
        return stable_json({k: payload.get(k) for k in keys if k in payload})

    def prefix_hashes(self, body):
        canonical = self.canonical_for_hash(body).encode("utf-8")
        if not canonical:
            canonical = body
        if not canonical:
            canonical = b"empty"
        hashes = []
        first_block = canonical[:self.block_size].ljust(self.block_size, b"\0")
        hashes.append(hashlib.sha256(first_block).hexdigest())
        for end in range(self.block_size * 2, len(canonical) + 1, self.block_size):
            hashes.append(hashlib.sha256(canonical[:end]).hexdigest())
        if len(canonical) % self.block_size:
            hashes.append(hashlib.sha256(canonical).hexdigest())
        hashes = list(dict.fromkeys(hashes))
        return hashes

    def rewrite_body_for_backend(self, body, backend):
        model_id = backend.get("model_id")
        if not body or not model_id:
            return body
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            return body
        if not isinstance(payload, dict) or "model" not in payload:
            return body
        payload["model"] = model_id
        return stable_json(payload).encode("utf-8")

    def choose_backend(self, body):
        hashes = self.prefix_hashes(body)
        now = time.time()
        with self.lock:
            self.route_map = {
                k: v for k, v in self.route_map.items()
                if now - float(v.get("updated_at_epoch", 0)) <= self.ttl
            }
            prev_id = None
            matched_hash = None
            for h in reversed(hashes):
                item = self.route_map.get(h)
                if item:
                    prev_id = item.get("backend_id")
                    matched_hash = h
                    break
            prev = self.backends.get(prev_id) if prev_id else None
        reason = "prefix_miss"
        chosen = None
        prev_waiting = self.finite_metric(prev.get("waiting")) if prev else None
        if prev and prev["state"] == "healthy" and prev_waiting == 0:
            chosen = prev
            reason = "prefix_hit_no_waiting"
        elif prev and prev["state"] == "healthy" and prev_waiting is not None and prev_waiting > 0:
            chosen = self.least_waiting_backend()
            reason = "prefix_hit_but_waiting"
        elif prev and prev["state"] != "healthy":
            chosen = self.least_waiting_backend()
            reason = "prefix_hit_unhealthy_reroute"
        else:
            chosen = self.least_waiting_backend()
        if not chosen:
            return None, {
                "reason": "no_healthy_backend",
                "prefix_hashes": hashes,
                "matched_hash": matched_hash,
                "previous_backend": prev_id,
                "candidate_waiting": self.backend_route_snapshot(),
            }
        with self.lock:
            for h in hashes:
                self.route_map[h] = {
                    "backend_id": chosen["id"],
                    "updated_at": utc_now(),
                    "updated_at_epoch": now,
                }
            self.maybe_save_route_map()
        waiting_summary = self.route_waiting_summary(chosen["id"])
        return chosen, {
            "reason": reason,
            "prefix_hashes": hashes,
            "matched_hash": matched_hash,
            "previous_backend": prev_id,
            "candidate_waiting": self.backend_route_snapshot(),
            **waiting_summary,
        }


STATE = None


class GatewayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 4096
    allow_reuse_address = True


class GatewayHandler(BaseHTTPRequestHandler):
    server_version = "glm52-haproxy-task-gateway/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def send_json(self, status, obj):
        data = (stable_json(obj) + "\n").encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except BrokenPipeError:
            return

    def read_json_body(self):
        length = int(self.headers.get("content-length", "0") or "0")
        body = self.rfile.read(length) if length else b"{}"
        if not body:
            return {}
        return json.loads(body.decode("utf-8"))

    def admin_allowed(self):
        if bool(STATE.router_config.get("gateway", {}).get("admin_allow_remote", False)):
            return True
        host = self.client_address[0]
        return host in {"127.0.0.1", "::1"} or host.startswith("::ffff:127.")

    def require_admin(self):
        if self.admin_allowed():
            return True
        self.send_json(403, {
            "error": {
                "code": "admin_forbidden",
                "message": "gateway backend administration is only allowed from localhost",
            }
        })
        return False

    def handle_add_backend(self):
        if not self.require_admin():
            return
        try:
            payload = self.read_json_body()
            persist = bool(payload.pop("persist", False))
            replace = bool(payload.pop("replace", False))
            result = STATE.add_backend(payload, persist=persist, replace=replace)
            self.send_json(200, {"status": "ok", **result})
        except ValueError as exc:
            self.send_json(400, {"error": {"code": "invalid_backend", "message": str(exc)}})
        except Exception as exc:
            self.send_json(500, {"error": {"code": "backend_add_failed", "message": str(exc)}})

    def handle_reload_backends(self):
        if not self.require_admin():
            return
        try:
            result = STATE.reload_backends_from_config()
            self.send_json(200, {"status": "ok", **result})
        except Exception as exc:
            self.send_json(500, {"error": {"code": "backend_reload_failed", "message": str(exc)}})

    def handle_remove_backend(self, backend_id):
        if not self.require_admin():
            return
        try:
            payload = self.read_json_body()
            persist = bool(payload.get("persist", False))
            result = STATE.remove_backend(backend_id, persist=persist)
            self.send_json(200, {"status": "ok", **result})
        except ValueError as exc:
            self.send_json(404, {"error": {"code": "backend_not_found", "message": str(exc)}})
        except Exception as exc:
            self.send_json(500, {"error": {"code": "backend_remove_failed", "message": str(exc)}})

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthcheck":
            self.send_json(200, {"status": "ok", "gateway": STATE.gateway_snapshot(), "backends": STATE.backend_snapshot()})
            return
        if path in {"/gateway/backends", "/gateway/routes/recent"}:
            payload = {"backends": STATE.backend_snapshot()}
            if path.endswith("routes/recent"):
                payload["routes"] = STATE.route_map
            self.send_json(200, payload)
            return
        if path in {"/metrics", "/v1/metrics", "/gateway/metrics"}:
            from kseo.serving_metrics import collect
            try:
                body = collect(STATE.backend_snapshot(), timeout=STATE.health_timeout).encode("utf-8")
            except Exception as exc:
                self.send_json(502, {"error": {"code": "backend_metrics_failed", "type": type(exc).__name__}})
                return
            self.send_response(200)
            self.send_header("content-type", "text/plain; version=0.0.4")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.proxy_request(None)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/gateway/backends":
            self.handle_add_backend()
            return
        if path == "/gateway/backends/reload":
            self.handle_reload_backends()
            return
        length = int(self.headers.get("content-length", "0") or "0")
        body = self.rfile.read(length) if length else b""
        self.proxy_request(body)

    def do_DELETE(self):
        path = urlsplit(self.path).path
        prefix = "/gateway/backends/"
        if path.startswith(prefix) and len(path) > len(prefix):
            self.handle_remove_backend(unquote(path[len(prefix):]))
            return
        self.send_json(404, {"error": {"code": "not_found", "message": "not found"}})

    def proxy_request(self, body):
        self.close_connection = True
        request_id = self.headers.get("x-request-id") or str(uuid.uuid4())
        started = time.time()
        path = urlsplit(self.path).path
        metadata_request = self.command == "GET" and path in {"/models", "/v1/models"}
        proxy_slot_acquired = False
        if not metadata_request:
            proxy_slot_acquired = STATE.acquire_proxy_slot(request_id, self.command, self.path)
            if not proxy_slot_acquired:
                self.send_json(503, {
                    "error": {
                        "code": "gateway_proxy_queue_timeout",
                        "message": "gateway proxy queue timed out before forwarding",
                    }
                })
                return
        if body is None:
            body = b""
            chosen = STATE.least_waiting_backend()
            route_info = {"reason": "get_passthrough", "candidate_waiting": STATE.backend_snapshot()}
            if not chosen:
                STATE.refresh_all()
                chosen = STATE.least_waiting_backend()
                route_info = {"reason": "get_passthrough_after_refresh", "candidate_waiting": STATE.backend_route_snapshot()}
            if not chosen:
                if proxy_slot_acquired:
                    STATE.release_proxy_slot()
                self.send_json(503, overloaded_error_payload())
                return
        else:
            chosen, route_info = STATE.choose_backend(body)
            if not chosen:
                STATE.refresh_all()
                chosen, route_info = STATE.choose_backend(body)
            if not chosen:
                STATE.log({"event": "route_failed", "request_id": request_id, **route_info})
                if proxy_slot_acquired:
                    STATE.release_proxy_slot()
                self.send_json(503, overloaded_error_payload())
                return
        target = chosen["root_url"] + self.path
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP
        }
        headers["x-gateway-request-id"] = request_id
        body = STATE.rewrite_body_for_backend(body, chosen)
        status_code = 502
        first_chunk_ms = None
        bytes_sent = 0
        error = None
        response_started = False
        client_gone = threading.Event()
        monitor_stop = threading.Event()
        STATE.mark_inflight(chosen["id"], 1)
        try:
            timeout = httpx.Timeout(STATE.request_timeout, connect=10.0, read=STATE.request_timeout)
            with httpx.Client(timeout=timeout) as client:
                with client.stream(self.command, target, headers=headers, content=body) as resp:
                    status_code = resp.status_code

                    def start_response():
                        nonlocal response_started
                        if response_started:
                            return
                        self.send_response(resp.status_code)
                        for k, v in resp.headers.items():
                            if k.lower() not in HOP_BY_HOP:
                                self.send_header(k, v)
                        self.send_header("connection", "close")
                        self.send_header("x-gateway-backend", chosen["id"])
                        self.send_header("x-gateway-route-reason", route_info["reason"])
                        if route_info.get("selected_waiting") is not None:
                            self.send_header("x-gateway-selected-waiting", str(route_info["selected_waiting"]))
                        if route_info.get("min_waiting") is not None:
                            self.send_header("x-gateway-min-waiting", str(route_info["min_waiting"]))
                        self.end_headers()
                        response_started = True

                    def monitor_disconnect():
                        while not monitor_stop.wait(0.1):
                            try:
                                ready, _, _ = select.select([self.connection], [], [], 0)
                                if ready and not self.connection.recv(1, socket.MSG_PEEK):
                                    client_gone.set()
                                    network = resp.extensions.get("network_stream")
                                    raw_socket = network.get_extra_info("socket") if network else None
                                    if raw_socket:
                                        try: raw_socket.shutdown(socket.SHUT_RDWR)
                                        except OSError: pass
                                    return
                            except OSError:
                                client_gone.set()
                                return

                    start_response()
                    threading.Thread(target=monitor_disconnect, daemon=True).start()
                    for chunk in resp.iter_raw():
                        if chunk:
                            if first_chunk_ms is None:
                                first_chunk_ms = int((time.time() - started) * 1000)
                            start_response()
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            bytes_sent += len(chunk)
                    if not response_started:
                        start_response()
                    if status_code >= 500:
                        STATE.record_backend_proxy_failure(
                            chosen["id"],
                            "proxy_response_5xx",
                            f"backend_status={status_code}",
                            status_code=status_code,
                        )
        except (BrokenPipeError, ConnectionResetError):
            error = "client_disconnected"
        except Exception as exc:
            error = "client_disconnected" if client_gone.is_set() else str(exc)
            if not client_gone.is_set():
                STATE.record_backend_proxy_failure(
                    chosen["id"], "proxy_exception", error, status_code=status_code)
                if bytes_sent == 0 and not response_started:
                    self.send_json(502, {"error": {"code": "gateway_proxy_error", "message": error}})
        finally:
            monitor_stop.set()
            STATE.mark_inflight(chosen["id"], -1)
            if proxy_slot_acquired:
                STATE.release_proxy_slot()
            STATE.log({
                "event": "request",
                "request_id": request_id,
                "method": self.command,
                "path": self.path,
                "backend_id": chosen["id"],
                "backend_url": target,
                "route_reason": route_info["reason"],
                "matched_hash": route_info.get("matched_hash"),
                "previous_backend": route_info.get("previous_backend"),
                "prefix_hash_count": len(route_info.get("prefix_hashes", [])),
                "candidate_waiting": route_info.get("candidate_waiting"),
                "http_status": status_code,
                "first_chunk_ms": first_chunk_ms,
                "duration_ms": int((time.time() - started) * 1000),
                "bytes_sent": bytes_sent,
                "stream": "text/event-stream" in self.headers.get("accept", "").lower() or b'"stream":true' in body,
                "error": error,
            })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args()
    global STATE
    STATE = RouterState(args.task_root)
    cfg = STATE.router_config["gateway"]
    host = cfg["host"]
    port = int(cfg["port"])
    STATE.refresh_all()
    threading.Thread(target=STATE.health_loop, daemon=True).start()
    server = GatewayHTTPServer((host, port), GatewayHandler)
    def stop(_sig, _frame):
        server.server_close()
        os._exit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(stable_json({"event": "gateway_started", "host": host, "port": port, "external": cfg.get("base_url")}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
