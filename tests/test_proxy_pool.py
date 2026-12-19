"""代理池 / 代理分组（对照 gpt-api 的代理管理）；离线，不访问网络。

Run: python tests/test_proxy_pool.py
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-proxypool-test-")
os.environ.update(MUSE2API_HOME=HOME.name, MUSE2API_PROFILE_ROOT=HOME.name,
                  MUSE2API_KEY="proxypool-test")

import app  # noqa: E402
from proxy_pool import ProxyPool  # noqa: E402


class ProxyPoolUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pool-")
        self.pool = ProxyPool(os.path.join(self.tmp.name, "proxy-pool.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def make_group(self, strategy="sticky", nodes=None, **kw):
        if nodes is None:
            nodes = [{"url": "http://10.0.0.1:8080"}, {"url": "http://10.0.0.2:8080"}]
        return self.pool.save_group({
            "name": kw.get("name", "长效出口"), "strategy": strategy,
            "rotation_interval_minutes": kw.get("rotation", 0),
            "nodes": nodes,
        })

    def use_default(self, group_id):
        self.pool.save_defaults({"mode": "group", "group_id": group_id}, None)

    # ---------- 基本视图与分组 ----------
    def test_view_default_is_direct(self):
        view = self.pool.view()
        self.assertEqual(view["default_reference"], {"mode": "direct"})
        self.assertEqual(view["groups"], [])
        self.assertEqual(view["effective_default"]["source"], "direct")

    def test_create_group_normalizes_and_masks_password(self):
        group = self.pool.save_group({
            "name": "长效出口", "strategy": "sticky",
            "nodes": [{"url": "http://user:pa55@10.0.0.9:8080", "concurrency_limit": 3}],
        })
        self.assertTrue(group["id"].startswith("pg-"))
        node = group["nodes"][0]
        self.assertEqual(node["url"], "http://user@10.0.0.9:8080")     # 不回显密码
        self.assertTrue(node["has_password"])
        self.assertEqual(node["concurrency_limit"], 3)
        self.assertEqual(group["node_count"], 1)
        raw = self.pool.state()["groups"][0]["nodes"][0]
        self.assertEqual(raw["password"], "pa55")
        self.assertEqual(raw["username"], "user")

    def test_duplicate_name_and_invalid_inputs(self):
        self.make_group(name="A")
        with self.assertRaises(ValueError):
            self.make_group(name="a")                 # 名字大小写不敏感去重
        with self.assertRaises(ValueError):
            self.make_group(name="B", strategy="weird")
        with self.assertRaises(ValueError):
            self.pool.save_group({"name": "C", "nodes": [{"url": "ftp://1.2.3.4:21"}]})
        with self.assertRaises(ValueError):
            self.pool.save_group({"name": "D", "nodes": [{"url": "http://u:a@1.2.3.4:8080"},
                                                          {"url": "http://u:a@1.2.3.4:8080"}]})
        with self.assertRaises(ValueError):
            self.pool.save_group({"name": "", "nodes": []})
        with self.assertRaises(ValueError):
            self.pool.save_group({"name": "E", "rotation_interval_minutes": 99999})

    def test_password_retained_when_ui_resends_without_password(self):
        gid = self.make_group(nodes=[{"url": "http://user:secret@10.0.0.9:8080"}])["id"]
        group = self.pool.raw_group(gid)
        node = group["nodes"][0]
        self.assertEqual(node["password"], "secret")
        self.pool.save_group({"id": gid, "name": "长效出口",
                              "nodes": [{"id": node["id"], "url": node["server"],
                                         "username": "user", "password": ""}]})
        raw = self.pool.raw_group(gid)["nodes"][0]
        self.assertEqual(raw["password"], "secret")
        # 用户名改了且没给密码 → 旧密码不沿用
        self.pool.save_group({"id": gid, "name": "长效出口",
                              "nodes": [{"id": node["id"], "url": node["server"],
                                         "username": "other", "password": ""}]})
        raw = self.pool.raw_group(gid)["nodes"][0]
        self.assertEqual(raw["password"], "")

    def test_delete_group_refuses_when_referenced_then_allows(self):
        gid = self.make_group()["id"]
        self.use_default(gid)
        self.assertFalse(self.pool.view()["groups"][0]["can_delete"])
        with self.assertRaises(ValueError):
            self.pool.delete_group(gid)
        self.pool.save_defaults({"mode": "direct"}, None)
        self.pool.delete_group(gid)
        self.assertEqual(self.pool.view()["groups"], [])

    # ---------- 默认/备用出口 ----------
    def test_defaults_and_fallback_resolution(self):
        gid = self.make_group()["id"]
        self.use_default(gid)
        view = self.pool.view()
        self.assertEqual(view["effective_default"]["source"], "group")
        self.assertTrue(view["effective_default"]["available"])
        proxy, key = self.pool.select_for_account("acc-1")
        self.assertIsNotNone(proxy)
        self.assertTrue(key.startswith(gid + ":"))

    def test_defaults_validation(self):
        with self.assertRaises(ValueError):
            self.pool.save_defaults({"mode": "group", "group_id": "pg-missing"}, None)
        with self.assertRaises(ValueError):
            self.pool.save_defaults({"mode": "weird"}, None)
        self.pool.save_defaults({"mode": "direct"}, None)
        self.assertEqual(self.pool.view()["default_reference"], {"mode": "direct"})

    def test_fallback_used_when_default_group_unavailable(self):
        good = self.make_group(name="备用", nodes=[{"url": "http://10.0.0.8:8080"}])["id"]
        broken = self.make_group(name="坏组", nodes=[])["id"]
        self.pool.save_defaults({"mode": "group", "group_id": broken},
                                {"mode": "group", "group_id": good})
        proxy, _key = self.pool.select_for_account("acc-1")
        self.assertEqual(proxy["server"], "http://10.0.0.8:8080")

    # ---------- 策略 ----------
    def test_sticky_is_stable_and_balanced(self):
        gid = self.make_group(strategy="sticky")["id"]
        self.use_default(gid)
        a1, _ = self.pool.select_for_account("acc-1")
        a1_again, _ = self.pool.select_for_account("acc-1")
        self.assertEqual(a1, a1_again)
        a2, _ = self.pool.select_for_account("acc-2")
        self.assertNotEqual(a1["server"], a2["server"], "新账号应优先分到负载最少的节点")
        reloaded = ProxyPool(self.pool.path)
        self.assertEqual(reloaded.select_for_account("acc-1")[0], a1)

    def test_round_robin_rotates_in_order(self):
        gid = self.make_group(strategy="round_robin")["id"]
        self.use_default(gid)
        first, _ = self.pool.select_for_account("a")
        second, _ = self.pool.select_for_account("b")
        third, _ = self.pool.select_for_account("c")
        self.assertNotEqual(first["server"], second["server"])
        self.assertEqual(first, third)

    def test_time_window_is_deterministic_within_window(self):
        gid = self.make_group(strategy="time_window", rotation=30)["id"]
        self.use_default(gid)
        now = [1_000_000.0]
        with patch("proxy_pool.time.time", side_effect=lambda: now[0]):
            a, _ = self.pool.select_for_account("x")
            b, _ = self.pool.select_for_account("y")
            self.assertEqual(a, b)
            now[0] += 30 * 60 + 1
            c, _ = self.pool.select_for_account("x")
            self.assertNotEqual(a, c)

    def test_request_random_returns_enabled_node_only(self):
        gid = self.make_group(strategy="request_random", nodes=[
            {"url": "http://10.0.0.1:8080"},
            {"url": "http://10.0.0.2:8080", "enabled": False},
        ])["id"]
        self.use_default(gid)
        for _ in range(5):
            proxy, _key = self.pool.select_for_account("x")
            self.assertEqual(proxy["server"], "http://10.0.0.1:8080")

    def test_concurrency_limit_prefers_other_node(self):
        gid = self.make_group(strategy="request_random", nodes=[
            {"url": "http://10.0.0.1:8080", "concurrency_limit": 1},
            {"url": "http://10.0.0.2:8080", "concurrency_limit": 1},
        ])["id"]
        self.use_default(gid)
        node1_key = f"{gid}:" + self.pool.state()["groups"][0]["nodes"][0]["id"]
        self.pool.acquire_node(node1_key)
        for _ in range(5):
            proxy, _key = self.pool.select_for_account("x")
            self.assertEqual(proxy["server"], "http://10.0.0.2:8080")
        self.pool.release_node(node1_key)
        self.assertEqual(self.pool.runtime()["inflight"], {})

    # ---------- 导入 ----------
    def test_import_nodes_counts(self):
        gid = self.make_group(nodes=[{"url": "http://10.0.0.1:8080"}])["id"]
        text = "\n".join([
            "http://10.0.0.1:8080",              # 重复
            "http://10.0.0.2:8080",              # 新增
            "socks5://u:p@10.0.0.3:1080",        # 新增
            "not a proxy",                       # 无效（空白）
            "ftp://10.0.0.4:21",                 # 无效 scheme
            "",
            "# 注释跳过",
        ])
        res = self.pool.import_nodes(gid, text)
        self.assertEqual(res["added_count"], 2)
        self.assertEqual(res["duplicate_count"], 1)
        self.assertEqual(res["invalid_count"], 2)
        self.assertEqual([x["line"] for x in res["invalid_items"]], [4, 5])
        self.assertEqual(len(self.pool.raw_group(gid)["nodes"]), 3)
        # 再导入一次同一批：全部重复
        res2 = self.pool.import_nodes(gid, "http://10.0.0.2:8080\nsocks5://u:p@10.0.0.3:1080")
        self.assertEqual(res2["added_count"], 0)
        self.assertEqual(res2["duplicate_count"], 2)

    def test_set_health_updates_group_state(self):
        gid = self.make_group()["id"]
        node = self.pool.raw_group(gid)["nodes"][0]
        self.pool.set_health(gid, node["id"], {"state": "healthy", "latency_ms": 120,
                                               "checked_at": "2026-12-20T00:00:00Z",
                                               "exit_ip": "1.2.3.4"})
        group = self.pool.view()["groups"][0]
        self.assertEqual(group["health"]["state"], "healthy")
        self.assertEqual(group["health"]["latency_ms"], 120)
        self.assertEqual(group["nodes"][0]["health"]["exit_ip"], "1.2.3.4")


class ProxyPoolAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pool-app-")
        app.PROXY_POOL = ProxyPool(os.path.join(self.tmp.name, "proxy-pool.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def make_via_api(self, name="A", strategy="sticky",
                     nodes=("http://10.0.0.1:8080", "http://10.0.0.2:8080")):
        return app.save_proxy_group(app.ProxyGroupPatch(
            name=name, strategy=strategy,
            nodes=[app.ProxyNodeInput(url=u) for u in nodes]), _=None)

    def test_accounts_get_pool_proxy_when_no_own_proxy(self):
        gid = self.make_via_api()["group"]["id"]
        app.save_proxy_defaults(app.ProxyDefaultsRequest(
            default_reference=app.ProxyReferenceModel(mode="group", group_id=gid)), _=None)
        items = app._decorate_pool_proxy([
            {"id": "a1", "label": "x", "proxy": None},
            {"id": "a2", "label": "y", "proxy": {"server": "http://9.9.9.9:3128",
                                                 "username": "", "password": ""}},
        ])
        self.assertIn("pool_proxy", items[0])
        self.assertNotIn("pool_proxy", items[1])

    def test_effective_proxy_prefers_account_proxy(self):
        gid = self.make_via_api()["group"]["id"]
        app.save_proxy_defaults(app.ProxyDefaultsRequest(
            default_reference=app.ProxyReferenceModel(mode="group", group_id=gid)), _=None)
        own = {"server": "http://8.8.8.8:8080", "username": "", "password": ""}
        self.assertEqual(app._effective_proxy({"id": "a1", "proxy": own}), own)
        self.assertIn(app._effective_proxy({"id": "a1", "proxy": None})["server"],
                      ("http://10.0.0.1:8080", "http://10.0.0.2:8080"))

    def test_admin_endpoints_view_group_defaults_import(self):
        from fastapi import HTTPException
        out = self.make_via_api()
        gid = out["group"]["id"]
        view = app.proxy_view(_=None)
        self.assertEqual(view["groups"][0]["id"], gid)
        self.assertNotIn("password", view["groups"][0]["nodes"][0])
        app.save_proxy_defaults(app.ProxyDefaultsRequest(
            default_reference=app.ProxyReferenceModel(mode="group", group_id=gid),
            fallback_reference=app.ProxyReferenceModel(mode="direct")), _=None)
        self.assertEqual(app.proxy_view(_=None)["effective_default"]["source"], "group")
        imp = app.import_proxy_nodes(app.ProxyNodeImportRequest(
            group_id=gid, text="http://10.0.0.5:8080\nbad line"), _=None)
        self.assertEqual(imp["result"]["added_count"], 1)
        self.assertEqual(imp["result"]["invalid_count"], 1)
        with self.assertRaises(HTTPException):
            app.import_proxy_nodes(app.ProxyNodeImportRequest(group_id="pg-missing", text="x"), _=None)
        with self.assertRaises(HTTPException):
            app.delete_proxy_group(gid, _=None)          # 被引用，拒绝删除

    def test_admin_probe_and_group_test_update_health(self):
        out = self.make_via_api()
        gid = out["group"]["id"]
        node = out["group"]["nodes"][0]
        probe = {"ok": True, "status": 200, "latency_ms": 55, "exit_ip": "1.2.3.4",
                 "error": None, "checked_at": "2026-12-20T00:00:00Z"}
        with patch.object(app, "_probe_proxy", return_value=dict(probe)):
            single = app.test_proxy_node(app.ProxyNodeTestRequest(
                group_id=gid, node_id=node["id"]), _=None)
            self.assertTrue(single["ok"])
            group_res = app.test_proxy_group(app.ProxyGroupTestRequest(group_id=gid), _=None)
            self.assertEqual(group_res["summary"]["status"], "success")
            self.assertEqual(group_res["summary"]["succeeded"], 2)
        latest = app.proxy_view(_=None)["groups"][0]
        self.assertEqual(latest["health"]["state"], "healthy")
        self.assertEqual(latest["nodes"][0]["health"]["latency_ms"], 55)

    def test_admin_probe_failure_marks_unhealthy(self):
        out = self.make_via_api(nodes=("http://10.0.0.1:8080",))
        gid = out["group"]["id"]
        probe = {"ok": False, "status": 0, "latency_ms": 5000, "exit_ip": None,
                 "error": "connect timeout", "checked_at": "2026-12-20T00:00:00Z"}
        with patch.object(app, "_probe_proxy", return_value=dict(probe)):
            res = app.test_proxy_group(app.ProxyGroupTestRequest(group_id=gid), _=None)
        self.assertEqual(res["summary"]["status"], "failed")
        self.assertEqual(res["summary"]["tone"], "danger")
        self.assertEqual(app.proxy_view(_=None)["groups"][0]["health"]["state"], "unhealthy")


if __name__ == "__main__":
    unittest.main(verbosity=2)
