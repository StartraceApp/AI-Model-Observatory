"""Local Dubias challenges, bounded retests and a strict transport boundary."""

import json
import math
import secrets
import sqlite3
import threading
from collections import OrderedDict
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from itertools import combinations
from time import monotonic

from . import probe_queue as q
from . import probe_transport as transport
from . import traceone
from .storage import now


def _detector():
    from . import dubias

    return dubias


def _ranked(result):
    # Never let generated numbers, prompts or provider details reach storage.
    ranked = {
        "valid": result["valid"],
        "counts": result["counts"],
        "status": result["status"],
        "ranking": [
            {k: r.get(k) for k in ("model", "family", "score", "share")}
            for r in result["ranking"][:5]
        ],
    }
    if type(result.get("stable_lead")) is bool:
        ranked["stable_lead"] = result["stable_lead"]
    if result.get("repeated_sequence") is True:
        ranked["repeated_sequence"] = True
    return ranked


def _trace_bank():
    try:
        return {**traceone.info(), "prompt": traceone.prompt()}
    except (OSError, ValueError):
        return None


def _profile(result):
    """Only keep anonymous model shares, in stable order within one Dubias revision."""
    if (
        result["status"] != "ok"
        or result["valid"] != 3
        or result.get("repeated_sequence")
    ):
        return None
    values = [
        r.get("share") for r in sorted(result["ranking"], key=lambda r: r["model"])
    ]
    if len(values) < 2 or not all(
        type(x) in (int, float) and 0 <= x <= 1 for x in values
    ):
        return None
    return values if math.isclose(math.fsum(values), 1, abs_tol=1e-6) else None


def digital_probe(sdk, call, *, check_stability=False):
    questions = sdk.challenges()
    if len(questions) != 3:
        raise transport.ProbeError("invalid_response")
    answers = [call(item["prompt"])[0] for item in questions]
    result = sdk.analyze(questions, answers)
    ranked = _ranked(result)
    if check_stability and "stable_lead" not in ranked:
        ranked["stable_lead"] = sdk.stable_lead(questions, answers, result)
    return ranked, _profile(result)


def tokenizer_probe(sdk, call, model, maximum=12):
    result = sdk.probe_tokenizer(
        lambda prompt: call(prompt)[1], model, max_calls=maximum
    )
    return {
        k: result.get(k)
        for k in (
            "status",
            "kind",
            "calls",
            "family",
            "match",
            "share",
            "reason",
            "baseline_delta",
        )
    }


def _stability(job, history):
    """Descriptive two-window comparison, never an automatic alert or reroute label."""
    recent = [job] + [
        prev
        for prev in history
        if prev["id"] != job["id"]
        and prev.get("reason") != q.SCREEN
        and prev["model"] == job["model"]
        and prev.get("revision") == job["revision"]
        and prev["status"] in ("complete", "partial")
        and bool(prev.get("traceone")) == bool(job.get("traceone"))
    ]

    def family(item):
        tok = item.get("tokenizer") or {}
        if tok.get("kind") == "exact" and (tok.get("share") or 0) >= 0.9:
            return tok.get("family")

    now_family = family(job)
    old_family = next((family(x) for x in recent[1:] if family(x)), None)
    out = {
        "tokenizer_changed": now_family != old_family
        if now_family and old_family
        else None
    }
    sample = job.get("profile")
    if not sample:
        return out
    rows = [
        item["profile"]
        for item in recent
        if isinstance(item.get("profile"), list) and len(item["profile"]) == len(sample)
    ][:10]
    out["groups"] = len(rows)
    if len(rows) != 10:
        return out

    # Five independent groups per window. Compare mean distributions with
    # Jensen–Shannon divergence (bits), permuting whole groups, never tokens.
    def divergence(indices):
        total = 0.0
        for column in zip(*rows, strict=True):
            p = math.fsum(column[i] for i in indices) / 5
            q = math.fsum(column[i] for i in range(10) if i not in indices) / 5
            mean = (p + q) / 2
            total += sum(v * math.log2(v / mean) for v in (p, q) if v) / 2
        return max(0.0, total)

    observed = divergence(range(5))
    at_least = sum(
        divergence(ids) >= observed - 1e-12 for ids in combinations(range(10), 5)
    )
    return {**out, "js_bits": observed, "tail": at_least / math.comb(10, 5)}


class Probes:
    def __init__(self, store):
        self.store = store
        self.tickets = OrderedDict()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None

    def _bank(self):
        try:
            return _detector().info()
        except (ImportError, ValueError, OSError, KeyError, RuntimeError):
            return None

    def snapshot(self):
        from .receipt_setup import connection_state

        with self.store.db() as db:
            config = q.options(db)
            jobs = q.jobs(db, include_station=False)
            config["busy"] = q.busy(db)
            permitted = q.policy(db)
            flags = self.store.settings(db)
            config["screen_checks"] = bool(
                permitted and flags["inference_enabled"] and flags["drift_enabled"]
            )
            if config["screening"]:
                from .screen_jobs import activity

                counts = activity(db)
                config["screen_activity"] = {
                    "checked": sum(counts.values()),
                    "limited": counts.get("limit", 0),
                    "unsupported": counts.get("unsupported", 0),
                    "busy": counts.get("busy", 0),
                }
            history = q.backend_history(db)
        bank = self._bank()
        reason = None
        if not bank:
            reason = "bank_unavailable"
        elif not permitted:
            reason = "monitor_paused"
        elif not transport.executable():
            reason = "cli_unavailable"
        config.update(
            ready=reason is None,
            reason=reason,
            receipt=connection_state(self.store.root),
        )
        return {
            "bank": bank,
            "traceone": _trace_bank(),
            "config": config,
            "backend_history": history,
            "jobs": [
                {
                    k: v
                    for k, v in j.items()
                    if k
                    not in (
                        "profile",
                        "trace_consent",
                        "_auto_epoch",
                        "_trace_epoch",
                        "_digital_cli",
                        "_screen_refs",
                        "_screen_digital_calls",
                    )
                }
                for j in jobs
                if j["reason"] != q.GRAY
            ][:40],
        }

    def gray_status(self, job_id=None):
        with self.store.db() as db:
            model, job = q.gray_state(db, job_id)
            conf = q.options(db)
            busy = q.busy(db)
        reason = None
        if not conf["enabled"]:
            reason = "disabled"
        elif busy:
            reason = "busy"
        elif not transport.executable():
            reason = "cli_unavailable"
        return {
            **conf,
            "model": model,
            "job": job,
            "ready": reason is None,
            "reason": reason,
        }

    def gray_request(self, pack_id, model):
        from .gray_lab import student_prompt

        if not q.model_id(model):
            raise ValueError("invalid target")
        student_prompt(pack_id, store=self.store)
        if not transport.executable():
            raise PermissionError()
        uid = secrets.token_hex(16)
        with self.store.db(True) as db:
            job = q.create_job(db, uid, model, q.GRAY)
            job.update(pack_id=pack_id, score=None)
            q.save(db, job)
            if not q.reserve(db, job, automatic=False):
                raise PermissionError()
        self.wake.set()
        return uid

    def challenges(self):
        questions = _detector().challenges()
        token = secrets.token_hex(16)
        with self.lock:
            self.tickets[token] = (monotonic(), questions)
            while len(self.tickets) > 32:
                self.tickets.popitem(last=False)
        return {"ticket": token, "questions": questions}

    def score(self, ticket, answers):
        with self.lock:
            entry = self.tickets.get(ticket)
        if not entry or monotonic() - entry[0] > 7200 or len(answers) != 3:
            raise ValueError("expired challenge")
        return _ranked(_detector().analyze(entry[1], answers))

    def configure(self, **kw):
        if kw.get("traceone") and not _trace_bank():
            raise ValueError("TraceOne unavailable")
        with self.store.db(True) as db:
            q.configure(db, **kw)
        self.wake.set()

    def request(self, model=None, job_id=None, traceone=False):
        if bool(model) == bool(job_id) or (model and not q.model_id(model)):
            raise ValueError("invalid target")
        if not self._bank() or not transport.executable():
            raise PermissionError()
        with self.store.db(True) as db:
            if job_id:
                job = q.get(db, q.PREFIX + job_id)
            else:
                job = q.create_job(db, secrets.token_hex(16), model, "manual")
            if (
                not job
                or job["reason"] in (q.GRAY, q.STATION)
                or not q.reserve(db, job, automatic=False, traceone=traceone)
            ):
                raise PermissionError()
        self.wake.set()

    def open(self):
        # Do not silently resend a charged attempt after a crash or a restart.
        from .probe_context import seal

        with self.store.db(True) as db:
            cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
            for job in q.jobs(db):
                if job["status"] in q.BUSY:
                    job.update(status="failed", error="interrupted")
                    if job["reason"] == q.STATION:
                        from .health_station import finish_pending

                        finish_pending(job)
                    q.save(db, job)
                elif (
                    job.get("status") == "complete"
                    and not job.get("finished_at")
                    and not job.get("daily_check")
                    and (job.get("started") or "") >= cutoff
                    and self.store.settings(db).get("probe_context_enabled")
                ):
                    # We can prove a legacy check had finished by *now*, never
                    # assume that it was available at its earlier start time.
                    seal(job, now(), legacy=True)
                    if job.get("daily_check"):
                        q.save(db, job)
            q.prime(db)
        self.thread = threading.Thread(
            target=self._work, name="startrace-probes", daemon=True
        )
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=1)

    def _next(self):
        # Most scans need only the two small rows below, with no CLI calls.
        with self.store.db() as db:
            conf = q.options(db)
            if not (conf["auto"] and conf["remaining"] and q.policy(db)) and not q.busy(
                db
            ):
                return None
            if not db.execute("""SELECT 1 FROM cursors WHERE id GLOB 'probe:job:*'
                AND json_extract(state,'$.status') IN ('scheduled','queued') LIMIT 1""").fetchone():
                return None
        with self.store.db(True) as db:
            conf = q.options(db)
            row = db.execute("""SELECT state FROM cursors WHERE id GLOB 'probe:job:*'
                AND json_extract(state,'$.status')='scheduled' LIMIT 1""").fetchone()
            job = json.loads(row[0]) if row else None
            if job and not q.job_allowed(db, job, automatic=job["automatic"]):
                if job["reason"] == q.SCREEN:
                    job.update(status="cancelled", error="policy")
                    q.save(db, job)
                return None
            if (
                not job
                and conf["auto"]
                and conf["remaining"]
                and q.policy(db)
                and not q.busy(db)
            ):
                cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
                trace_models = (
                    (_trace_bank() or {}).get("models", ()) if conf["traceone"] else ()
                )
                rows = db.execute(
                    """SELECT state FROM cursors WHERE id GLOB 'probe:job:*'
                    AND json_extract(state,'$.status')='queued'
                    AND (json_extract(state,'$.created_at') >= ? OR json_extract(state,'$.reason')=?)
                    ORDER BY json_extract(state,'$.reason')=?,json_extract(state,'$.created_at'),rowid""",
                    (cutoff, q.SCREEN, q.SCREEN),
                ).fetchall()
                for row in rows:
                    candidate = json.loads(row[0])
                    if q.reserve(
                        db, candidate, automatic=True, trace_models=trace_models
                    ):
                        job = candidate
                        break
                    if candidate["reason"] == q.SCREEN:
                        candidate.update(status="cancelled", error="policy")
                        q.save(db, candidate)
            if job:
                job.update(status="running", started=now())
                q.save(db, job)
            return job

    def _update(self, job, *, before=False, trace=False, item=None, observations=None):
        with self.store.db(True) as db:
            saved = q.get(db, q.PREFIX + job["id"])
            if (
                saved.get("status") != "running"
                or saved.get("started") != job["started"]
            ):
                raise transport.ProbeError("interrupted")
            if before:
                conf = q.options(db)
                mode = q.setting(db, q.MODE) if job["automatic"] or trace else {}
                if (
                    not q.job_allowed(db, job, automatic=job["automatic"])
                    or (not conf["enabled"] and job["reason"] != q.STATION)
                    or self.stop.is_set()
                    or (
                        job["automatic"]
                        and (
                            not conf["auto"]
                            or job["day"] != q.today()
                            or (item and not conf[item])
                            or job["created_at"] < mode["since"]
                            or saved.get("_auto_epoch", 0) != mode.get("auto_epoch", 0)
                        )
                    )
                ):
                    raise transport.ProbeError("policy")
                if job["calls"] >= saved["maximum"]:
                    raise transport.ProbeError("budget")
                if trace and (
                    not conf["traceone"]
                    or not job.get("trace_consent")
                    or job["trace_consent"] != mode.get("trace_since")
                    or saved.get("_trace_epoch", 0) != mode.get("trace_epoch", 0)
                    or saved.get("trace_consent") != job["trace_consent"]
                ):
                    raise transport.ProbeError("policy")
                job["calls"] += 1
            if observations:
                from .same_history import observe, preview
                from .same_name import WINDOW

                if (
                    not q.job_allowed(db, job, automatic=job["automatic"])
                    or self.stop.is_set()
                ):
                    raise transport.ProbeError("policy")
                versions, rows = zip(*observations, strict=True)
                version = versions[0] if len(set(versions)) == 1 else None
                if 1 < len(rows) < WINDOW:
                    # The per-call budget and progress have already been saved.
                    # Do not mark a running five-answer test as complete.
                    preview(self.store, db, job, version, rows)
                    return
                data = observe(self.store, db, job, version, list(rows))
                if "continuity" in job.get("results", {}):
                    status = (
                        "insufficient" if data["status"] == "insufficient" else "ok"
                    )
                    job["results"]["continuity"].update(status=status, data=data)
                else:
                    job["continuity"] = data
            if job.get("status") in ("complete", "partial"):
                from .probe_context import seal

                seal(job, now())
                if job["reason"] == q.SCREEN:
                    from .screen_jobs import finish

                    finish(self.store, db, job)
                elif "_digital_cli" in job:
                    from .same_history import compare_numbers

                    if job["reason"] == "new_fingerprint" and job.get("_screen_refs"):
                        from .screen_jobs import finish

                        finish(self.store, db, job)
                    compare_numbers(self.store, db, job)
            q.save(db, job)

    def execute(self, job):
        if job["reason"] == q.STATION:
            from .health_station import execute

            return execute(self, job)

        item = None

        def call(prompt, *, trace=False):
            self._update(job, before=True, trace=trace, item=item)
            answer, inp, out = send(prompt)
            job["input_tokens"] += inp
            job["output_tokens"] += out
            self._update(job)
            return answer, inp

        try:
            if job["reason"] == q.GRAY:
                from .gray_lab import contrast, score, student_prompt

                if job["automatic"] or not q.model_id(job["model"]):
                    raise transport.ProbeError("policy")
                prompt = student_prompt(job["pack_id"], store=self.store)
                with transport.subscription(job["model"]) as send:
                    answer, _ = call(prompt)
                try:
                    result = score(
                        job["pack_id"], answer, offline=True, store=self.store
                    )
                except ValueError:
                    raise transport.ProbeError("invalid_response") from None
                contrast(self.store, job["model"], result)
                job.update(status="complete", score=result)
                return
            sdk = None
            if job.get("run_digital", True) or job.get("run_tokenizer", True):
                sdk = _detector()
                job["revision"] = sdk.info()["revision"]
            if not q.model_id(job["model"]):
                raise transport.ProbeError("invalid_response")
            with transport.subscription(job["model"]) as send:
                if job.get("run_digital", True):
                    item = "digital"
                    shared = (
                        job["reason"] == "new_fingerprint"
                        and job["automatic"]
                        and bool(job.get("_screen_refs"))
                    )
                    start = job["calls"]
                    job["digital"], job["profile"] = digital_probe(
                        sdk, call, check_stability=job["reason"] == q.SCREEN or shared
                    )
                    if shared:
                        job["_screen_digital_calls"] = job["calls"] - start
                    job["_digital_cli"] = getattr(send, "protocol", None)
                    self._update(job)
                if job.get("trace_consent"):
                    item = "traceone"
                    observations = None
                    info = _trace_bank()
                    if not info:
                        job["traceone"] = {"status": "unavailable"}
                    elif job["model"] not in info["models"]:
                        job["traceone"] = {"status": "unsupported"}
                    else:
                        answer, _ = call(info["prompt"], trace=True)
                        from .station_verdict import analyze_trace

                        job["traceone"] = analyze_trace(answer)
                        from .same_name import feature

                        observations = [
                            (getattr(send, "protocol", None), feature(answer))
                        ]
                    self._update(job, observations=observations)
                if job.get("run_tokenizer", True):
                    item = "tokenizer"
                    start = job["calls"]

                    def tokenizer_call(prompt):
                        if job["calls"] - start >= 12:
                            raise transport.ProbeError("budget")
                        return call(prompt)

                    job["tokenizer"] = tokenizer_probe(
                        sdk, tokenizer_call, job["model"], min(12, q.CAP - start)
                    )
                if sdk and job["reason"] != q.SCREEN:
                    with self.store.db() as db:
                        previous = q.jobs(db, include_station=False)
                    job["stability"] = _stability(job, previous)
                complete = all(
                    not job.get(k) or job[k]["status"] == "ok"
                    for k in ("digital", "tokenizer", "traceone")
                )
                job.update(
                    status="complete" if complete else "partial",
                    error=None if complete else "insufficient",
                )
        except transport.ProbeError as e:
            job.update(status="partial" if job["digital"] else "failed", error=str(e))
        except (
            OSError,
            ValueError,
            TypeError,
            ImportError,
            KeyError,
            RuntimeError,
            ArithmeticError,
        ):
            job.update(
                status="partial" if job["digital"] else "failed",
                error="bank_unavailable",
            )
        finally:
            if job["status"] == "running":
                job.update(status="failed", error="interrupted")
            with suppress(transport.ProbeError):
                self._update(job)

    def _work(self):
        while not self.stop.is_set():
            try:
                job = self._next()
                if job:
                    self.execute(job)
                    continue
            except (
                sqlite3.Error,
                ValueError,
                OSError,
                RuntimeError,
                TypeError,
                KeyError,
            ):
                pass
            self.wake.wait(5)
            self.wake.clear()
