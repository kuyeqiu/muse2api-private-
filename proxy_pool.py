"""账号代理池：给没有单独绑定代理的账号稳定分配一个出口节点。

muse.ai 的会话认 cookie + IP，同一账号在固定出口上一直用才不会触发风控，
所以这里只做「按账号稳定分配」，不做按请求轮换。账号自己有代理时以账号为准。

池文件（默认 data/proxy-pool.json）：
    {"strategy": "off" | "sticky",
     "nodes": [{"id","label","server","username","password","enabled"}],
     "assignments": {"<account_id>": "<node_id>"}}
"""
from __future__ import annotations

import json
import os
import threading
import uuid

from proxy import normalize_server, split_proxy_url

STRATEGIES = ("off", "sticky")


class ProxyPool:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._state = {"strategy": "off", "nodes": [], "assignments": {}}
        self._load()

    # ---------------------------------------------------------------- 读写文件
    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        strategy = data.get("strategy")
        self._state = {
            "strategy": strategy if strategy in STRATEGIES else "off",
            "nodes": [n for n in (data.get("nodes") or [])
                      if isinstance(n, dict) and n.get("server")],
            "assignments": {str(k): str(v) for k, v in (data.get("assignments") or {}).items()},
        }

    def _save(self) -> None:
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- 对外状态
    def state(self) -> dict:
        """含密码的完整状态（仅内部/代理测试用）。"""
        with self._lock:
            return json.loads(json.dumps(self._state))

    def public_state(self) -> dict:
        with self._lock:
            nodes = [{"id": n.get("id", ""), "label": n.get("label", ""),
                      "server": n.get("server", ""), "username": n.get("username", ""),
                      "has_password": bool(n.get("password")),
                      "enabled": bool(n.get("enabled", True))}
                     for n in self._state["nodes"]]
            used: dict[str, int] = {}
            for node_id in self._state["assignments"].values():
                used[node_id] = used.get(node_id, 0) + 1
            for node in nodes:
                node["accounts"] = used.get(node["id"], 0)
            return {"strategy": self._state["strategy"],
                    "enabled": self._state["strategy"] != "off",
                    "nodes": nodes,
                    "active_nodes": sum(1 for n in nodes if n["enabled"]),
                    "assigned_accounts": len(self._state["assignments"])}

    # ---------------------------------------------------------------- 写入配置
    def replace(self, strategy: str, nodes: list[dict]) -> dict:
        strategy = (strategy or "off").strip().lower()
        if strategy not in STRATEGIES:
            raise ValueError("strategy 只能是 off / sticky")
        with self._lock:
            existing = {str(n.get("id", "")): n for n in self._state["nodes"]}
            clean = []
            seen = set()
            for raw in nodes or []:
                node = self._normalize_node(raw, existing)
                if node["id"] in seen:
                    continue
                seen.add(node["id"])
                clean.append(node)
            keep = {n["id"] for n in clean if n.get("enabled", True)}
            self._state["nodes"] = clean
            self._state["strategy"] = strategy
            self._state["assignments"] = {
                aid: nid for aid, nid in self._state["assignments"].items() if nid in keep}
            self._save()
            return self.public_state()

    @staticmethod
    def _normalize_node(raw: dict, existing: dict[str, dict]) -> dict:
        if isinstance(raw, str):
            raw = {"server": raw}
        if not isinstance(raw, dict):
            raise ValueError("代理节点格式不正确")
        merged = split_proxy_url({
            "server": str(raw.get("server") or "").strip(),
            "username": str(raw.get("username") or ""),
            "password": raw.get("password") if raw.get("password") is not None else "",
        })
        server = normalize_server(str(merged.get("server") or ""))
        username = str(merged.get("username") or "")
        password = merged.get("password")
        password = "" if password is None else str(password)
        if ":" in username or any(ord(c) < 32 for c in username):
            raise ValueError("代理用户名不能包含冒号或控制字符")
        try:
            username.encode("latin-1")
            password.encode("latin-1")
        except UnicodeError:
            raise ValueError("代理账号密码只能用 Latin-1 字符") from None
        node_id = str(raw.get("id") or "").strip()
        prev = existing.get(node_id) if node_id else None
        if prev is None:
            node_id = uuid.uuid4().hex[:10]
        if not password and prev is not None:
            password = str(prev.get("password") or "")      # 前端不回显密码：留空=沿用
        return {"id": node_id,
                "label": str(raw.get("label") or "").strip() or server,
                "server": server,
                "username": username,
                "password": password,
                "enabled": bool(raw.get("enabled", True))}

    # ---------------------------------------------------------------- 分配
    def _enabled_nodes(self) -> list[dict]:
        return [n for n in self._state["nodes"] if n.get("enabled", True)]

    def _choose(self) -> dict | None:
        nodes = self._enabled_nodes()
        if not nodes:
            return None
        counts = {n["id"]: 0 for n in nodes}
        for node_id in self._state["assignments"].values():
            if node_id in counts:
                counts[node_id] += 1
        return min(nodes, key=lambda n: (counts[n["id"]], str(n["id"])))

    @staticmethod
    def _as_proxy(node: dict) -> dict:
        return {"server": node["server"], "username": node.get("username", ""),
                "password": node.get("password", "")}

    def peek_for(self, account_id: str | None) -> dict | None:
        """预看某个账号会用哪个节点（不落盘）。"""
        if not account_id:
            return None
        with self._lock:
            if self._state["strategy"] != "sticky":
                return None
            by_id = {n["id"]: n for n in self._enabled_nodes()}
            node = by_id.get(self._state["assignments"].get(account_id))
            if node is None:
                node = self._choose()
            return self._as_proxy(node) if node else None

    def pick_for(self, account_id: str | None) -> dict | None:
        """取账号固定节点；首次使用时分配并落盘，保证同一账号始终同一出口。"""
        if not account_id:
            return None
        with self._lock:
            if self._state["strategy"] != "sticky":
                return None
            by_id = {n["id"]: n for n in self._enabled_nodes()}
            node = by_id.get(self._state["assignments"].get(account_id))
            if node is None:
                node = self._choose()
                if node is None:
                    return None
                self._state["assignments"][account_id] = node["id"]
                try:
                    self._save()
                except OSError:
                    pass
            return self._as_proxy(node)

    def drop(self, account_id: str | None) -> None:
        if not account_id:
            return
        with self._lock:
            if self._state["assignments"].pop(account_id, None) is not None:
                try:
                    self._save()
                except OSError:
                    pass
