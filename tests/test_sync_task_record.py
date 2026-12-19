"""同步生图也会写任务记录（任务记录页可见）；离线，不访问 muse。

Run: python tests/test_sync_task_record.py
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-sync-task-test-")
os.environ.update(MUSE2API_HOME=HOME.name, MUSE2API_PROFILE_ROOT=HOME.name,
                  MUSE2API_KEY="sync-task-test")

import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402


class SyncTaskRecordTest(unittest.TestCase):
    def fake_gen(self, prompt, kind, timeout, **kw):
        return {"filename": "abc.webp", "size": 1234, "kind": "image",
                "path": str(app.CFG.media_dir)}, "acc-fixture"

    def test_sync_image_creates_completed_task(self):
        req = app.ImageRequest(prompt="同步生图任务记录测试", response_format="url")
        before = len(app.store.tasks)
        with patch.object(app, "_run_generation", side_effect=self.fake_gen):
            out = asyncio.run(app.images_generations(req, _=None))
        self.assertEqual(len(app.store.tasks), before + 1)
        task = next(t for t in app.store.list_tasks(50) if t["prompt"] == "同步生图任务记录测试")
        self.assertEqual(task["kind"], "image")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["progress"], 100)
        self.assertEqual(task["queue_elapsed"], 0.0)
        self.assertEqual(task["elapsed"], task["total_elapsed"])
        self.assertEqual(task["result"]["filename"], "abc.webp")
        self.assertIn("/v1/media/abc.webp", task["url"])
        self.assertEqual(out["data"][0]["url"], task["url"])

    def test_sync_image_failure_creates_failed_task(self):
        def boom(prompt, kind, timeout, **kw):
            raise app.MuseGenerationError("fixture failure")

        before = len(app.store.tasks)
        with patch.object(app, "_run_generation", side_effect=boom):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(app.images_generations(app.ImageRequest(prompt="失败任务记录"), _=None))
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(len(app.store.tasks), before + 1)
        task = next(t for t in app.store.list_tasks(50) if t["prompt"] == "失败任务记录")
        self.assertEqual(task["status"], "failed")
        self.assertIn("fixture failure", task["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
