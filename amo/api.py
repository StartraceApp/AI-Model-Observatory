import asyncio
import csv
import io
import json
import os
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.cors import CORSMiddleware

from . import __version__
from .engine import drift_sample, ingest, purge, refresh_thread, summary
from .schema import Event, Strict, safe_name
from .storage import DEFAULTS, Store, dump, now

EXT = r"chrome-extension://[a-p]{32}"
WEB = Path(__file__).resolve().parents[1] / "web" / "dist"


class Pair(Strict):
    code: str


class Question(Strict):
    dimension: Literal[
        "math",
        "logic",
        "coding",
        "instruction",
        "context",
        "planning",
        "robustness",
        "tools",
    ]
    seed: int = Field(ge=0, le=2**31 - 1)
    difficulty: int = Field(default=2, ge=1, le=5)
    variant: int = Field(default=0, ge=0, le=100000)
    split: Literal["train", "validation", "acceptance"] = "train"


class Answer(Strict):
    reasoning_tokens: int | None = Field(default=None, ge=0, le=10**9)
    item: Question
    answer: str = Field(max_length=150000)
    target: str = Field(max_length=100)
    client: Literal["chatgpt", "codex", "local"]


def export_data(rows, kind):
    if kind == "json":
        return dump(rows).encode(), "application/json"
    flat = [
        {k: dump(v) if isinstance(v, (dict, list)) else v for k, v in row.items()}
        for row in rows
    ]
    if kind == "csv":
        out = io.StringIO()
        if flat:
            keys = sorted(set().union(*(r.keys() for r in flat)))
            writer = csv.DictWriter(out, fieldnames=keys)
            writer.writeheader()
            for row in flat:
                writer.writerow(
                    {
                        k: "'" + v
                        if isinstance(v, str)
                        and v.lstrip().startswith(("=", "+", "-", "@"))
                        else v
                        for k, v in row.items()
                    }
                )
        return out.getvalue().encode("utf-8-sig"), "text/csv"
    import pyarrow as pa
    import pyarrow.parquet as pq

    out = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(flat), out)
    return out.getvalue(), "application/octet-stream"


def create_app(store=None, port=None):
    store = store or Store()
    port = port or int(os.environ.get("AMO_PORT", "18765"))
    host = f"127.0.0.1:{port}"
    origin = "http://" + host

    async def maintain():
        while True:
            await asyncio.sleep(3600)
            await asyncio.to_thread(purge, store)

    @asynccontextmanager
    async def lifespan(app):
        from .background import BackgroundMonitor

        purge(store)
        task = asyncio.create_task(maintain())
        worker = BackgroundMonitor(store)
        finished = asyncio.Event()
        scanner = asyncio.create_task(worker.run(finished))
        try:
            yield
        finally:
            worker.stop.set()
            finished.set()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await scanner

    app = FastAPI(
        title="AMO", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin],
        allow_origin_regex=EXT,
        allow_methods=["POST", "GET"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse(
            {
                "detail": "字段格式不符合事件协议",
                "fields": [
                    list(e["loc"])
                    for e in exc.errors()
                    if e["type"] != "extra_forbidden"
                ],
            },
            422,
        )

    @app.exception_handler(ValueError)
    async def bad_value(request, exc):
        return JSONResponse({"detail": "参数无效或与现有记录冲突"}, 422)

    @app.middleware("http")
    async def protect(request, call_next):
        headers = request.headers
        src = headers.get("origin", origin)
        extension = bool(re.fullmatch(EXT, src))
        path = request.url.path
        if headers.get("host") != host or (src != origin and not extension):
            return Response(status_code=403)
        if extension and path not in ("/api/pair", "/api/events", "/api/health"):
            return Response(status_code=403)
        if request.method in ("POST", "PUT", "PATCH"):
            length = headers.get("content-length", "")
            if not length.isdigit() or int(length) > 4000000:
                return Response(status_code=413)
        if (
            path.startswith("/api/")
            and path not in ("/api/pair", "/api/health")
            and request.method != "OPTIONS"
        ):
            auth = headers.get("authorization", "")
            if not auth.startswith("Bearer ") or not store.authorized(auth[7:], src):
                return Response(status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self' ws://"
            + host
            + "; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.get("/api/health")
    def health():
        return {
            "service": "amo",
            "version": __version__,
            "dashboard": (WEB / "index.html").exists(),
        }

    @app.post("/api/pair")
    def pair(body: Pair, request: Request):
        token = store.pair(body.code.strip(), request.headers.get("origin", origin))
        if not token:
            raise HTTPException(401, "配对码无效或已过期")
        return {"token": token}

    @app.post("/api/events")
    def events(body: Event, request: Request):
        if (
            request.headers.get("origin", "").startswith("chrome-extension:")
            and body.client != "chatgpt"
        ):
            raise HTTPException(403)
        try:
            result = ingest(store, body)
        except PermissionError as exc:
            raise HTTPException(409, "采集已暂停") from exc
        if request.headers.get("origin", "").startswith("chrome-extension:"):
            r = result["record"]
            result["record"] = {
                k: r[k]
                for k in (
                    "reported_model",
                    "status",
                    "inference",
                    "comparison",
                    "conflicts",
                    "phase",
                    "metadata",
                    "timing",
                    "tools",
                    "drift",
                )
            }
        return result

    @app.websocket("/api/live")
    async def live(ws: WebSocket):
        if ws.headers.get("host") != host or ws.headers.get("origin") != origin:
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            token = await asyncio.wait_for(ws.receive_text(), timeout=5)
            if not store.authorized(token, origin):
                await ws.close(code=1008)
                return
            with store.db() as db:
                version = -1
                ticks = 0
                while True:
                    current = db.execute("PRAGMA data_version").fetchone()[0]
                    if current != version or ticks % 20 == 0:
                        if not store.authorized(token, origin):
                            await ws.close(code=1008)
                            return
                        await ws.send_json({"changed": current != version})
                        version = current
                    ticks += 1
                    await asyncio.sleep(0.75)
        except (TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
            return

    @app.get("/api/state")
    def state(limit: int = 300, offset: int = 0):
        size = max(1, min(limit, 1000))
        with store.db() as db:
            records = []
            for row in db.execute(
                "SELECT record,review FROM replies ORDER BY observed_at DESC,id LIMIT ? OFFSET ?",
                (size, max(offset, 0)),
            ):
                r = summary(row)
                r["prefix_lengths"] = list(r.pop("prefix_features", {}))
                r["features"] = {
                    k: r["features"].get(k)
                    for k in (
                        "length_chars",
                        "estimated_tokens",
                        "task",
                        "language",
                        "version",
                    )
                }
                r["timing"].pop("intervals_ms", None)
                records.append(r)
            changes = [
                dict(r) | {"evidence": json.loads(r["evidence"])}
                for r in db.execute(
                    "SELECT * FROM changes ORDER BY observed_at DESC,id DESC LIMIT 500"
                )
            ]
            tests = [
                json.loads(r[1]) | {"created": r[0]}
                for r in db.execute(
                    "SELECT created,result FROM diagnostics ORDER BY id DESC LIMIT 500"
                )
            ]
            return {
                "records": records,
                "changes": changes,
                "diagnostics": tests,
                "settings": store.settings(db),
                "total": db.execute("SELECT count(*) FROM replies").fetchone()[0],
                "version": __version__,
                "baselines": [
                    dict(r)
                    for r in db.execute(
                        "SELECT profile,version,created FROM baselines ORDER BY created DESC"
                    )
                ],
            }

    @app.get("/api/catalog")
    def catalog():
        from .catalog import inventory

        return inventory(store)

    @app.get("/api/codex-monitor")
    def codex_monitor():
        from .background import status

        return status(store)

    @app.get("/api/codex-rollouts")
    def codex_rollouts():
        from .rollout_monitor import report_path

        return report_path(store.path)

    @app.get("/api/codex-study")
    def codex_study():
        from .codex_study import study

        return study(store)

    @app.get("/api/web-audit")
    def web_audit():
        from datetime import UTC, datetime, timedelta

        from .field_audit import audit

        return audit(
            store.path,
            since=(datetime.now(UTC) - timedelta(hours=24)).isoformat(),
            limit=10,
        )

    @app.get("/api/evaluations")
    def evaluations(public: bool = False):
        result = []
        if public:
            folder = WEB.parents[1] / "experiments" / "ml"
            for name, title in (
                ("style", "统计特征"),
                ("semantic", "语义与统计特征"),
                ("task-transfer", "编程任务迁移"),
            ):
                path = folder / (name + "-report.json")
                if path.is_file():
                    report = json.loads(path.read_text(encoding="utf-8"))
                    result.append(
                        {
                            "client": "AlpacaEval 历史实验 · " + title,
                            "schemes": report["schemes"],
                        }
                    )
            return result
        for client in ("chatgpt", "codex", "local"):
            folder = store.root / "models" / client
            try:
                manifest = json.loads(
                    (folder / "active.json").read_text(encoding="utf-8")
                )
                version = manifest["version"]
                if not re.fullmatch("[a-f0-9]{32}", version):
                    continue
                report = json.loads(
                    (folder / version / "report.json").read_text(encoding="utf-8")
                )
                result.append(
                    {"client": client, "version": version, "schemes": report["schemes"]}
                )
            except (OSError, KeyError, TypeError, ValueError):
                continue
        return result

    @app.get("/api/records/{rid}")
    def detail(rid: str):
        with store.db() as db:
            row = db.execute(
                "SELECT record,review FROM replies WHERE id=?", (rid,)
            ).fetchone()
            if not row:
                raise HTTPException(404)
            from .engine import thread_evidence

            record = summary(row)
            return record | {"thread_evidence": thread_evidence(store, db, record)}

    @app.post("/api/records/{rid}/review")
    def review(rid: str, decision: Literal["approved", "quarantined", "pending"]):
        with store.db(True) as db:
            if not db.execute(
                "UPDATE replies SET review=? WHERE id=? AND phase='final'",
                (decision, rid),
            ).rowcount:
                raise HTTPException(409, "仅可审核完整回复")
        return {"review": decision}

    @app.post("/api/baselines/{profile}")
    def freeze(
        profile: str,
        restore: int | None = None,
        target_fpr: float = 0.01,
        horizon: int = 100,
        planned_blocks: int | None = None,
    ):
        from .drift import calibrate

        with store.db(True) as db:
            if restore is not None:
                row = db.execute(
                    "SELECT state FROM baselines WHERE profile=? AND version=?",
                    (profile, restore),
                ).fetchone()
                if not row:
                    raise HTTPException(404)
                state = json.loads(row[0])
            elif profile.startswith("cap-"):
                from .capability import reference

                rows = reference(db, profile)
                if len(rows) < 20:
                    raise HTTPException(409, "同层独立验证题少于 20 条")
                state = calibrate(
                    rows,
                    target_fpr=target_fpr,
                    horizon=horizon,
                    planned_blocks=planned_blocks,
                )
            else:
                rows = [
                    drift_sample(summary(r)) | {"approved": True}
                    for r in db.execute(
                        "SELECT record,review FROM replies WHERE profile=? AND phase='final' AND review='approved' ORDER BY observed_at",
                        (profile,),
                    )
                ]
                if len(rows) < 3:
                    raise HTTPException(409, "同层已审核样本不足")
                state = calibrate(
                    rows,
                    target_fpr=target_fpr,
                    horizon=horizon,
                    planned_blocks=planned_blocks,
                )
            version = db.execute(
                "SELECT coalesce(max(version),0)+1 FROM baselines WHERE profile=?",
                (profile,),
            ).fetchone()[0]
            # Routing spends a sequential error budget across baseline versions.
            # Never rewind it when restoring a historical descriptive baseline.
            current = db.execute(
                "SELECT state FROM profiles WHERE id=?", (profile,)
            ).fetchone()
            routing = json.loads(current[0]).get("routing") if current else None
            state.pop("routing", None)
            db.execute(
                "INSERT INTO baselines VALUES (?,?,?,?)",
                (profile, version, now(), dump(state)),
            )
            if routing is not None:
                state["routing"] = routing
            db.execute(
                "INSERT OR REPLACE INTO profiles VALUES (?,?,?)",
                (profile, dump(state), version),
            )
        return {"version": version, "calibrated": state.get("threshold") is not None}

    @app.delete("/api/records/{rid}")
    def delete(rid: str):
        with store.db(True) as db:
            row = db.execute(
                """SELECT conversation_id,profile,json_extract(record,'$.training_message'),
                   client,source FROM replies WHERE id=?""",
                (rid,),
            ).fetchone()
            if row:
                if (
                    row[3] == "codex"
                    and row[4] in ("live", "import")
                    and row[2]
                    and store.settings(db)["monitor_enabled"]
                ):
                    db.execute(
                        "INSERT OR REPLACE INTO cursors VALUES (?,?)",
                        ("bg:deleted:" + row[2], dump({"updated": now()})),
                    )
                db.execute("DELETE FROM replies WHERE id=?", (rid,))
                from .rollout_monitor import remove_orphans

                remove_orphans(db)
                db.execute("DELETE FROM profiles WHERE id=?", (row[1],))
                db.execute("DELETE FROM baselines WHERE profile=?", (row[1],))
                refresh_thread(db, row[0])
        return {"deleted": bool(row)}

    @app.delete("/api/data")
    def clear(confirm: str):
        from .background import reset_epoch

        if confirm != "CLEAR":
            raise HTTPException(409)
        with store.db(True) as db:
            for table in (
                "replies",
                "profiles",
                "baselines",
                "diagnostics",
                "cursors",
                "rollout_notifications",
                "rollout_behavior_weeks",
                "monitor_week_checks",
            ):
                db.execute("DELETE FROM " + table)
            if store.settings(db)["monitor_enabled"]:
                reset_epoch(db)
        with store.db() as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {"cleared": True}

    @app.post("/api/settings")
    def settings(body: dict):
        from .background import configure

        with store.db(True) as db:
            for k, v in body.items():
                if (
                    k not in DEFAULTS
                    or type(v) != type(DEFAULTS[k])
                    or k == "retention_days"
                    and not 0 <= v <= 36500
                ):
                    raise HTTPException(422, "设置无效")
            configure(db, body)
        purge(store)
        return {"ok": True}

    @app.get("/api/export/{kind}")
    def export(
        kind: Literal["json", "csv", "parquet"],
        client: str = "",
        source: str = "",
        model: str = "",
    ):
        with store.db() as db:
            rows = [
                summary(r)
                for r in db.execute(
                    """SELECT record,review FROM replies
              WHERE (?='' OR client=?) AND (?='' OR source=?) ORDER BY observed_at""",
                    (client, client, source, source),
                )
            ]
            if model:
                rows = [
                    r
                    for r in rows
                    if model.casefold()
                    in (
                        r.get("reported_model")
                        or r["metadata"].get("configured_model", "")
                    ).casefold()
                ]
        data, mime = export_data(rows, kind)
        return Response(
            data,
            media_type=mime,
            headers={"Content-Disposition": f'attachment; filename="amo.{kind}"'},
        )

    @app.post("/api/diagnostics/preview")
    def preview(body: Question):
        from .diagnostics import estimate, generate, public_item

        item = generate(**body.model_dump())
        return {"item": public_item(item), "budget": estimate([item])}

    @app.post("/api/diagnostics/score")
    def score(body: Answer):
        from .diagnostics import generate, grade, next_difficulty

        item = generate(**body.item.model_dump())
        target = safe_name(body.target)
        if not target:
            raise HTTPException(422, "请输入测试设置标识")
        with store.db(True) as db:
            if not store.settings(db)["active_enabled"]:
                raise HTTPException(409, "请先启用主动诊断")
            result = grade(item, body.answer)
            entry = dict(
                body.item.model_dump(),
                client=body.client,
                target=target,
                item_id=item["id"],
                version=item["version"],
                reasoning_tokens=body.reasoning_tokens,
                **result,
            )
            from .capability import append_score

            append_score(store, db, entry)
            history = [
                json.loads(r[0])
                for r in db.execute("SELECT result FROM diagnostics ORDER BY id")
            ]
            matched = [
                r
                for r in history
                if r["split"] == "train"
                and r["client"] == body.client
                and r["target"] == target
                and r["dimension"] == body.item.dimension
                and r["score"] is not None
            ]
        return {"result": entry, "next_difficulty": next_difficulty(matched)}

    if WEB.exists():
        app.mount("/", StaticFiles(directory=WEB, html=True), name="dashboard")
    return app
