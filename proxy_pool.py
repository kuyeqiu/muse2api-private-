"""代理池 / 代理分组管理。

对照 gpt-api (chatgpt2api-v3) 的代理管理：
  - 分组：名称、策略、轮换间隔、启用、备注
  - 节点：地址（含账号密码）、启用、并发上限、备注、健康状态
  - 默认出口（direct / group:<id>）、备用出口
  - 节点导入（文本多行）、单节点 / 整组测试

muse.ai 的会话认 cookie + IP，所以这里额外提供 ``sticky`` 策略（按账号固定分配，
推荐），另外支持 request_random / time_window / round_robin；账号自己配置了代理时
优先用账号的，不会走代理池。

池文件（默认 data/proxy-pool.json）：
    {
      "schema_version": 1,
      "default_reference": {"mode": "direct"} | {"mode":"group","group_id":"pg-xxx"},
      "fallback_reference": null | {"mode":"group","group_id":"pg-xxx"},
      "groups": [
        {"id": "pg-xxx", "name": "长效出口", "strategy": "sticky",
         "rotation_interval_minutes": 0, "enabled": true, "notes": "",
         "nodes": [
           {"id": "pn-xxx", "name": "1.2.3.4:8080", "server": "http://1.2.3.4:8080",
            "username": "u", "password": "p", "enabled": true,
            "concurrency_limit": 0, "notes": "",
            "health": {"state": "unknown", "checked_at": null,
                       "latency_ms": null, "error": null, "exit_ip": null}}
         ],
         "assignments": {"<account_id>": "<node_id>"},
         "cursor": 0}
      ]
    }
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

from proxy import normalize_server, split_proxy_url

STRATEGIES = ("sticky", "request_random", "time_window", "round_robin")
STRATEGY_LABELS = {
    "sticky": "按账号固定（推荐）",
    "request_random": "每次请求随机",
    "time_window": "按时间窗口轮换",
    "round_robin": "轮询",
}
MAX_ROTATION_MINUTES = 1440.0


def _clean(value) -> str:
    return str(value or "").strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _unknown_health() -> dict:
    return {"state": "unknown", "checked_at": None, "latency_ms": None,
            "error": None, "exit_ip": None}


class ProxyPool:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._inflight: dict[str, int] = {}
        self._state = {
            "schema_version": 1,
            "default_reference": {"mode": "direct"},
            "fallback_reference": None,
            "groups": [],
        }
        self._load()

    # ---------------------------------------------------------------- 文件读写
    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("groups"), list):
            self._state = {
                "schema_version": 1,
                "default_reference": self._clean_reference(data.get("default_reference")) or {"mode": "direct"},
                "fallback_reference": self._clean_reference(data.get("fallback_reference")),
                "groups": [self._load_group(g) for g in data.get("groups") or [] if isinstance(g, dict)],
            }
            self._state["groups"] = [g for g in self._state["groups"] if g]
        elif isinstance(data.get("nodes"), list):
            # v1 旧格式（单池无分组）→ 迁移成一个「默认分组」
            servers = []
            for n in data.get("nodes") or []:
                if not isinstance(n, dict) or not n.get("server"):
                    continue
                servers.append({
                    "id": _clean(n.get("id")) or self._new_id("pn-"),
                    "name": _clean(n.get("label")) or n.get("server", ""),
                    "server": n.get("server", ""),
                    "username": _clean(n.get("username")),
                    "password": str(n.get("password") or ""),
                    "enabled": bool(n.get("enabled", True)),
                    "concurrency_limit": 0, "notes": "",
                    "health": _unknown_health(),
                })
            group_id = "pg-default"
            self._state["default_reference"] = (
                {"mode": "group", "group_id": group_id}
                if data.get("strategy") == "sticky" and servers else {"mode": "direct"})
            if servers:
                self._state["groups"] = [{
                    "id": group_id, "name": "默认分组", "strategy": "sticky",
                    "rotation_interval_minutes": 0, "enabled": True,
                    "notes": "从旧版代理池迁移", "nodes": servers,
                    "assignments": {str(a): str(n) for a, n in (data.get("assignments") or {}).items()},
                    "cursor": 0,
                }]

    def _load_group(self, raw: dict) -> dict | None:
        group_id = _clean(raw.get("id")) or self._new_id("pg-")
        strategy = raw.get("strategy") if raw.get("strategy") in STRATEGIES else "sticky"
        try:
            rotation = float(raw.get("rotation_interval_minutes") or 0)
        except (TypeError, ValueError):
            rotation = 0.0
        nodes = []
        for n in raw.get("nodes") or []:
            if not isinstance(n, dict) or not n.get("server"):
                continue
            health = _unknown_health()
            if isinstance(n.get("health"), dict):
                health.update({k: n["health"].get(k) for k in health if k in n["health"]})
            nodes.append({
                "id": _clean(n.get("id")) or self._new_id("pn-"),
                "name": _clean(n.get("name")) or _clean(n.get("server")),
                "server": _clean(n.get("server")),
                "username": _clean(n.get("username")),
                "password": str(n.get("password") or ""),
                "enabled": n.get("enabled", True) is not False,
                "concurrency_limit": max(0, int(n.get("concurrency_limit") or 0)),
                "notes": _clean(n.get("notes")),
                "health": health,
            })
        return {
            "id": group_id,
            "name": _clean(raw.get("name")) or group_id,
            "strategy": strategy,
            "rotation_interval_minutes": max(0.0, min(rotation, MAX_ROTATION_MINUTES)),
            "enabled": raw.get("enabled", True) is not False,
            "notes": _clean(raw.get("notes")),
            "nodes": nodes,
            "assignments": {str(a): str(n) for a, n in (raw.get("assignments") or {}).items()},
            "cursor": int(raw.get("cursor") or 0),
        }

    def _save(self) -> None:
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        data = {k: self._state[k] for k in
                ("schema_version", "default_reference", "fallback_reference", "groups")}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def _new_id(prefix: str) -> str:
        return prefix + uuid.uuid4().hex[:8]

    @staticmethod
    def _clean_reference(raw) -> dict | None:
        if not isinstance(raw, dict):
            return None
        mode = _clean(raw.get("mode"))
        group_id = _clean(raw.get("group_id"))
        if mode == "direct":
            return {"mode": "direct"}
        if mode == "group" and group_id:
            return {"mode": "group", "group_id": group_id}
        return None

    @staticmethod
    def _node_proxy(node: dict) -> dict:
        return {"server": node["server"], "username": node.get("username", ""),
                "password": node.get("password", "")}

    @staticmethod
    def _node_url(node: dict) -> str:
        """给前端展示的地址（不含密码；有密码时只保留用户名）。"""
        parsed = urlsplit(node["server"])
        user = node.get("username", "")
        cred = quote(user, safe="") + "@" if user else ""
        return f"{parsed.scheme}://{cred}{parsed.netloc}"

    def _group_public(self, group: dict) -> dict:
        nodes = []
        for n in group.get("nodes", []):
            nodes.append({
                "id": n["id"], "name": n.get("name", ""),
                "url": self._node_url(n),
                "enabled": n.get("enabled", True) is not False,
                "concurrency_limit": int(n.get("concurrency_limit") or 0),
                "notes": n.get("notes", ""),
                "has_password": bool(n.get("password")),
                "health": dict(n.get("health") or _unknown_health()),
            })
        enabled_nodes = [n for n in group.get("nodes", []) if n.get("enabled", True)]
        healthy = [n for n in enabled_nodes
                   if (n.get("health") or {}).get("state") == "healthy"]
        unhealthy = [n for n in enabled_nodes
                     if (n.get("health") or {}).get("state") == "unhealthy"]
        if healthy:
            state = "healthy"
        elif unhealthy:
            state = "unhealthy"
        else:
            state = "unknown"
        latencies = [(n.get("health") or {}).get("latency_ms") for n in healthy]
        latencies = [x for x in latencies if isinstance(x, (int, float))]
        checked = [(n.get("health") or {}).get("checked_at") for n in group.get("nodes", [])]
        checked = [x for x in checked if x]
        return {
            "id": group["id"], "name": group["name"],
            "strategy": group.get("strategy", "sticky"),
            "strategy_label": STRATEGY_LABELS.get(group.get("strategy", "sticky"), ""),
            "rotation_interval_minutes": float(group.get("rotation_interval_minutes") or 0),
            "enabled": group.get("enabled", True) is not False,
            "notes": group.get("notes", ""),
            "nodes": nodes,
            "node_count": len(nodes),
            "enabled_node_count": len(enabled_nodes),
            "health": {"state": state,
                       "latency_ms": int(min(latencies)) if latencies else None,
                       "checked_at": max(checked) if checked else None},
            "assignments": dict(group.get("assignments") or {}),
            "can_delete": not self._is_referenced(group["id"]),
        }

    def _is_referenced(self, group_id: str) -> bool:
        for key in ("default_reference", "fallback_reference"):
            ref = self._state.get(key)
            if isinstance(ref, dict) and ref.get("mode") == "group" and ref.get("group_id") == group_id:
                return True
        return False

    def _find_group(self, group_id: str) -> dict | None:
        for g in self._state["groups"]:
            if g["id"] == group_id:
                return g
        return None

    # ---------------------------------------------------------------- 视图
    def view(self) -> dict:
        with self._lock:
            groups = [self._group_public(g) for g in self._state["groups"]]
            default_ref = self._state["default_reference"]
            fallback_ref = self._state["fallback_reference"]
            return {
                "schema_version": 1,
                "generated_at": _now_iso(),
                "default_reference": default_ref,
                "fallback_reference": fallback_ref,
                "effective_default": self._effective_reference(default_ref),
                "effective_fallback": (self._effective_reference(fallback_ref)
                                       if fallback_ref else None),
                "groups": groups,
                "strategies": [{"value": s, "label": STRATEGY_LABELS[s]} for s in STRATEGIES],
            }

    def state(self) -> dict:
        """完整状态深拷贝（含密码凭据，仅内部/测试用）。"""
        with self._lock:
            return json.loads(json.dumps({k: self._state[k] for k in
                                          ("schema_version", "default_reference", "fallback_reference", "groups")}))

    def _effective_reference(self, ref) -> dict:
        if not ref or ref.get("mode") != "group":
            return {"source": "direct", "label": "直连", "configured": False,
                    "available": True, "has_proxy": False, "group_id": ""}
        group = self._find_group(ref.get("group_id", ""))
        if not group:
            return {"source": "group", "label": "分组已删除", "configured": True,
                    "available": False, "has_proxy": False, "group_id": ref.get("group_id", "")}
        enabled_nodes = [n for n in group.get("nodes", []) if n.get("enabled", True)]
        available = bool(group.get("enabled", True)) and bool(enabled_nodes)
        return {"source": "group", "label": group["name"], "configured": True,
                "available": available, "has_proxy": available,
                "group_id": group["id"]}

    # ---------------------------------------------------------------- 默认出口
    def save_defaults(self, default_reference, fallback_reference=None) -> dict:
        with self._lock:
            default = self._validate_reference(default_reference, allow_none=False)
            fallback = self._validate_reference(fallback_reference, allow_none=True)
            if (fallback and default and fallback.get("mode") == default.get("mode")
                    and fallback.get("group_id") == default.get("group_id")):
                fallback = None
            self._state["default_reference"] = default
            self._state["fallback_reference"] = fallback
            self._save()
            return {"default_reference": default, "fallback_reference": fallback,
                    "effective_default": self._effective_reference(default),
                    "effective_fallback": self._effective_reference(fallback) if fallback else None}

    def _validate_reference(self, ref, *, allow_none: bool) -> dict | None:
        if ref is None:
            if allow_none:
                return None
            raise ValueError("默认出口不能为空")
        cleaned = self._clean_reference(ref)
        if cleaned is None:
            raise ValueError("代理引用格式无效（需要 direct 或 group:<分组>）")
        if cleaned["mode"] == "group" and not self._find_group(cleaned["group_id"]):
            raise ValueError("引用的代理分组不存在")
        return cleaned

    # ---------------------------------------------------------------- 分组 CRUD
    def _parse_node(self, raw, existing_nodes: dict[str, dict], index: int) -> dict:
        if isinstance(raw, str):
            raw = {"url": raw}
        if not isinstance(raw, dict):
            raise ValueError("节点格式不正确")
        node_id = _clean(raw.get("id"))
        prev = existing_nodes.get(node_id) if node_id else None
        url = _clean(raw.get("url"))
        if not url and _clean(raw.get("server")):
            url = _clean(raw.get("server"))
        if not url:
            raise ValueError("节点地址不能为空")
        if "://" not in url:
            url = "http://" + url
        if any(ch.isspace() for ch in url):
            raise ValueError("节点地址不能包含空白字符")
        try:
            merged = split_proxy_url({"server": url,
                                      "username": _clean(raw.get("username")),
                                      "password": "" if raw.get("password") is None else str(raw.get("password"))})
            server = normalize_server(str(merged.get("server") or ""))
        except ValueError as exc:
            raise ValueError(str(exc) or "节点地址格式无效") from None
        username = str(merged.get("username") or "")
        password = str(merged.get("password") or "")
        if ":" in username or any(ord(c) < 32 for c in username):
            raise ValueError("代理用户名不能包含冒号或控制字符")
        try:
            username.encode("latin-1")
            password.encode("latin-1")
        except UnicodeError:
            raise ValueError("代理账号密码只能用 Latin-1 字符") from None
        if not password and prev is not None:
            if prev.get("server") == server and _clean(prev.get("username")) == username:
                password = str(prev.get("password") or "")          # 留空=沿用旧密码
            else:
                password = ""
        name = _clean(raw.get("name"))
        health = dict((prev or {}).get("health") or _unknown_health())
        try:
            limit = int(raw.get("concurrency_limit") or 0)
        except (TypeError, ValueError):
            limit = 0
        if prev is None:
            node_id = node_id or self._new_id("pn-")
        return {
            "id": node_id,
            "name": name or (prev.get("name") if prev else "") or server.split("://", 1)[-1],
            "server": server,
            "username": username,
            "password": password,
            "enabled": raw.get("enabled", True) is not False,
            "concurrency_limit": max(0, min(limit, 10000)),
            "notes": _clean(raw.get("notes")),
            "health": health if prev is not None else _unknown_health(),
        }

    def save_group(self, patch: dict) -> dict:
        with self._lock:
            group_id = _clean(patch.get("id"))
            existing = self._find_group(group_id) if group_id else None
            if group_id and existing is None:
                raise ValueError("分组不存在")
            name = _clean(patch.get("name"))
            if not name:
                raise ValueError("分组名称不能为空")
            for g in self._state["groups"]:
                if g is not existing and g["name"].lower() == name.lower():
                    raise ValueError("分组名称已存在")
            raw_strategy = patch.get("strategy")
            if raw_strategy is None:
                strategy = (existing or {}).get("strategy", "sticky")
            elif raw_strategy in STRATEGIES:
                strategy = raw_strategy
            else:
                raise ValueError("策略无效")
            try:
                rotation = float(patch.get("rotation_interval_minutes",
                                           (existing or {}).get("rotation_interval_minutes", 0)) or 0)
            except (TypeError, ValueError):
                raise ValueError("轮换间隔必须是数字") from None
            if not 0 <= rotation <= MAX_ROTATION_MINUTES:
                raise ValueError(f"轮换间隔需在 0~{int(MAX_ROTATION_MINUTES)} 分钟之间")
            enabled = patch.get("enabled")
            if enabled is None:
                enabled = (existing or {}).get("enabled", True)
            notes = patch.get("notes") if patch.get("notes") is not None else (existing or {}).get("notes", "")
            raw_nodes = patch.get("nodes")
            if raw_nodes is None:
                nodes = list((existing or {}).get("nodes", []))
            else:
                if not isinstance(raw_nodes, list):
                    raise ValueError("nodes 必须是数组")
                prev_nodes = {n["id"]: n for n in (existing or {}).get("nodes", [])}
                nodes = []
                seen: set[str] = set()
                seen_ids: set[str] = set()
                for idx, raw in enumerate(raw_nodes):
                    node = self._parse_node(raw, prev_nodes, idx)
                    if node["id"] in seen_ids:
                        raise ValueError("节点 id 重复")
                    identity = f"{node['server']}|{node['username']}|{node['password']}"
                    if identity in seen:
                        raise ValueError(f"重复的代理节点: {node['server']}")
                    seen.add(identity)
                    seen_ids.add(node["id"])
                    nodes.append(node)
            if existing is None:
                existing = {
                    "id": self._new_id("pg-"), "name": name, "strategy": strategy,
                    "rotation_interval_minutes": rotation, "enabled": bool(enabled),
                    "notes": _clean(notes), "nodes": nodes, "assignments": {}, "cursor": 0,
                }
                self._state["groups"].append(existing)
            else:
                existing.update(name=name, strategy=strategy,
                                rotation_interval_minutes=rotation,
                                enabled=bool(enabled), notes=_clean(notes), nodes=nodes)
                valid = {n["id"] for n in nodes if n.get("enabled", True)}
                existing["assignments"] = {
                    a: n for a, n in (existing.get("assignments") or {}).items() if n in valid}
                existing["cursor"] = int(existing.get("cursor") or 0) % max(1, len(valid))
            self._save()
            return self._group_public(existing)

    def delete_group(self, group_id: str) -> dict:
        with self._lock:
            group = self._find_group(group_id)
            if not group:
                raise ValueError("分组不存在")
            if self._is_referenced(group_id):
                raise ValueError("该分组正被默认出口/备用出口引用，请先切换引用再删除")
            self._state["groups"] = [g for g in self._state["groups"] if g["id"] != group_id]
            self._save()
            return {"deleted_id": group_id}

    # ---------------------------------------------------------------- 节点导入/测试记录
    def import_nodes(self, group_id: str, text: str) -> dict:
        with self._lock:
            group = self._find_group(group_id)
            if not group:
                raise ValueError("分组不存在")
            prev_nodes = {n["id"]: n for n in group.get("nodes", [])}
            existing_identity = {f"{n['server']}|{n.get('username')}|{n.get('password')}"
                                 for n in group.get("nodes", [])}
            added_nodes = []
            invalid = []
            duplicate = 0
            for lineno, raw in enumerate(str(text or "").splitlines(), 1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    node = self._parse_node({"url": line}, prev_nodes, len(group["nodes"]))
                except ValueError as exc:
                    invalid.append({"line": lineno, "raw": line[:200], "reason": str(exc)})
                    continue
                identity = f"{node['server']}|{node['username']}|{node['password']}"
                if identity in existing_identity or identity in {
                        f"{n['server']}|{n['username']}|{n['password']}" for n in added_nodes}:
                    duplicate += 1
                    continue
                added_nodes.append(node)
            group.setdefault("nodes", []).extend(added_nodes)
            if added_nodes:
                self._save()
            return {"nodes": [node_view(n, self._node_url(n)) for n in added_nodes],
                    "added_count": len(added_nodes), "duplicate_count": duplicate,
                    "invalid_count": len(invalid), "invalid_items": invalid,
                    "group": self._group_public(group)}

    def set_health(self, group_id: str, node_id: str, health: dict) -> dict | None:
        with self._lock:
            group = self._find_group(group_id)
            if not group:
                return None
            for node in group.get("nodes", []):
                if node["id"] == node_id:
                    node["health"] = {**_unknown_health(), **{k: health.get(k) for k in
                                     ("state", "checked_at", "latency_ms", "error", "exit_ip") if k in health}}
                    self._save()
                    return dict(node["health"])
        return None

    def raw_group(self, group_id: str) -> dict | None:
        with self._lock:
            group = self._find_group(group_id)
            return json.loads(json.dumps(group)) if group else None

    # ---------------------------------------------------------------- 并发计数
    def _node_key(self, group_id: str, node_id: str) -> str:
        return f"{group_id}:{node_id}"

    def acquire_node(self, key: str | None) -> None:
        if not key:
            return
        with self._lock:
            self._inflight[key] = int(self._inflight.get(key, 0)) + 1

    def release_node(self, key: str | None) -> None:
        if not key:
            return
        with self._lock:
            left = int(self._inflight.get(key, 0)) - 1
            if left > 0:
                self._inflight[key] = left
            else:
                self._inflight.pop(key, None)

    def runtime(self) -> dict:
        with self._lock:
            inflight = dict(self._inflight)
            assignments = {g["id"]: dict(g.get("assignments") or {})
                           for g in self._state["groups"] if g.get("assignments")}
            return {"inflight": inflight, "assignments": assignments}

    # ---------------------------------------------------------------- 选择节点
    def _pick_node(self, group: dict, account_id: str | None, *, persist: bool) -> tuple[dict | None, str | None]:
        nodes = [n for n in group.get("nodes", []) if n.get("enabled", True)]
        if not nodes:
            return None, None
        strategy = group.get("strategy", "sticky")

        def key_of(node: dict) -> str:
            return self._node_key(group["id"], node["id"])

        def has_capacity(node: dict) -> bool:
            limit = int(node.get("concurrency_limit") or 0)
            return limit <= 0 or int(self._inflight.get(key_of(node), 0)) < limit

        available = [n for n in nodes if has_capacity(n)] or nodes

        def least_loaded() -> dict:
            return min(available, key=lambda n: (int(self._inflight.get(key_of(n), 0)), n["id"]))

        node = None
        if strategy == "sticky" and account_id:
            assignments = group.get("assignments") or {}
            assigned = next((n for n in nodes if n["id"] == assignments.get(account_id)), None)
            if assigned is not None:
                node = assigned if has_capacity(assigned) else least_loaded()
            else:
                counts: dict[str, int] = {}
                for nid in assignments.values():
                    counts[nid] = counts.get(nid, 0) + 1
                node = min(available, key=lambda n: (counts.get(n["id"], 0), n["id"]))
                if persist:
                    assignments[account_id] = node["id"]
                    group["assignments"] = assignments
        elif strategy == "round_robin":
            cursor = int(group.get("cursor") or 0) % len(available)
            node = available[cursor]
            if persist:
                group["cursor"] = (cursor + 1) % len(available)
        elif strategy == "time_window":
            interval = float(group.get("rotation_interval_minutes") or 0)
            if interval <= 0:
                interval = 60.0
            window = int(time.time() // (interval * 60))
            node = available[window % len(available)]
        elif strategy == "request_random":
            node = random.choice(available)
        else:  # sticky 但没有账号上下文 → 负载最少
            node = least_loaded()
        if node is None:
            return None, None
        if persist and strategy in ("sticky", "round_robin"):
            try:
                self._save()
            except OSError:
                pass
        return self._node_proxy(node), key_of(node)

    def _reference_group(self, ref) -> dict | None:
        if not isinstance(ref, dict) or ref.get("mode") != "group":
            return None
        group = self._find_group(ref.get("group_id", ""))
        if group is None or not group.get("enabled", True):
            return None
        return group

    def select_for_account(self, account_id: str | None) -> tuple[dict | None, str | None]:
        """按默认出口 → 备用出口 解析一个代理（请求时调用，会推进 sticky/轮询状态）。"""
        with self._lock:
            for ref in (self._state.get("default_reference"), self._state.get("fallback_reference")):
                group = self._reference_group(ref)
                if group is None:
                    continue
                proxy, key = self._pick_node(group, account_id, persist=True)
                if proxy:
                    return proxy, key
            return None, None

    def peek_for_account(self, account_id: str | None) -> tuple[dict | None, str | None]:
        """预看账号会用哪个出口（不落盘，用于账号列表展示）。"""
        with self._lock:
            for ref in (self._state.get("default_reference"), self._state.get("fallback_reference")):
                group = self._reference_group(ref)
                if group is None:
                    continue
                proxy, key = self._pick_node(group, account_id, persist=False)
                if proxy:
                    return proxy, key
            return None, None


def node_view(node: dict, url: str) -> dict:
    return {"id": node["id"], "name": node.get("name", ""), "url": url,
            "enabled": node.get("enabled", True),
            "concurrency_limit": int(node.get("concurrency_limit") or 0),
            "notes": node.get("notes", ""), "has_password": bool(node.get("password")),
            "health": dict(node.get("health") or _unknown_health())}
