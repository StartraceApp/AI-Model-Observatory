"""One-shot, local health checks on the existing single subscription worker."""

import json
import re
from contextlib import suppress

from . import gray_lab, probes, same_history, same_name, station_verdict, traceone
from . import probe_queue as q
from . import probe_transport as transport

# These are per-confirmation ceilings, independent of the daily automatic quota.
COSTS = {
    "digital": 3,
    "tokenizer": 12,
    "traceone": 1,
    "continuity": same_name.WINDOW,
    "gray": 1,
    "conversation": 3,
    "tools": 3,
    "route": 3,
}
EXTRA_RESPONSES = {"tools": 3}


def finish_pending(job):
    for result in job["results"].values():
        if result["status"] in ("pending", "running"):
            result.update(status="cancelled", error=job["error"])


def _public(job):
    if job["status"] not in q.BUSY:
        finish_pending(job)
        if job["status"] in ("complete", "partial") and any(
            k in job["results"] for k in ("traceone", "digital")
        ):
            job["verdict"] = station_verdict.verdict(job["results"])
    return {
        k: v
        for k, v in job.items()
        if k
        not in (
            "digital",
            "tokenizer",
            "fingerprint",
            "reply_id",
            "profile",
            "trace_consent",
            "_digital_cli",
        )
    }


def snapshot(worker):
    cli = transport.executable()
    with worker.store.db() as db:
        config = q.options(db)
        model, _ = q.gray_state(db)
        config["busy"] = q.busy(db)
        continuity = same_history.summaries(db, same_history.protocol(cli))
        rows = db.execute(
            """SELECT state FROM cursors WHERE id GLOB 'probe:job:*'
            AND json_extract(state,'$.reason')=?
            ORDER BY json_extract(state,'$.status') IN ('scheduled','running') DESC,
            json_extract(state,'$.created_at') DESC, rowid DESC LIMIT 12""",
            (q.STATION,),
        ).fetchall()
    reason = None
    if not cli:
        reason = "cli_unavailable"
    config.update(ready=reason is None, reason=reason)
    try:
        targets = {
            pack["target_model"] for pack in gray_lab.catalog(worker.store)["packs"]
        }
    except (ValueError, OSError):
        targets = set()
    trace_models = (probes._trace_bank() or {}).get("models", [])
    return {
        "config": config,
        "model": model,
        "costs": COSTS,
        "continuity": continuity,
        "extra_responses": EXTRA_RESPONSES,
        "trace_models": trace_models,
        "marked_models": sorted(m for m in gray_lab.marked_models() if q.model_id(m)),
        "pair_models": [],  # Keep already open dashboards from offering the retired test.
        "gray_models": sorted(target for target in targets if target),
        "gray_generic": None in targets,
        "jobs": [_public(json.loads(row[0])) for row in rows],
    }


def _plan(model, items, store=None):
    results = {item: {"status": "pending", "calls": 0} for item in items}
    if "continuity" in results and not probes._trace_bank():
        results["continuity"]["status"] = "unsupported"
    if "traceone" in results:
        known = (probes._trace_bank() or {}).get("models", ())
        if not known or (model not in known and model not in gray_lab.marked_models()):
            results["traceone"]["status"] = "unsupported"
        elif model not in known:
            results["traceone"]["unlisted"] = True
    if "gray" in results:
        packs = gray_lab.catalog(store)["packs"]
        pack = next((p for p in packs if p["target_model"] == model), None)
        pack = pack or next((p for p in packs if p["target_model"] is None), None)
        if pack:
            results["gray"]["pack_id"] = pack["id"]
        else:
            results["gray"]["status"] = "unsupported"
    return results


def request(worker, *, model, items, request_id, confirmed):
    if (
        confirmed is not True
        or not q.model_id(model)
        or not re.fullmatch("[0-9a-f]{32}", request_id)
        or not items
        or len(set(items)) != len(items)
        or any(k not in COSTS for k in items)
    ):
        raise ValueError("invalid station request")
    uid = worker.store.key("station-v1", request_id)
    results = _plan(model, items, worker.store)
    selected = [k for k in items if results[k]["status"] == "pending"]
    if not selected:
        raise ValueError("unsupported selection")
    if not transport.executable():
        raise PermissionError()
    with worker.store.db(True) as db:
        # Idempotent even after a restart, a stop, or a lost HTTP response.
        prior = q.get(db, q.PREFIX + uid)
        if prior:
            if (prior["reason"], prior["model"], prior["items"]) != (
                q.STATION,
                model,
                items,
            ):
                raise ValueError("conflicting station request")
            return uid
        maximum = sum(COSTS[k] for k in selected)
        if "traceone" in selected and "continuity" in selected:
            maximum -= 1
        job = q.create_job(db, uid, model, q.STATION)
        job.update(
            items=items,
            results=results,
            maximum=maximum,
            maximum_responses=maximum
            + sum(EXTRA_RESPONSES.get(k, 0) for k in selected),
        )
        q.save(db, job)
        if not q.reserve(db, job, automatic=False):
            raise PermissionError()
    worker.wake.set()
    return uid


def cancel(worker, job_id):
    with worker.store.db(True) as db:
        job = q.get(db, q.PREFIX + job_id)
        if job.get("reason") != q.STATION:
            raise ValueError("invalid station job")
        if job["status"] in q.BUSY:
            job.update(status="cancelled", error="cancelled")
            finish_pending(job)
            q.save(db, job)


def _basic(kind, model, result, call, store=None):
    if kind == "digital":
        sdk = probes._detector()
        data, _ = probes.digital_probe(sdk, call)
        data["revision"] = sdk.info()["revision"]
        return data
    if kind == "tokenizer":
        return probes.tokenizer_probe(probes._detector(), call, model)
    if kind == "traceone":
        return station_verdict.analyze_trace(call(traceone.prompt())[0])
    pack = result["pack_id"]
    answer, _ = call(gray_lab.student_prompt(pack, store=store))
    try:
        data = gray_lab.score(pack, answer, offline=True, store=store)
    except ValueError:
        raise transport.ProbeError("invalid_response") from None
    gray_lab.contrast(store, model, data)
    # Keep scores and per-question correctness only, never a model's answer.
    data.pop("items")
    data["status"] = "ok" if data["verdict"] in ("strong", "mixed") else "insufficient"
    return data


def _run_item(worker, job, kind, batch):
    model = job["model"]
    result = job["results"][kind]
    result["status"] = "running"
    worker._update(job)

    def cancelled():
        if worker.stop.is_set():
            return True
        with worker.store.db() as db:
            current = q.get(db, q.PREFIX + job["id"])
            return current.get("status") != "running"

    def before():
        if result["calls"] >= COSTS[kind]:
            raise transport.ProbeError("budget")
        result["calls"] += 1
        try:
            worker._update(job, before=True)
        except transport.ProbeError:
            result["calls"] -= 1
            raise

    def after(inp, out):
        job["input_tokens"] += inp
        job["output_tokens"] += out
        worker._update(job)

    if kind in ("digital", "tokenizer", "traceone", "gray", "continuity"):
        reports = []
        compare = kind in ("digital", "traceone")
        with transport.subscription(model) as send:

            def call(prompt):
                before()
                if compare:
                    with worker.store.db() as db:
                        send.capture_receipt = worker.store.settings(db)[
                            "receipts_enabled"
                        ]
                answer, inp, out = send(prompt)
                after(inp, out)
                if compare and send.capture_receipt and getattr(send, "reported", None):
                    reports.append(send.reported)
                if kind in ("traceone", "continuity"):
                    batch.append(
                        (getattr(send, "protocol", None), same_name.feature(answer))
                    )
                return answer, inp

            if kind == "continuity":
                while len(batch) < same_name.WINDOW:
                    call(traceone.prompt())
                    if 1 < len(batch) < same_name.WINDOW:
                        worker._update(job, observations=batch)
                worker._update(job, observations=batch)
                return
            data = _basic(kind, model, result, call, worker.store)
            if compare:
                with worker.store.db() as db:
                    if not worker.store.settings(db)["receipts_enabled"]:
                        reports.clear()
                data.update(
                    receipt_total=result["calls"],
                    receipts=len(reports),
                    reported=list(dict.fromkeys(reports)),
                    mismatches=sum(v.casefold() != model.casefold() for v in reports),
                )
            if kind == "digital":
                job["_digital_cli"] = getattr(send, "protocol", None)
    else:
        from .station_tasks import run_task

        data = run_task(kind, model, worker.store.root, before, after, cancelled)
    status = data.get("status")
    result.update(
        status=status if status in ("ok", "unsupported") else "insufficient", data=data
    )
    standalone = kind == "traceone" and "continuity" not in job["items"]
    worker._update(job, observations=batch if standalone else None)


def execute(worker, job):
    error = None
    try:
        if job["automatic"] or not q.model_id(job["model"]):
            raise transport.ProbeError("policy")
        batch = []
        order = list(job["items"])
        if "traceone" in order and "continuity" in order:
            order.remove("continuity")
            order.insert(order.index("traceone") + 1, "continuity")
        for kind in order:
            if job["results"][kind]["status"] == "pending":
                if kind not in COSTS:
                    # An older queued report can still list a retired check.
                    job["results"][kind]["status"] = "unsupported"
                    continue
                _run_item(worker, job, kind, batch)
    except transport.ProbeError as exc:
        # Stop on a transport error. Never retry or spend on the remaining items.
        error = str(exc)
    except (
        OSError,
        ValueError,
        TypeError,
        ImportError,
        KeyError,
        RuntimeError,
        ArithmeticError,
    ):
        error = "bank_unavailable"
    finally:
        rows = list(job["results"].values())
        for row in rows:
            if row["status"] == "running":
                row.update(status="failed", error=error or "interrupted")
        if all(row["status"] == "ok" for row in rows):
            job.update(status="complete")
        elif any(row["status"] in ("ok", "insufficient") for row in rows):
            job.update(status="partial", error=error or "insufficient")
        else:
            job.update(status="failed", error=error or "interrupted")
        finish_pending(job)
        # A stop or monitor policy change takes precedence over any late result.
        with suppress(transport.ProbeError):
            worker._update(job)
