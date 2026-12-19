"""One-shot, local health checks on the existing single subscription worker."""

import json
import re
from contextlib import suppress

from . import gray_lab, probes, traceone
from . import probe_queue as q
from . import probe_transport as transport
from .reply_pair import LABELS as PAIR_MODELS

# These are per-confirmation ceilings, independent of the daily automatic quota.
COSTS = {
    "digital": 3,
    "tokenizer": 12,
    "traceone": 1,
    "gray": 1,
    "conversation": 3,
    "tools": 3,
    "pair": 2,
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
        )
    }


def snapshot(worker):
    with worker.store.db() as db:
        config = q.options(db)
        model, _ = q.gray_state(db)
        permitted = q.policy(db)
        config["busy"] = q.busy(db)
        rows = db.execute(
            """SELECT state FROM cursors WHERE id GLOB 'probe:job:*'
            AND json_extract(state,'$.reason')=?
            ORDER BY json_extract(state,'$.status') IN ('scheduled','running') DESC,
            json_extract(state,'$.created_at') DESC, rowid DESC LIMIT 12""",
            (q.STATION,),
        ).fetchall()
    reason = None
    if not permitted:
        reason = "monitor_paused"
    elif not transport.executable():
        reason = "cli_unavailable"
    config.update(ready=reason is None, reason=reason)
    try:
        targets = {pack["target_model"] for pack in gray_lab.catalog()["packs"]}
    except (ValueError, OSError):
        targets = set()
    return {
        "config": config,
        "model": model,
        "costs": COSTS,
        "extra_responses": EXTRA_RESPONSES,
        "trace_models": (probes._trace_bank() or {}).get("models", []),
        "pair_models": PAIR_MODELS,
        "gray_models": sorted(target for target in targets if target),
        "gray_generic": None in targets,
        "jobs": [_public(json.loads(row[0])) for row in rows],
    }


def _plan(model, items):
    results = {item: {"status": "pending", "calls": 0} for item in items}
    if "pair" in results and model not in PAIR_MODELS:
        results["pair"]["status"] = "unsupported"
    if "traceone" in results and model not in (probes._trace_bank() or {}).get(
        "models", ()
    ):
        results["traceone"]["status"] = "unsupported"
    if "gray" in results:
        packs = gray_lab.catalog()["packs"]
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
    results = _plan(model, items)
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


def _basic(kind, model, result, call):
    if kind == "digital":
        data, _ = probes.digital_probe(probes._detector(), call)
        return data
    if kind == "tokenizer":
        return probes.tokenizer_probe(probes._detector(), call, model)
    if kind == "traceone":
        return traceone.analyze(call(traceone.prompt())[0])
    pack = result["pack_id"]
    answer, _ = call(gray_lab.student_prompt(pack))
    try:
        data = gray_lab.score(pack, answer, offline=True)
    except ValueError:
        raise transport.ProbeError("invalid_response") from None
    # Keep group scores and a public summary, never a model's answer.
    data.pop("items")
    data["status"] = "ok" if data["verdict"] in ("strong", "mixed") else "insufficient"
    return data


def _run_item(worker, job, kind):
    model = job["model"]
    result = job["results"][kind]
    result["status"] = "running"
    worker._update(job)

    def cancelled():
        if worker.stop.is_set():
            return True
        with worker.store.db() as db:
            current = q.get(db, q.PREFIX + job["id"])
            return current.get("status") != "running" or not q.policy(db)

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

    if kind in ("digital", "tokenizer", "traceone", "gray"):
        with transport.subscription(model) as send:

            def call(prompt):
                before()
                answer, inp, out = send(prompt)
                after(inp, out)
                return answer, inp

            data = _basic(kind, model, result, call)
    else:
        from .station_tasks import run_task

        data = run_task(kind, model, worker.store.root, before, after, cancelled)
    status = data.get("status")
    result.update(
        status=status if status in ("ok", "unsupported") else "insufficient", data=data
    )
    worker._update(job)


def execute(worker, job):
    error = None
    try:
        if job["automatic"] or not q.model_id(job["model"]):
            raise transport.ProbeError("policy")
        for kind in job["items"]:
            if job["results"][kind]["status"] == "pending":
                _run_item(worker, job, kind)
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
