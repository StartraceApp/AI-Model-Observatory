import asyncio
import csv
import io
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from fastapi import (
    BackgroundTasks,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ConfigDict, Field, StrictBool
from starlette.middleware.cors import CORSMiddleware

from . import __version__
from .engine import drift_sample, ingest, purge, refresh_thread, summary
from .reply_link import CAPTION_PATH, caption_target
from .schema import Event, Strict, safe_name
from .storage import DEFAULTS, Store, dump, now

EXT = r"chrome-extension://[a-p]{32}"
WEB = Path(__file__).resolve().parents[1] / "web" / "dist"


class Pair(Strict):
    code: str


class TimelineBatch(Strict):
    ids: list[str] = Field(min_length=1, max_length=16)


class GrayRun(Strict):
    pack_id: str = Field(min_length=1, max_length=96)
    model: str = Field(min_length=1, max_length=64)


class GrayAnswers(Strict):
    model_config = ConfigDict(str_max_length=32768)
    pack_id: str = Field(max_length=96)
    answers: str | dict[str, str]
    offline: StrictBool


class UpdateMode(Strict):
    automatic: StrictBool


class UpdateTarget(Strict):
    version: str = Field(max_length=32)


class ProbeRequest(Strict):
    model: str | None = Field(default=None, max_length=64)
    job_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    traceone: StrictBool = False


class StationRun(Strict):
    model: str = Field(min_length=1, max_length=64)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    items: list[
        Literal[
            "digital",
            "tokenizer",
            "traceone",
            "continuity",
            "gray",
            "conversation",
            "tools",
            "route",
        ]
    ] = Field(min_length=1, max_length=8)
    confirmed: StrictBool


class StationStop(Strict):
    job_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class WebRun(Strict):
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    site: Literal["openwebui", "librechat", "compatible"]
    url: str = Field(min_length=1, max_length=512)
    model: str = Field(default="", max_length=120)
    mode: Literal["digital", "models"]
    confirmed: StrictBool


class InferenceConfig(Strict):
    mode: Literal["basic", "local", "api", "codex"]
    codex_model: str = Field(min_length=1, max_length=64)
    enhanced: StrictBool | None = None


class ReviewPreview(Strict):
    reply_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ReviewRun(Strict):
    ticket: str = Field(pattern=r"^[a-f0-9]{32}$")
    confirmed: StrictBool


class ProbeAnswers(Strict):
    model_config = ConfigDict(str_max_length=32000)
    ticket: str = Field(pattern=r"^[a-f0-9]{32}$")
    answers: list[str] = Field(min_length=3, max_length=3)


class ProbePolicy(Strict):
    enabled: StrictBool
    auto: StrictBool
    limit: int = Field(ge=1, le=3, strict=True)
    traceone: StrictBool = False
    digital: StrictBool = True
    tokenizer: StrictBool = True
    screening: StrictBool | None = None


class TraceAnswer(Strict):
    model_config = ConfigDict(str_max_length=32000)
    answer: str = Field(min_length=1, max_length=32000)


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
    from .github_update import Updates
    from .gray_weekly import WeeklyPacks
    from .inference import Inference, ReviewError, preference
    from .probes import Probes
    from .setup_options import register_setup
    from .web_probe import WebProbes

    store = store or Store()
    inference = Inference(store)
    updates = Updates(store.root)
    weekly = WeeklyPacks(store)
    probes = Probes(store)
    port = port or int(os.environ.get("AMO_PORT", "18765"))
    host = f"127.0.0.1:{port}"
    origin = "http://" + host
    web_probes = WebProbes(store, port)

    async def maintain():
        while True:
            with suppress(OSError, ValueError, sqlite3.Error):
                await asyncio.to_thread(weekly.tick)
            with suppress(OSError, ValueError):
                await asyncio.to_thread(updates.tick)
            await asyncio.sleep(3600)
            await asyncio.to_thread(purge, store)

    @asynccontextmanager
    async def lifespan(app):
        from .background import BackgroundMonitor

        purge(store)
        task = asyncio.create_task(maintain())
        worker = BackgroundMonitor(store)
        probes.open()
        finished = asyncio.Event()
        scanner = asyncio.create_task(worker.run(finished))
        try:
            yield
        finally:
            worker.stop.set()
            web_probes.close()
            probes.close()
            finished.set()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await scanner

    app = FastAPI(
        title="星鉴 · Startrace",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    register_setup(app, store, origin)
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

    @app.exception_handler(ReviewError)
    async def review_failure(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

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
            limit = 32768 if path == "/api/gray-lab/score" else 4000000
            if path.startswith("/api/probes/") or path == "/api/gray-lab/run":
                limit = 150000 if path.endswith("/score") else 2048
            if path.startswith(("/api/inference/", "/api/setup/")):
                limit = 512
            if not length.isdigit() or len(length) > 10 or int(length) > limit:
                return Response(status_code=413)
        if (
            path.startswith("/api/")
            and path not in ("/api/pair", "/api/health")
            and request.method != "OPTIONS"
        ):
            auth = headers.get("authorization", "")
            if path == CAPTION_PATH:
                if "origin" in headers or request.method != "POST":
                    return Response(status_code=403)
                target = caption_target(store, auth)
                if target is None:
                    return Response(status_code=401)
                request.state.caption_target = target
            elif not auth.startswith("Bearer ") or not store.authorized(auth[7:], src):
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

    @app.get("/api/gray-lab")
    def gray_lab():
        from .gray_lab import catalog

        return catalog(store) | {"weekly": weekly.status()}

    @app.post("/api/gray-lab/weekly")
    def configure_questions(body: UpdateMode, tasks: BackgroundTasks):
        weekly.configure(body.automatic)
        state = weekly.status()
        if body.automatic:
            tasks.add_task(weekly.tick)
            state["updating"] = True
        return state

    @app.post("/api/gray-lab/score")
    def gray_score(body: GrayAnswers):
        from .gray_lab import score

        try:
            return score(body.pack_id, body.answers, offline=body.offline, store=store)
        except ValueError:
            raise HTTPException(400, "请核对题包版本和作答格式。") from None

    @app.get("/api/gray-lab/status")
    def gray_status(job_id: str | None = None):
        return probes.gray_status(job_id)

    @app.post("/api/gray-lab/run")
    def gray_run(body: GrayRun):
        try:
            job_id = probes.gray_request(**body.model_dump())
        except PermissionError:
            raise HTTPException(
                409, "暂时不能灰测，请检查授权、监控和复测进度。"
            ) from None
        return probes.gray_status(job_id)

    @app.get("/api/inference")
    def inference_status():
        return inference.status()

    @app.post("/api/inference/config")
    def inference_config(body: InferenceConfig):
        return inference.configure(body.mode, body.codex_model, enhanced=body.enhanced)

    @app.post("/api/inference/preview")
    def inference_preview(body: ReviewPreview):
        return inference.preview(body.reply_id)

    @app.post("/api/inference/run")
    def inference_run(body: ReviewRun):
        return inference.run(body.ticket, body.confirmed)

    @app.get("/api/probes")
    def probes_status():
        return probes.snapshot()

    @app.get("/api/probes/station")
    def station_status():
        from .health_station import snapshot

        return snapshot(probes)

    @app.get("/api/probes/web")
    def web_probe_status():
        return web_probes.snapshot()

    @app.post("/api/probes/web/run")
    def web_probe_run(body: WebRun):
        try:
            return web_probes.start(**body.model_dump())
        except RuntimeError:
            raise HTTPException(409, "网页检测尚未结束或请求已处理") from None

    @app.post("/api/probes/web/stop")
    def web_probe_stop(body: StationStop):
        return web_probes.cancel(body.job_id)

    @app.post("/api/probes/station/run")
    def station_start(body: StationRun):
        from .health_station import request

        try:
            request(probes, **body.model_dump())
        except PermissionError:
            raise HTTPException(
                409, "暂时无法开始体检，请检查监控、Codex 登录状态和正在运行的任务。"
            ) from None
        return station_status()

    @app.post("/api/probes/station/stop")
    def station_stop(body: StationStop):
        from .health_station import cancel

        cancel(probes, body.job_id)
        return station_status()

    @app.post("/api/probes/config")
    def probes_config(body: ProbePolicy):
        probes.configure(**body.model_dump())
        return probes.snapshot()

    @app.post("/api/probes/challenges")
    def probes_challenges():
        return probes.challenges()

    @app.post("/api/probes/score")
    def probes_score(body: ProbeAnswers):
        return probes.score(body.ticket, body.answers)

    @app.post("/api/probes/traceone/score")
    def trace_score(body: TraceAnswer):
        from .traceone import analyze

        try:
            return analyze(body.answer)
        except OSError:
            raise HTTPException(503, "TraceOne 参考库不可用") from None

    @app.post("/api/probes/run")
    def probes_run(body: ProbeRequest):
        try:
            probes.request(**body.model_dump())
        except PermissionError:
            raise HTTPException(
                409, "无法启动复测，请检查授权、队列与监控状态。"
            ) from None
        return probes.snapshot()

    @app.get("/api/updates")
    def update_status():
        return updates.status()

    @app.post("/api/updates/check")
    def update_check():
        return updates.check()

    @app.post("/api/updates/config")
    def update_configuration(body: UpdateMode):
        return updates.configure(body.automatic)

    @app.post("/api/updates/install")
    def update_install(body: UpdateTarget):
        return updates.install(body.version)

    @app.post(CAPTION_PATH)
    async def reply_caption(request: Request):
        """Score the pending reply in memory using the same read-only path as the CLI."""
        from .reply_snapshot import draft_snapshot, format_snapshot

        if (
            request.headers.get("content-type", "").split(";")[0].strip()
            != "text/plain"
        ):
            return Response(status_code=415)
        if int(request.headers["content-length"]) > 2_000_000:
            return Response(status_code=413)
        try:
            draft = (await request.body()).decode("utf-8-sig").strip()
        except UnicodeDecodeError:
            return Response(status_code=400)
        if len(draft) > 500_000:
            return Response(status_code=413)
        result = await asyncio.to_thread(
            draft_snapshot,
            *request.state.caption_target,
            draft=draft,
            data_root=store.root,
        )
        return Response(format_snapshot(result), media_type="text/plain")

    @app.post("/api/pair")
    def pair(body: Pair, request: Request):
        code = body.code.strip()
        existing = ""
        if code.startswith("panel-"):
            if (
                request.headers.get("origin") != origin
                or not request.client
                or request.client.host != "127.0.0.1"
            ):
                raise HTTPException(403)
            auth = request.headers.get("authorization", "")
            if auth.startswith("Bearer "):
                existing = auth[7:]
        token = store.pair(
            code, request.headers.get("origin", origin), existing=existing
        )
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
                # The linked detail serves the check once, alongside its scores.
                (r.get("text_check") or {}).pop("recent", None)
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

    @app.get("/api/model-inventory")
    def model_inventory():
        from .daily_accuracy import daily_accuracy
        from .live_audit import audit
        from .model_inventory import inventory

        result = inventory(store.root)
        if result["models"] and (daily := daily_accuracy(store)) is not None:
            result["daily"] = daily
            if (trial := audit(store)) is not None:
                result["audit"] = trial
        return result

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

    def reply_behavior(index, rid, inference):
        """One independent decision for the timeline and the reply drawer."""
        from .reply_compare import behavior_summary, prefer_prediction
        from .reply_prediction import _text_decision
        from .reply_similarity import match_stored

        reference = match_stored(index, rid)
        prediction = None
        if index.settings["inference_enabled"] and index.settings["features_enabled"]:
            prediction = _text_decision(inference)
        ranked = prefer_prediction(reference, prediction)
        comparison = None if ranked else reference
        behavior = behavior_summary(
            comparison, prediction, rollouts_enabled=index.settings["rollouts_enabled"]
        )
        return behavior, reference, prediction, ranked

    @app.post("/api/timeline/behavior")
    def timeline_behavior(body: TimelineBatch):
        # Score just the visible replies. Never reclassify 300 rows on every
        # monitoring heartbeat, or send full feature records to the timeline.
        if any(not re.fullmatch(r"[a-f0-9]{32}", rid) for rid in body.ids):
            raise HTTPException(422)
        from .catalog_scope import RECEIPT_PATHS, annotate

        paths = ",".join(f"'$.{key}'" for key in RECEIPT_PATHS)
        keys = tuple(key.split(".")[-1] for key in RECEIPT_PATHS)
        result = {}
        with store.db() as db:
            index = SimpleNamespace(db=db, settings=store.settings(db))
            for rid in dict.fromkeys(body.ids):
                row = db.execute(
                    f"""SELECT json_extract(record,'$.inference'),review,
                       json_extract(record,{paths})
                       FROM replies
                    WHERE id=? AND client='codex' AND phase='final'""",
                    (rid,),
                ).fetchone()
                if row:
                    behavior, reference, _, _ = reply_behavior(
                        index, rid, json.loads(row[0] or "{}")
                    )
                    if index.settings["inference_enabled"]:
                        info = dict(zip(keys, json.loads(row[2]), strict=True), review=row[1])
                        annotate(
                            store.root, info, reference,
                            receipts=index.settings["receipts_enabled"], terminal=True,
                        )
                        if scope := info.get("catalog_scope"):
                            behavior["catalog_scope"] = scope
                    result[rid] = behavior
        return result

    @app.get("/api/records/{rid}")
    def detail(rid: str, explain: str | None = None):
        with store.db() as db:
            row = db.execute(
                "SELECT record,review FROM replies WHERE id=?", (rid,)
            ).fetchone()
            if not row:
                raise HTTPException(404)
            from .engine import thread_evidence
            from .model_inventory import catalog_shares

            record = summary(row)
            record.pop("catalog_shares", None)
            record.pop("catalog_scope", None)
            features = record.get("features")
            catalog_evidence = (
                features.pop("catalog_evidence", None)
                if isinstance(features, dict)
                else None
            )
            record["thread_evidence"] = thread_evidence(store, db, record)
            if record["client"] == "codex" and record["phase"] == "final":
                from .reply_display import model_summary

                index = SimpleNamespace(
                    db=db, settings=store.settings(db), key=store.key
                )
                if index.settings["inference_enabled"] and isinstance(
                    catalog_evidence, dict
                ):
                    mode = preference(store.root)["mode"]
                    if mode != "basic" and "auxiliary" in catalog_evidence:
                        record["review_mode"] = mode
                    if "reader" in catalog_evidence:
                        record["reader_scored"] = True
                behavior, reference, prediction, ranked = reply_behavior(
                    index, rid, record.get("inference")
                )
                record["reference_match"] = reference
                if reference and reference.get("catalog_shares"):
                    record["catalog_shares"] = reference["catalog_shares"]
                    record["reference_match"] = {
                        k: v for k, v in reference.items() if k != "catalog_shares"
                    }
                record["behavior_summary"] = behavior
                if index.settings["inference_enabled"]:
                    from .catalog_scope import annotate

                    annotate(
                        store.root, record, reference,
                        receipts=index.settings["receipts_enabled"],
                        terminal=True,
                    )
                recent = (record.get("text_check") or {}).pop("recent", None)
                if (
                    recent
                    and index.settings.get("probe_context_enabled")
                    and record.get("catalog_shares")
                ):
                    record["probe_check"] = recent
                if record.get("catalog_shares"):
                    from .review_panel import panel

                    if check := panel(index, rid, record):
                        record["multi_check"] = check
                metadata = record.get("metadata") or {}
                requested = metadata.get("requested_model_slug")
                if requested and not record.get("requested_models"):
                    record["requested_models"] = [requested]
                record["model_summary"] = model_summary(
                    {
                        "reported_model": record.get("reported_model"),
                        "reported_models": record.get("reported_models"),
                        "configured_model": metadata.get("configured_model"),
                        "requested_models": record.get("requested_models")
                        or ([requested] if requested else []),
                        "prediction": prediction,
                        "historical_match": None if ranked else reference,
                    },
                    rollouts_enabled=index.settings["rollouts_enabled"],
                )
                if explain is not None and not ranked:
                    from .reply_explanation import explain_match

                    record["match_explanation"] = explain_match(
                        index, record, explain, evidence=catalog_evidence
                    )
            if "catalog_shares" not in record and catalog_evidence:
                shares = catalog_shares(store.root, catalog_evidence)
                if shares is not None:
                    record["catalog_shares"] = shares
            return record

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
                from .probe_queue import forget_reply

                forget_reply(db, rid)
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
                "monitor_alerts",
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
        if "retention_days" in body:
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
                    if any(
                        name and model.casefold() in name.casefold()
                        for name in (
                            *(r.get("reported_models") or []),
                            r.get("reported_model"),
                            r.get("response_model"),
                            r.get("response_header_model"),
                            *(r.get("requested_models") or []),
                            r["metadata"].get("requested_model_slug"),
                            r["metadata"].get("selected_model"),
                            r["metadata"].get("configured_model"),
                        )
                    )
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
