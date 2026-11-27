"""Loopback-only, read-only task and experiment viewer."""

import math
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from reprolab.core import LabError
from reprolab.reporting import build_report
from reprolab.store import Store

LABELS = {
    "prepared": "待运行",
    "running": "运行中",
    "completed": "已完成",
    "verified": "双版本验证通过",
    "candidate": "候选复现，待修复版验证",
    "cancelled": "已取消",
    "partial": "未完成",
    "failed": "执行异常",
    "not_reproduced": "未复现",
    "inconclusive": "验收未确定",
    "passed": "通过",
    "assertion_failure": "断言失败",
    "target_exception": "目标异常",
    "timeout": "超时",
    "environment_error": "环境异常",
    "import_error": "导入错误",
    "collection_error": "收集错误",
    "test_error": "测试调用错误",
    "pending": "待处理",
    "in_progress": "进行中",
    "done": "已完成",
}


def display_status(status, verification=None):
    if status in {"completed", "partial"} and verification:
        return verification.get("verdict", status)
    return status


def create_app(store: Store) -> FastAPI:
    app = FastAPI(title="ReproLab", docs_url=None, redoc_url=None, openapi_url=None)
    root = Path(__file__).parent
    app.mount("/static", StaticFiles(directory=str(root / "static")), name="static")
    templates = Jinja2Templates(directory=str(root / "templates"))
    templates.env.globals.update(labels=LABELS, display_status=display_status)

    @app.get("/", response_class=HTMLResponse)
    def index(
        request: Request, q: str = Query("", max_length=200), status: str = "", page: int = Query(1, ge=1)
    ):
        if status and status not in {
            "prepared",
            "running",
            "completed",
            "candidate",
            "cancelled",
            "partial",
            "failed",
        }:
            raise HTTPException(422, "状态筛选无效")
        term = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions = ["(r.id LIKE ? ESCAPE '\\' OR r.request LIKE ? ESCAPE '\\')"]
        params = [f"%{term}%", f"%{term}%"]
        if status == "candidate":
            conditions.append("r.status='completed' AND json_extract(v.value,'$.verdict')='candidate'")
        elif status:
            conditions.append("r.status=?")
            params.append(status)
            if status == "completed":
                conditions.append("COALESCE(json_extract(v.value,'$.verdict'),'')!='candidate'")
        query = (
            " FROM runs r LEFT JOIN objects v ON v.run_id=r.id AND v.kind='state' AND v.key='verification' WHERE "
            + " AND ".join(conditions)
        )
        with store.connect() as db:
            total = db.execute("SELECT COUNT(*)" + query, params).fetchone()[0]
            pages = max(1, math.ceil(total / 25))
            page = min(page, pages)
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT r.id,r.created,r.status,r.request,json_extract(v.value,'$.verdict') verdict"
                    + query
                    + " ORDER BY r.created DESC,r.id DESC LIMIT 25 OFFSET ?",
                    [*params, (page - 1) * 25],
                )
            ]
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "runs": rows,
                "q": q,
                "status": status,
                "page": page,
                "pages": pages,
                "total": total,
                "previous_url": "/?" + urlencode({"q": q, "status": status, "page": page - 1}),
                "next_url": "/?" + urlencode({"q": q, "status": status, "page": page + 1}),
            },
        )

    @app.get("/runs/{run_id}/status")
    def task_status(run_id: str):
        try:
            run = store.run(run_id)
        except LabError as exc:
            raise HTTPException(404, "任务不存在") from exc
        with store.connect() as db:
            event = db.execute(
                # Separate maxima let SQLite seek each covering index endpoint.
                # Timestamp order may differ from sequence order after imports.
                "SELECT (SELECT MAX(seq) FROM events WHERE run_id=?) seq,"
                "(SELECT MAX(at) FROM events WHERE run_id=?) at",
                (run_id, run_id),
            ).fetchone()
        return {
            "status": run["status"],
            "last_event_seq": event["seq"] or 0,
            "updated_at": max(run.get("updated") or run["created"], event["at"] or run["created"]),
        }

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def task(request: Request, run_id: str):
        try:
            report = build_report(store, run_id)
        except LabError as exc:
            raise HTTPException(404, "任务不存在") from exc
        tests = store.directory(run_id) / "tests"
        files = [{"name": path.name, "content": path.read_text()} for path in sorted(tests.glob("test_*.py"))]
        return templates.TemplateResponse(
            request=request,
            name="task.html",
            context={"report": report, "events": store.events(run_id), "tests": files},
        )

    @app.get("/runs/{run_id}/artifacts/{artifact_id}", response_class=PlainTextResponse)
    def artifact(run_id: str, artifact_id: str):
        try:
            return store.read_artifact(run_id, artifact_id)
        except LabError as exc:
            raise HTTPException(404, "资料不存在") from exc

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
