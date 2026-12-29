"""One WebSocket per trial. Only the browser knows the target and cell positions."""

import asyncio
from contextlib import suppress
from functools import lru_cache
import os
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response

from fast import FastLoop
from fast.session import AgentSession
from harness import Target
from streams.cadence import CaptureRate
from streams.speech import Whisper

ROOT = Path(__file__).parent
ASSETS = {n: ROOT / n for n in ("grid.js", "grid.css", "score.js", "mark.svg")}
ASSETS.update({n: ROOT.parent / "streams" / n for n in ("microphone.js", "capture.js")})


class Board:
    """A click-only harness adapter. Simulated unless explicitly opted in."""

    def __init__(self, width, height, mouse=None):
        if any(type(n) is not int or not 32 <= n <= 768 for n in (width, height)):
            raise ValueError("Invalid grid image dimensions.")
        self.target = Target("window", 1, (0, 0, width, height), os.getpid())
        self.point = None
        self.mouse = mouse

    def current(self, target):
        return self.target == target and self.point is None

    async def validate(self, image, action, target):
        if image.size != self.target.bounds[2:] or not self.current(target):
            raise ValueError("Grid changed during the round.")
        if action["op"] != "click":
            raise ValueError("The agent chose an operation other than click.")
        if self.mouse:
            await self.mouse.prepare(image)

    def bind(self, command):
        if command["op"] != "click" or self.point is not None:
            raise InterruptedError("Only one grid click is allowed.")
        return self.target

    def dispatch(self, command, binding, send):
        if command["op"] != "click" or not self.current(binding):
            raise InterruptedError("Invalid grid click.")
        if self.mouse:
            self.mouse.dispatch(command["point"], send)
            self.point = command["point"]
        else:
            send(lambda: setattr(self, "point", command["point"]))

    def close(self):
        if self.mouse:
            self.mouse.close()


class MouseSocket:
    """Consume the grid-only hover acknowledgment without extending desktop controls."""

    def __init__(self, socket, mouse):
        self.socket = socket
        self.mouse = mouse

    async def receive(self):
        while True:
            message = await self.socket.receive()
            if message.get("text") != "hover":
                return message
            self.mouse.hover.set()


@lru_cache(maxsize=1)
def recognizer():
    return Whisper()


async def trial(socket, settings, *, policy=None, prefill=True):
    if not isinstance(settings, dict) or type(settings.get("mic")) is not bool:
        raise ValueError("Invalid trial settings.")
    if type(settings.get("mouse", False)) is not bool:
        raise ValueError("Invalid mouse mode.")
    auto = settings.get("auto", False)
    if type(auto) is not bool or (auto and settings["mic"]):
        raise ValueError("Auto run requires microphone input to be off.")
    mouse = None
    if settings.get("mouse"):
        from .mouse import Mouse

        mouse = Mouse()
    board = Board(settings.get("width"), settings.get("height"), mouse)
    transcribe = await asyncio.to_thread(recognizer) if settings["mic"] else None
    rate = CaptureRate()

    async def send(kind, **data):
        if rate.event(kind):
            data["fps"] = rate.fps
        if mouse and kind == "command":
            mouse.arm()
        if kind == "receipt" and data["status"] == "dispatched":
            # The browser checks the exact resolved pixel against its independent
            # answer key. End this turn before a model retry can receive credit.
            loop.cancel()
            if mouse:
                await socket.send_json(dict(kind="mouse_sent"))
            else:
                await socket.send_json(dict(kind="click", point=board.point))
        elif mouse and kind == "receipt":
            loop.cancel()
            await socket.send_json(
                dict(
                    kind="error",
                    text="Mouse stopped. "
                    + (data.get("reason") or data["status"]).replace("_", " "),
                )
            )
        else:
            await socket.send_json(dict(kind=kind, **data))

    loop = FastLoop(
        board, send, live=True, policy=policy, guard=board, max_actions=1, prefill=prefill
    )
    tasks = []
    try:
        session = AgentSession(send, loop, transcribe, rate=rate)
        await send("ready", **({"mouseTitle": mouse.title} if mouse else {}))
        if auto and mouse:
            await mouse.wait_visible()
            await send("mouse_ready")
        channel = MouseSocket(socket, mouse) if mouse else socket
        tasks = [asyncio.create_task(session.receive(channel)), asyncio.create_task(loop.run())]
        if transcribe:
            tasks.append(asyncio.create_task(session.listen()))
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        loop.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def application(port, rows=10, cols=10, rounds=10, *, prefill=True, policy=None):
    if not (1 <= port <= 65535 and 2 <= rows <= 30 and 2 <= cols <= 30 and 1 <= rounds <= 500):
        raise ValueError("Invalid grid configuration.")
    host = f"127.0.0.1:{port}"
    headers = {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            f"default-src 'self'; connect-src 'self' ws://{host}; "
            "frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        ),
        "Permissions-Policy": "microphone=(self), camera=(), display-capture=()",
        "X-Content-Type-Options": "nosniff",
    }
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/{name:path}")
    async def resource(name: str, request: Request):
        if request.headers.get("host") != host:
            return Response(status_code=403)
        if not name:
            page = (ROOT / "index.html").read_text(encoding="utf-8")
            return HTMLResponse(
                page.replace("{{rows}}", str(rows))
                .replace("{{cols}}", str(cols))
                .replace("{{rounds}}", str(rounds)),
                headers=headers,
            )
        if name in ASSETS:
            return FileResponse(ASSETS[name], headers=headers)
        return Response(status_code=404)

    @app.websocket("/trial")
    async def connect(socket: WebSocket):
        if socket.headers.get("host") != host or socket.headers.get("origin") != "http://" + host:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            settings = await asyncio.wait_for(socket.receive_json(), 10)
            await trial(socket, settings, prefill=prefill, policy=policy)
        except WebSocketDisconnect:
            pass
        except (RuntimeError, ValueError, TimeoutError, ImportError, OSError) as exc:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.send_json(dict(kind="error", text=str(exc)[:250] or "Timed out."))
        finally:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close()

    return app
