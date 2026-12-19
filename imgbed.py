"""imgbed v2 图床客户端。

协议与 gpt-api (chatgpt2api-v3) 的 ImgbedClient 一致：
    POST {base_url}/upload
    multipart/form-data: file + model + prompt
    Authorization: Bearer <key>
响应 JSON 里的 ``url`` 是图床服务端签好的完整直链，可直接交给下游
(New API / One API 等) 拉取，不需要本地再算签名。
"""
from __future__ import annotations

import os

import requests

DEFAULT_TIMEOUT = 120


class ImgbedError(Exception):
    """图床上传失败（网络 / 鉴权 / 响应异常）。"""


class ImgbedClient:
    def __init__(self, base_url: str, key: str = "", timeout: int = DEFAULT_TIMEOUT):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.key = (key or "").strip()
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def upload(self, path: str, *, filename: str = "", content_type: str = "",
               model: str = "", prompt: str = "") -> dict:
        """上传一个本地文件，返回图床响应（至少含 ``url``）。"""
        if not self.base_url:
            raise ImgbedError("imgbed_url is required")
        if not os.path.isfile(path):
            raise ImgbedError(f"upload file not found: {path}")
        filename = filename or os.path.basename(path)
        data: dict[str, str] = {}
        if model:
            data["model"] = model
        if prompt:
            data["prompt"] = prompt
        try:
            with open(path, "rb") as fh:
                files = {"file": (filename, fh,
                                  content_type or "application/octet-stream")}
                response = requests.post(
                    f"{self.base_url}/upload", files=files, data=data,
                    headers=self._headers(), timeout=self.timeout)
        except requests.RequestException as exc:
            raise ImgbedError(f"imgbed upload request failed: {exc}") from exc
        if response.status_code != 200:
            raise ImgbedError(
                f"imgbed upload failed: HTTP {response.status_code} {response.text[:200]}")
        try:
            result = response.json() if response.text else {}
        except ValueError as exc:
            raise ImgbedError(f"imgbed upload returned invalid JSON: {response.text[:200]}") from exc
        if not isinstance(result, dict) or not str(result.get("url") or "").strip():
            raise ImgbedError(f"imgbed upload returned no url: {str(result)[:200]}")
        return result

    def health(self) -> bool:
        try:
            response = requests.get(f"{self.base_url}/api/health",
                                    headers=self._headers(), timeout=20)
            return response.status_code == 200
        except requests.RequestException:
            return False

    def delete(self, day: str, name: str) -> bool:
        try:
            response = requests.post(
                f"{self.base_url}/api/delete", json={"day": day, "name": name},
                headers=self._headers(), timeout=30)
            return response.status_code == 200
        except requests.RequestException:
            return False
