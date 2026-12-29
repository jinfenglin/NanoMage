"""Local test app for live screen activity and speech recognition."""

import argparse
import asyncio
from contextlib import suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse

from streams.speech import Whisper
from .session import Session

ASSETS = Path(__file__).parent


def application(port):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    host = f"127.0.0.1:{port}"
    whisper = None
    busy = False

    @app.get("/{name:path}")
    async def assets(name: str):
        folder = ASSETS
        if name in ("capture.js", "microphone.js"):
            folder = ASSETS.parent / "streams"
        elif name not in ("", "index.html", "monitor.css", "monitor.js"):
            return PlainTextResponse("", status_code=404)
        return FileResponse(
            folder / (name or "index.html"),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": f"default-src 'self'; img-src 'self' data:; connect-src 'self' ws://{host}; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'",
                "Permissions-Policy": "display-capture=(self), microphone=(self), camera=()",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.websocket("/live")
    async def live(socket: WebSocket, mic: bool = True):
        nonlocal busy, whisper
        if socket.headers.get("origin") != "http://" + host or socket.headers.get("host") != host:
            await socket.close(code=1008)
            return
        await socket.accept()
        if busy:
            await socket.send_json(
                dict(
                    kind="error",
                    text="A session is already running. Stop it before starting another.",
                )
            )
            await socket.close()
            return
        busy = True
        workers = []
        try:
            if mic and whisper is None:
                whisper = await asyncio.to_thread(Whisper)
            session = Session(socket.send_json, whisper if mic else None)
            workers = [asyncio.create_task(session.watch()), asyncio.create_task(session.listen())]
            await socket.send_json(dict(kind="ready"))
            while True:
                message = await socket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("text") == "stop":
                    break
                await session.receive(message.get("bytes") or b"")
            await session.finish()
            await asyncio.gather(*workers)
            await socket.send_json(dict(kind="done"))
            await socket.close()
        except WebSocketDisconnect:
            pass
        except (RuntimeError, ValueError, OSError) as exc:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.send_json(dict(kind="error", text=str(exc)[:150]))
                await socket.close()
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            busy = False

    return app


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8788)
    args = cli.parse_args()
    if not 1 <= args.port <= 65535:
        cli.error("Choose a port from 1 to 65535.")
    print(f"NanoMage · http://127.0.0.1:{args.port}", flush=True)
    uvicorn.run(
        application(args.port),
        host="127.0.0.1",
        port=args.port,
        ws_max_size=2**20,
        ws_max_queue=16,
        access_log=False,
        log_level="warning",
    )
