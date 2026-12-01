"""Найменший клієнт до ASGI-застосунку — без httpx і starlette.testclient.

`starlette.testclient` вимагає httpx, якого в цьому venv немає, а решта тестів
кличе роути напряму (fake `Request`), тому клієнт нікому й не був потрібен.
Але дві перевірки без справжнього рендеру не робляться: «плита стану має
потрібний клас у HTML» і «оператор не отримує форм, яких йому не можна».
Для них — оце: GET/POST, cookie сесії, сирий текст відповіді.

Lifespan НЕ запускається навмисно: інакше піднялися б фонові воркери (пошта,
синк, VNC), і тест пішов би в мережу.
"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import quote, unquote, urlencode, urlsplit


class MiniClient:
    def __init__(self, app, client_host: str = "127.0.0.1"):
        self.app = app
        self.cookies: dict[str, str] = {}
        # Адреса клієнта в scope. Типово петля (частина роутів працює лише
        # «за цим ПК»); тести «Роботи з інших ПК» підставляють 192.168.x.
        self.client_host = client_host

    def get(self, path: str, headers: dict | None = None):
        return self._run("GET", path, None, headers)

    def post(self, path: str, data: dict | None = None, headers: dict | None = None):
        return self._run("POST", path, data or {}, headers)

    def post_json(self, path: str, payload, headers: dict | None = None):
        """POST із тілом JSON — для `/mcp`, який говорить JSON-RPC, а не формами."""
        return asyncio.run(
            self._call("POST", path, None, headers, json_body=json.dumps(payload).encode())
        )

    def post_multipart(self, path: str, fields: dict, files: dict, headers: dict | None = None):
        """POST multipart/form-data: `files` — {поле: (ім'я файлу, байти)}."""
        boundary = "kmilltestboundary7f3a"
        crlf = "\r\n"
        parts: list[bytes] = []
        for name, value in fields.items():
            head = f'--{boundary}{crlf}Content-Disposition: form-data; name="{name}"{crlf}{crlf}'
            parts.append(head.encode() + str(value).encode() + crlf.encode())
        for name, (filename, content) in files.items():
            head = (f'--{boundary}{crlf}Content-Disposition: form-data; name="{name}"; filename="{filename}"{crlf}'
                    f"Content-Type: application/octet-stream{crlf}{crlf}")
            parts.append(head.encode() + content + crlf.encode())
        body = b"".join(parts) + f"--{boundary}--{crlf}".encode()
        return asyncio.run(self._call("POST", path, None, headers, raw_body=(
            body, f"multipart/form-data; boundary={boundary}")))

    def login(self, username: str, password: str):
        return self.post("/login", {"username": username, "password": password})

    def _run(self, method: str, path: str, data: dict | None, extra: dict | None = None):
        return asyncio.run(self._call(method, path, data, extra))

    async def _call(
        self,
        method: str,
        path: str,
        data: dict | None,
        extra: dict | None = None,
        json_body: bytes | None = None,
        raw_body: tuple[bytes, str] | None = None,
    ):
        split = urlsplit(path)
        body = b""
        # client=127.0.0.1: частина роутів свідомо працює лише «за цим ПК»
        # (`loopback=True` у require_admin/require_settings_edit).
        headers: list[tuple[bytes, bytes]] = [(b"host", b"127.0.0.1:8000")]
        for name, value in (extra or {}).items():
            headers.append((name.lower().encode(), str(value).encode()))
        if self.cookies:
            jar = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            headers.append((b"cookie", jar.encode()))
        if raw_body is not None:
            body = raw_body[0]
            headers.append((b"content-type", raw_body[1].encode()))
            headers.append((b"content-length", str(len(body)).encode()))
        elif json_body is not None:
            body = json_body
            headers.append((b"content-type", b"application/json"))
            headers.append((b"content-length", str(len(body)).encode()))
        elif data is not None:
            body = urlencode(data).encode()
            headers.append((b"content-type", b"application/x-www-form-urlencoded"))
            headers.append((b"content-length", str(len(body)).encode()))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            # Як uvicorn: `path` — РОЗКОДОВАНИЙ (`%2F` → `/`, кирилиця як є),
            # `raw_path` — байти запиту як прийшли. Без цього маршрут
            # `{filename:path}` бачив би `%2F` і тест казав би 404 там, де
            # справжній сервер відповідає 200 (11.09.26, прев'ю з підтек).
            "path": unquote(split.path),
            "raw_path": quote(split.path, safe="/%:@!$&'()*+,;=-._~").encode("ascii"),
            "query_string": split.query.encode(),
            "root_path": "",
            "headers": headers,
            "client": (self.client_host, 51000),
            "server": ("127.0.0.1", 8000),
        }

        sent = False
        messages: list[dict] = []
        done = asyncio.Event()

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            # Як справжній клієнт: «відʼєднався» лише ПІСЛЯ повної відповіді.
            # Миттєвий disconnect Starlette 1.8 (13.10.26) сприймає як обрив і
            # скасовує віддачу FileResponse — тест бачив 200 з порожнім тілом,
            # хоча uvicorn файл віддає.
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)
            if message.get("type") == "http.response.pathsend" or (
                message.get("type") == "http.response.body" and not message.get("more_body")
            ):
                done.set()

        await self.app(scope, receive, send)

        status = 500
        raw_headers: list[tuple[bytes, bytes]] = []
        chunks: list[bytes] = []
        for message in messages:
            if message["type"] == "http.response.start":
                status = message["status"]
                raw_headers = message.get("headers", [])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        out: dict[str, str] = {}
        for key, value in raw_headers:
            name = key.decode().lower()
            if name == "set-cookie":
                cookie = value.decode().split(";", 1)[0]
                cname, _, cvalue = cookie.partition("=")
                if cvalue:
                    self.cookies[cname] = cvalue
                else:
                    self.cookies.pop(cname, None)
            else:
                out[name] = value.decode()
        return status, out, b"".join(chunks).decode("utf-8", "replace")


__all__ = ["MiniClient"]
