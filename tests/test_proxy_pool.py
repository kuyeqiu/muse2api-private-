"""代理池（按账号稳定分配）；离线，不访问网络。

Run: python tests/test_proxy_pool.py
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_off_strategy_never_picks(self):
        self.assertIsNone(self.pool.pick_for("acc-1"))
        self.assertIsNone(self.pool.peek_for("acc-1"))

    def test_sticky_assignment_is_stable_and_balanced(self):
        self.pool.replace("sticky", [{"server": "http://10.0.0.1:8080"},
                                     {"server": "http://10.0.0.2:8080"}])
        a1 = self.pool.pick_for("acc-1")
        a1_again = self.pool.pick_for("acc-1")
        self.assertEqual(a1, a1_again)
        a2 = self.pool.pick_for("acc-2")
        self.assertNotEqual(a1["server"], a2["server"], "两账号应分配到不同节点（负载均衡）")
        self.assertEqual(self.pool.public_state()["assigned_accounts"], 2)
        # 重开同一个池文件，分配仍稳定
        reloaded = ProxyPool(self.pool.path)
        self.assertEqual(reloaded.pick_for("acc-1"), a1)

    def test_inline_credentials_are_split_and_password_retained(self):
        state = self.pool.replace("sticky", [{"server": "http://user:pa55@10.0.0.9:8080"}])
        node = state["nodes"][0]
        self.assertEqual(node["server"], "http://10.0.0.9:8080")
        self.assertEqual(node["username"], "user")
        self.assertTrue(node["has_password"])
        # 前端不回显密码：带 id 回存但不给密码时沿用旧密码
        self.pool.replace("sticky", [{"id": node["id"], "server": node["server"],
                                      "username": node["username"]}])
        raw = self.pool.state()["nodes"][0]
        self.assertEqual(raw["password"], "pa55")

    def test_socks5_and_invalid_inputs(self):
        self.pool.replace("sticky", [{"server": "socks5://1.2.3.4:1080"}])
        self.assertEqual(self.pool.state()["nodes"][0]["server"], "socks5://1.2.3.4:1080")
        with self.assertRaises(ValueError):
            self.pool.replace("weird", [])
        with self.assertRaises(ValueError):
            self.pool.replace("sticky", [{"server": "ftp://1.2.3.4:21"}])
        with self.assertRaises(ValueError):
            self.pool.replace("sticky", [{"server": "http://1.2.3.4:8080", "username": "a:b"}])

    def test_drop_removes_assignment(self):
        self.pool.replace("sticky", [{"server": "http://10.0.0.1:8080"}])
        self.pool.pick_for("acc-x")
        self.assertEqual(self.pool.public_state()["assigned_accounts"], 1)
        self.pool.drop("acc-x")
        self.assertEqual(self.pool.public_state()["assigned_accounts"], 0)


class ProxyPoolAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pool-app-")
        app.PROXY_POOL = ProxyPool(os.path.join(self.tmp.name, "proxy-pool.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_accounts_get_pool_proxy_when_no_own_proxy(self):
        app.PROXY_POOL.replace("sticky", [{"server": "http://10.0.0.1:8080"}])
        items = app._decorate_pool_proxy([
            {"id": "a1", "label": "x", "proxy": None},
            {"id": "a2", "label": "y", "proxy": {"server": "http://9.9.9.9:3128",
                                                 "username": "", "password": ""}},
        ])
        self.assertEqual(items[0]["pool_proxy"]["server"], "http://10.0.0.1:8080")
        self.assertNotIn("pool_proxy", items[1])

    def test_effective_proxy_prefers_account_proxy(self):
        app.PROXY_POOL.replace("sticky", [{"server": "http://10.0.0.1:8080"}])
        own = {"server": "http://8.8.8.8:8080", "username": "", "password": ""}
        self.assertEqual(app._effective_proxy({"id": "a1", "proxy": own}), own)
        self.assertEqual(app._effective_proxy({"id": "a1", "proxy": None})["server"],
                         "http://10.0.0.1:8080")

    def test_admin_put_and_get(self):
        from fastapi import HTTPException
        d = app.set_proxy_pool(app.ProxyPoolSettings(
            strategy="sticky",
            nodes=[app.ProxyPoolNode(server="http://u:p@10.0.0.5:8080")]), _=None)
        self.assertTrue(d["ok"])
        self.assertEqual(d["strategy"], "sticky")
        self.assertEqual(d["nodes"][0]["server"], "http://10.0.0.5:8080")
        self.assertTrue(d["nodes"][0]["has_password"])
        self.assertNotIn("password", d["nodes"][0])          # 不回显密码
        state = app.get_proxy_pool(_=None)
        self.assertEqual(state["strategy"], "sticky")
        with self.assertRaises(HTTPException):
            app.set_proxy_pool(app.ProxyPoolSettings(strategy="bad", nodes=[]), _=None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
