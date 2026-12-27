"""仅供本机使用的监控面板和带令牌的房源接收入口。"""

import io
import logging
import secrets
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .model import ROOT, Batch, Settings
from .runtime import Preferences, Runtime
from .sources import import_file

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def create_app(cfg: Settings | None = None, *, workers=True):
    runtime = Runtime(cfg or Settings.load())

    @asynccontextmanager
    async def lifespan(app):
        if workers:
            runtime.start()
        try:
            yield
        finally:
            runtime.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def protect(request: Request, call_next):
        # 浏览器跨站表单无法设置自定义头，且本服务不开放跨域读取。
        if request.method == "POST":
            if request.url.path == "/api/ingest":
                auth = request.headers.get("authorization", "")
                if not secrets.compare_digest(auth.encode(), ("Bearer " + runtime.store.cfg.push_token).encode()):
                    return JSONResponse({"detail":"请检查接入令牌。"}, 401)
            elif request.headers.get("x-local-panel") != "1" or request.headers.get(
                "sec-fetch-site", "same-origin"
            ) not in ("same-origin", "none"):
                return JSONResponse({"detail":"请从本机控制台操作。"}, 403)
            limit = 96 if request.url.path.startswith("/api/import/") else 10
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > limit * 1024 * 1024:
                return JSONResponse({"detail":f"请指定内容长度，且不超过 {limit} 兆。"}, 413)
        res = await call_next(request)
        res.headers["Cache-Control"] = "no-store"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Referrer-Policy"] = "no-referrer"
        return res

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc):
        return JSONResponse({"detail":"输入格式有误，请检查城市名、字段类型、金额单位与时区。"}, 422)

    @app.get("/")
    def main_page():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/health")
    def health():
        return {"ok": not workers or all(job.is_alive() for job in runtime.jobs)}

    @app.get("/overview/")
    def overview():
        return FileResponse(ROOT / "static" / "overview.html")

    @app.get("/overview/{asset}")
    def overview_asset(asset: str):
        if asset not in {"style.css", "overview.js", "skyline.svg", "logo.svg", "empty.svg"}:
            raise HTTPException(404)
        return FileResponse(ROOT / "static" / asset)

    @app.get("/overview/api/summary")
    def public_summary():
        # 只返回明确允许展示的统计值，不透传内部事件、错误详情或配置。
        store = runtime.store
        s = store.summary()
        counts = {key:s[key] for key in (
            "city", "day", "total", "today", "accepted", "pending", "measured", "on_time", "now"
        )}
        meta = s["meta"]
        return {
            **counts,
            "checked": float(meta.get("last_input", 0)),
            "automatic": bool(store.cfg.feed_url or store.cfg.list_pages),
            "warning": any(meta.get(key + "_error") for key in ("feed", "page", "wx", "ding")),
            "notifications": bool(store.channels),
            "hourly": store.hourly_drops(s["now"]),
        }

    @app.get("/api/dashboard")
    def dashboard(
        page: int = Query(1, ge=1, le=1_000_000), q: str = Query("",max_length=100),
        state: Literal["all","pending","sent","late","listings"]="all",
    ):
        store = runtime.store
        rows = store.listings(page,q) if state=="listings" else store.alerts(page,q,state)
        return {"summary":store.summary(), "pages":len(store.cfg.list_pages), **rows}

    @app.post("/api/settings")
    def configure(form: Preferences):
        try:
            runtime.configure(form)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"ok":True}

    @app.post("/api/pair")
    def token():
        return {"token":runtime.store.cfg.push_token}

    @app.post("/api/ingest")
    def ingest(batch: Batch):
        store = runtime.store
        if batch.items and not any(x.city == store.cfg.city for x in batch.items):
            raise HTTPException(409, f"当前监控城市为{store.cfg.city}，请先切换城市。")
        try:
            return store.ingest(batch.items, "push")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/import/{kind}")
    async def upload(kind: Literal["csv","html"], request: Request):
        store = runtime.store
        try:
            when = float(request.headers.get("x-file-time","0"))/1000
            if kind=="html" and not (0 < when <= time.time()+1):
                raise ValueError("缺少有效的网页保存时间，请检查系统时钟。")
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / ("input." + kind)
                with path.open("wb") as file:
                    async for chunk in request.stream():
                        file.write(chunk)
                return await run_in_threadpool(import_file, store, path, when)
        except (ValidationError,UnicodeError,OverflowError):
            raise HTTPException(422,"文件内容或时间格式无效，请使用模板或保存的贝壳列表。") from None
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from None

    @app.get("/template.csv")
    def template():
        return FileResponse(ROOT / "examples" / "房源模板.csv",filename="房源模板.csv")

    @app.get("/extension.zip")
    def extension():
        folder = ROOT / "extension"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in folder.rglob("*"):
                if path.is_file() and path.suffix in {".js",".html",".css",".json",".md",".png"}:
                    archive.write(path, path.relative_to(folder))
        return Response(buffer.getvalue(),media_type="application/zip",headers={
            "Content-Disposition":'attachment; filename="house-monitor.zip"'
        })

    app.mount("/static", StaticFiles(directory=ROOT/"static"), name="static")
    return app
