"""imgbed 图床直传（MUSE2API_IMGBED_MODE=on）；离线，本地桩服务，不访问 muse。

Run: python tests/test_imgbed.py
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-imgbed-test-")
os.environ.update(MUSE2API_HOME=HOME.name, MUSE2API_PROFILE_ROOT=HOME.name,
                  MUSE2API_KEY="imgbed-test", MUSE2API_IMGBED_MODE="on",
                  MUSE2API_PUBLIC_BASE="")

import app  # noqa: E402
from imgbed import ImgbedClient, ImgbedError  # noqa: E402

URL = "https://img.example.test/i/2026-12-20/1797698424_muse-image_abc.png?sign=deadbeef&exp=2113058424"


class StubHandler(BaseHTTPRequestHandler):
    captured: dict = {}
    hits = 0
    status = 200

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length)
        type(self).hits += 1
        type(self).captured = {
            "path": self.path,
            "auth": self.headers.get("authorization"),
            "content_type": self.headers.get("content-type"),
            "body": body,
        }
        if self.path == "/api/delete":
            payload = b'{"ok":true}'
            self.send_response(200)
        elif type(self).status != 200:
            payload = b'{"error":"boom"}'
            self.send_response(type(self).status)
        else:
            payload = json.dumps({"url": URL, "name": "1797698424_muse-image_abc.png",
                                  "kind": "image", "size": len(body)}).encode()
            self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        payload = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def start_stub():
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class ImgbedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_stub()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        app.CFG.imgbed_mode = "on"
        app.CFG.imgbed_url = cls.base
        app.CFG.imgbed_key = "imgbed-test-key"
        cls.media = Path(app.CFG.media_dir)
        cls.media.mkdir(parents=True, exist_ok=True)
        cls.name = "fixture.png"
        (cls.media / cls.name).write_bytes(b"\x89PNG\r\n\x1a\nfixture-bytes")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        StubHandler.hits = 0
        StubHandler.captured = {}
        StubHandler.status = 200
        app.CFG.imgbed_mode = "on"
        app.CFG.imgbed_url = self.base
        app.CFG.imgbed_key = "imgbed-test-key"

    def test_client_upload_posts_multipart(self):
        client = ImgbedClient(self.base, "imgbed-test-key", timeout=10)
        result = client.upload(str(self.media / self.name), filename=self.name,
                               content_type="image/png",
                               model="muse-image-2.0", prompt="生成一只小猫")
        self.assertEqual(result["url"], URL)
        cap = StubHandler.captured
        self.assertEqual(cap["path"], "/upload")
        self.assertEqual(cap["auth"], "Bearer imgbed-test-key")
        self.assertIn("multipart/form-data", cap["content_type"])
        body = cap["body"]
        self.assertIn(b'name="file"', body)
        self.assertIn(b"fixture-bytes", body)
        self.assertIn(b'name="model"', body)
        self.assertIn(b"muse-image-2.0", body)
        self.assertIn(b'name="prompt"', body)
        self.assertIn("生成一只小猫".encode(), body)

    def test_attach_imgbed_marks_result_and_is_idempotent(self):
        res = {"filename": self.name, "size": (self.media / self.name).stat().st_size,
               "kind": "image", "path": str(self.media / self.name), "mime": "image/png"}
        app.attach_imgbed(res, kind="image", model="muse-image-2.0", prompt="小猫")
        self.assertEqual(res.get("imgbed_url"), URL)
        self.assertTrue(res.get("imgbed"))
        self.assertEqual(StubHandler.hits, 1)
        # 第二次调用不应重复上传
        app.attach_imgbed(res, kind="image", model="muse-image-2.0", prompt="小猫")
        self.assertEqual(StubHandler.hits, 1)

    def test_image_response_prefers_imgbed_url(self):
        req = app.ImageRequest(prompt="小猫", response_format="url")
        res = {"filename": self.name, "size": 12, "kind": "image",
               "imgbed_url": URL}
        body = app._image_response(req, res)
        item = body["data"][0]
        self.assertEqual(item["url"], URL)
        self.assertEqual(item["local_url"], app.media_url(self.name))

    def test_image_response_b64_drops_url(self):
        req = app.ImageRequest(prompt="小猫", response_format="b64_json")
        res = {"filename": self.name, "size": 12, "kind": "image", "imgbed_url": URL}
        item = app._image_response(req, res)["data"][0]
        self.assertNotIn("url", item)
        self.assertTrue(item["b64_json"])

    def test_upload_failure_falls_back_to_local_url(self):
        app.CFG.imgbed_url = "http://127.0.0.1:1"   # 必然拒绝连接
        res = {"filename": self.name, "size": 12, "kind": "image",
               "path": str(self.media / self.name)}
        self.assertIsNone(app.attach_imgbed(res, kind="image"))
        self.assertNotIn("imgbed_url", res)
        item = app._image_response(app.ImageRequest(prompt="x"), res)["data"][0]
        self.assertEqual(item["url"], app.media_url(self.name))
        self.assertNotIn("local_url", item)

    def test_mode_off_skips_upload(self):
        app.CFG.imgbed_mode = "off"
        app.CFG.imgbed_url = self.base
        res = {"filename": self.name, "size": 12, "kind": "image",
               "path": str(self.media / self.name)}
        self.assertIsNone(app.attach_imgbed(res, kind="image"))
        self.assertEqual(StubHandler.hits, 0)

    def test_client_rejects_error_status(self):
        StubHandler.status = 500
        client = ImgbedClient(self.base, "k", timeout=10)
        with self.assertRaises(ImgbedError):
            client.upload(str(self.media / self.name), filename=self.name)

    # ---------- 管理接口：GET / PUT /api 测试 ----------
    def test_admin_get_put_roundtrip(self):
        from fastapi import HTTPException
        d = app.set_imgbed(app.ImgbedSettings(mode="on", url=self.base + "/", key="k-1"), _=None)
        self.assertTrue(d["ok"])
        self.assertEqual(d["mode"], "on")
        self.assertEqual(d["url"], self.base)          # 末尾斜杠被 normalize
        self.assertTrue(d["has_key"])
        self.assertTrue(d["enabled"])
        state = app.get_imgbed(_=None)
        self.assertEqual(state["mode"], "on")
        # 留空 key 不覆盖已保存的 key
        app.set_imgbed(app.ImgbedSettings(mode="on", url=self.base, key=""), _=None)
        self.assertEqual(app.CFG.imgbed_key, "k-1")
        # 非法 mode
        with self.assertRaises(HTTPException):
            app.set_imgbed(app.ImgbedSettings(mode="weird", url=self.base), _=None)
        # 开启但没 URL
        app.CFG.imgbed_key = "k-1"
        with self.assertRaises(HTTPException):
            app.set_imgbed(app.ImgbedSettings(mode="on", url="", key=""), _=None)

    def test_admin_test_endpoint_uploads_and_deletes_probe(self):
        app.CFG.imgbed_mode = "on"
        app.CFG.imgbed_url = self.base
        app.CFG.imgbed_key = "k-2"
        res = app.test_imgbed(req=None, _=None)
        self.assertTrue(res["ok"])
        self.assertEqual(res["url"], URL)
        self.assertTrue(res["deleted"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
