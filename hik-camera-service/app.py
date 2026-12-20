#!/usr/bin/env python3
"""Private Hik-Connect camera service for the home dashboard.

Runs on the user's laptop/home server (direct TCP egress to the Hik-Connect
stream relay is required; Muse's VM proxies raw TCP and cannot stream).
Credentials stay on that machine. The public dashboard never sees them.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
from pathlib import Path

import av
from aiohttp import web
from hikconnect.api import HikConnect

API_BASE = os.environ.get("HIK_API_BASE", "https://apiirus.hik-connectru.com")
HOST = os.environ.get("CAMERA_SERVICE_HOST", "127.0.0.1")
PORT = int(os.environ.get("CAMERA_SERVICE_PORT", "8765"))
TOKEN = os.environ.get("CAMERA_SERVICE_TOKEN", "")
CONFIG_PATH = Path(os.environ.get("HIK_CONFIG", Path(__file__).with_name("config.json")))
BOUNDARY = b"hikframe"


class CameraService:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._api: HikConnect | None = None
        self._serial: str | None = None
        self._cameras: list[dict] = []
        self._snapshots: dict[int, tuple[float, bytes]] = {}

    def _credentials(self) -> tuple[str, str] | None:
        user, password = os.environ.get("HIK_USER"), os.environ.get("HIK_PASSWORD")
        if user and password:
            return user, password
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text())
            if data.get("username") and data.get("password"):
                return data["username"], data["password"]
        return None

    def save_credentials(self, username: str, password: str) -> None:
        CONFIG_PATH.write_text(json.dumps({"username": username, "password": password}))
        CONFIG_PATH.chmod(0o600)
        self._api = None

    async def api(self) -> HikConnect:
        async with self._lock:
            if self._api is not None:
                if self._api.is_refresh_login_needed():
                    await self._api.refresh_login()
                return self._api
            creds = self._credentials()
            if creds is None:
                raise RuntimeError("credentials are not configured")
            api = HikConnect()
            api.BASE_URL = API_BASE
            await api.login(*creds)
            devices = [d async for d in api.get_devices()]
            if not devices:
                raise RuntimeError("no devices on account")
            self._serial = devices[0]["serial"]
            self._cameras = [c async for c in api.get_cameras(self._serial)]
            self._api = api
            return api

    async def status(self) -> dict:
        try:
            await self.api()
            return {
                "connected": True,
                "cameras": [
                    {"name": c["name"], "channel": c["channel_number"],
                     "signal": c["signal_status"]}
                    for c in self._cameras if c["channel_number"] <= 4
                ],
                "error": None,
            }
        except Exception as exc:
            return {"connected": False, "cameras": [], "error": str(exc)}

    async def snapshot(self, channel: int) -> bytes:
        cached = self._snapshots.get(channel)
        if cached and time.time() - cached[0] < 60:
            return cached[1]
        api = await self.api()
        img = await api.get_snapshot(self._serial, channel, is_encrypted=False)
        self._snapshots[channel] = (time.time(), img)
        return img


SERVICE = CameraService()
CORS = {"Access-Control-Allow-Origin": "*"}


def authorized(request: web.Request) -> bool:
    if not TOKEN:
        return True
    return (request.headers.get("X-Camera-Token") or request.query.get("token")) == TOKEN


async def status_handler(request: web.Request) -> web.Response:
    if not authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401, headers=CORS)
    return web.json_response(await SERVICE.status(), headers=CORS)


async def setup_handler(request: web.Request) -> web.Response:
    if request.remote not in ("127.0.0.1", "::1"):
        return web.json_response({"error": "setup is local only"}, status=403)
    data = await request.json()
    if not data.get("username") or not data.get("password"):
        return web.json_response({"error": "username and password required"}, status=400)
    SERVICE.save_credentials(data["username"], data["password"])
    return web.json_response(await SERVICE.status())


async def snapshot_handler(request: web.Request) -> web.Response:
    if not authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401, headers=CORS)
    try:
        img = await SERVICE.snapshot(int(request.match_info["channel"]))
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=502, headers=CORS)
    return web.Response(body=img, content_type="image/jpeg",
                        headers={**CORS, "Cache-Control": "no-store"})


def frame_to_jpeg(codec: av.CodecContext, data: bytes) -> bytes | None:
    jpeg = None
    for packet in codec.parse(data):
        for frame in codec.decode(packet):
            buf = io.BytesIO()
            frame.to_image().save(buf, format="JPEG", quality=78)
            jpeg = buf.getvalue()
    return jpeg


async def mjpeg_handler(request: web.Request) -> web.StreamResponse:
    if not authorized(request):
        return web.json_response({"error": "unauthorized"}, status=401, headers=CORS)
    channel = int(request.match_info["channel"])
    api = await SERVICE.api()
    response = web.StreamResponse(headers={
        **CORS,
        "Content-Type": f"multipart/x-mixed-replace; boundary={BOUNDARY.decode()}",
        "Cache-Control": "no-store",
    })
    await response.prepare(request)
    codec: av.CodecContext | None = None
    next_emit = 0.0
    try:
        main = os.environ.get("HIK_MAIN_STREAM", "0") == "1"
        async for frame in api.live_stream(SERVICE._serial, channel, main_stream=main):
            if codec is None:
                codec = av.CodecContext.create(
                    "hevc" if frame.codec == "h265" else "h264", "r")
            now = time.monotonic()
            if now < next_emit and not frame.keyframe:
                continue
            jpeg = frame_to_jpeg(codec, frame.data)
            if jpeg is None:
                continue
            next_emit = now + 1 / 6
            await response.write(
                b"--" + BOUNDARY + b"\r\nContent-Type: image/jpeg\r\n"
                + f"Content-Length: {len(jpeg)}\r\n\r\n".encode() + jpeg + b"\r\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    return response


def main() -> None:
    app = web.Application()
    app.router.add_get("/", status_handler)
    app.router.add_get("/api/status", status_handler)
    app.router.add_post("/setup", setup_handler)
    app.router.add_get(r"/api/cameras/{channel:\d+}/snapshot.jpg", snapshot_handler)
    app.router.add_get(r"/api/cameras/{channel:\d+}/mjpeg", mjpeg_handler)
    print(f"Hik camera service on http://{HOST}:{PORT} (API {API_BASE})")
    web.run_app(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
