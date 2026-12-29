"""Serve normal conversation and the explicit desktop session on the same loopback origin."""

import asyncio
import json
import sys
from contextlib import contextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse

from . import Chat

ASSETS = Path(__file__).parent
WORKSPACE = ASSETS.parent / "workspace"


@contextmanager
def _desktop_owner(live):
    """Only one local web process may drive macOS, even across two ports."""
    if not live or sys.platform != "darwin":
        yield
        return
    import fcntl

    path = WORKSPACE.parent / ".runtime" / "desktop.lock"
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                "Live control is active in another NanoMage window. End that session first."
            ) from exc
        yield


def conversation(data):
    agent = Chat(data["model"])
    history = data["history"]
    if not isinstance(history, list) or len(history) > 12:
        raise ValueError("Invalid conversation")
    for pair in history:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(t, str) for t in pair)
        ):
            raise ValueError("Invalid turn")
        agent.history.extend(
            [{"role": "user", "content": pair[0]}, {"role": "assistant", "content": pair[1]}]
        )
    return agent, data["text"]


def stream(agent, text):
    try:
        for part in agent.reply(text):
            yield json.dumps({"text": part}) + "\n"
        yield '{"done":true}\n'
    except (RuntimeError, ValueError, OSError) as exc:
        yield json.dumps({"error": str(exc)}) + "\n"


def application(port, model="slow", *, workspace=False, settings_path=None):
    from fast.desktop import capabilities
    from fast.session import serve_agent
    from fast import settings as config

    settings_path = config.SETTINGS_FILE if settings_path is None else Path(settings_path)
    host = f"127.0.0.1:{port}"
    origin = "http://" + host
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    busy = False

    def valid(headers):
        return headers.get("host") == host and headers.get("origin") == origin

    @app.get("/{name:path}")
    async def resource(name: str, request: Request):
        if request.headers.get("host") != host:
            return PlainTextResponse("", status_code=403)
        headers = {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": f"default-src 'self'; img-src 'self' data:; connect-src 'self' ws://{host}; frame-ancestors 'none'; base-uri 'none'",
            "Permissions-Policy": "camera=(), microphone=(self), display-capture=(self)",
        }
        if not name and workspace:
            name = "desktop"
        if not name or name == "chat":
            return HTMLResponse(
                (ASSETS / "index.html").read_text().replace("{{model}}", model), headers=headers
            )
        if name in ("desktop", "desktop/", "desktop/settings"):
            return FileResponse(WORKSPACE / "index.html", headers=headers)
        if name == "desktop/config":
            try:
                payload = config.load(settings_path).payload()
            except ValueError as exc:
                payload = config.DesktopSettings().payload()
                payload["warning"] = str(exc)
            except OSError:
                return PlainTextResponse("Could not read local settings.", 500)
            return JSONResponse(payload, headers=headers)
        if name in {
            "desktop/app.js",
            "desktop/icons.js",
            "desktop/style.css",
            "desktop/mark.svg",
            "desktop/conversation.js",
            "desktop/compact.js",
            "desktop/task.js",
            "desktop/settings.js",
            "desktop/settings.css",
        }:
            return FileResponse(WORKSPACE / name.split("/")[1], headers=headers)
        if name in ("chat.js", "chat.css", "agent.js", "agent.css", "monitor.js", "voice.js"):
            return FileResponse(ASSETS / name, headers=headers)
        if name in ("capture.js", "microphone.js"):
            return FileResponse(ASSETS.parent / "streams" / name, headers=headers)
        if name == "targets":
            return capabilities()
        if name == "desktop/status":
            from inference import service

            try:
                ready = bool(await asyncio.to_thread(service, "fast", "status"))
            except (OSError, RuntimeError, ValueError):
                ready = False
            return {"ready": ready}
        return PlainTextResponse("", status_code=404)

    @app.put("/desktop/config")
    async def update_settings(request: Request):
        if (
            not valid(request.headers)
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return PlainTextResponse("", status_code=403)
        try:
            if not 0 < int(request.headers.get("content-length", 0)) <= 4096:
                raise ValueError("Invalid settings size.")
            new = config.DesktopSettings.parse(await request.json())
        except (ValueError, RecursionError) as exc:
            return PlainTextResponse(str(exc) if type(exc) is ValueError else "Invalid JSON.", 400)
        try:
            config.save(new, settings_path)
        except OSError:
            return PlainTextResponse("Could not save local settings.", 500)
        return JSONResponse(new.payload(), headers={"Cache-Control": "no-store"})

    @app.post("/chat")
    async def reply(request: Request):
        if (
            not valid(request.headers)
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return PlainTextResponse("", status_code=403)
        try:
            if not 0 < int(request.headers.get("content-length", 0)) <= 262144:
                raise ValueError
            agent, text = conversation(await request.json())
        except (ValueError, KeyError, TypeError, RecursionError):
            return PlainTextResponse("", status_code=400)
        return StreamingResponse(stream(agent, text), media_type="application/x-ndjson")

    @app.websocket("/agent")
    async def connect(socket: WebSocket):
        nonlocal busy
        if not valid(socket.headers):
            await socket.close(code=1008)
            return
        await socket.accept()

        async def send(kind, **data):
            await socket.send_json(dict(kind=kind, **data))

        if busy:
            await send("error", text="Another tab has a desktop session. Disconnect it first.")
            await socket.close()
            return
        busy = True
        try:
            settings = await asyncio.wait_for(socket.receive_json(), 10)
            if not isinstance(settings, dict):
                raise ValueError("Invalid connection settings")
            with _desktop_owner(settings.get("mode") == "live"):
                await serve_agent(socket, settings, send, config=config.load(settings_path))
        except WebSocketDisconnect:
            return
        except (
            ValueError,
            RuntimeError,
            TimeoutError,
            OSError,
            KeyError,
            TypeError,
            ImportError,
        ) as error:
            with suppress(RuntimeError, WebSocketDisconnect):
                await send("error", text=str(error)[:250] or "Session timed out.")
        finally:
            busy = False
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close()

    return app


def serve(port, model, *, workspace=False):
    if not 1 <= port <= 65535:
        raise ValueError("Choose a port from 1 to 65535")
    print(f"NanoMage chat · http://127.0.0.1:{port}/chat", flush=True)
    print(f"Desktop workspace · http://127.0.0.1:{port}/desktop", flush=True)
    uvicorn.run(
        application(port, model, workspace=workspace),
        host="127.0.0.1",
        port=port,
        ws_max_size=2**20,
        ws_max_queue=16,
        access_log=False,
        log_level="warning",
    )
