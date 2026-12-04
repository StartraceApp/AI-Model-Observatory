"""Merge observations without replacing missing evidence with inferred labels."""
import json
from datetime import datetime, timedelta, timezone

from .schema import Event, scrub
from .storage import Store, dump, now

EMPTY = {"status":"insufficient","label":None,"probabilities":{}}


def evidence(meta):
    reported = meta.get("resolved_model_slug") or meta.get("model_slug")
    selected = meta.get("selected_model")
    dom = meta.get("dom_model_slug")
    comparison = "unavailable"
    if selected and reported:
        comparison = "same_identifier" if selected == reported else "different_identifiers"
    conflicts=[]
    if dom and reported and dom != reported:
        conflicts.append("dom_report_difference")
    if meta.get("resolved_model_slug") and meta.get("model_slug") and meta["model_slug"] != reported:
        conflicts.append("report_fields_differ")
    return reported,comparison,conflicts


def summary(row):
    record=json.loads(row["record"])
    record["review"]=row["review"]
    return record


def change(db,r,kind,detail):
    db.execute("INSERT INTO changes(reply_id,observed_at,kind,evidence) VALUES(?,?,?,?)",
               (r["id"],r["updated_at"],kind,dump(detail)))


def refresh_thread(db, conversation):
    rows=db.execute("SELECT id,record FROM replies WHERE conversation_id=? ORDER BY observed_at,id",(conversation,))
    previous=None
    db.execute("DELETE FROM changes WHERE kind='reported_switch' AND reply_id IN (SELECT id FROM replies WHERE conversation_id=?)",(conversation,))
    for row in rows:
        r=json.loads(row["record"])
        current=r.get("reported_model")
        if not current:
            continue
        if previous and current!=previous:
            change(db,r,"reported_switch",{"from":previous,"to":current})
        previous=current


def drift_sample(r):
    return dict(id=r["id"],time=r["observed_at"],features=r["features"].get("behavior",{}),
                latency_ms=r["timing"].get("ttft_ms"),effort=r["metadata"].get("reasoning_effort"),
                reported_model=r.get("reported_model"),unknown=r["inference"]["status"]=="unknown",
                reasoning_tokens=r["metadata"].get("reasoning_output_tokens"),approved=False,stream=r["conversation_id"])


def monitor(db,r):
    from .drift import observe
    row=db.execute("SELECT state FROM profiles WHERE id=?",(r["profile"],)).fetchone()
    result=observe(json.loads(row[0]) if row else None,drift_sample(r))
    state=result.pop("state")
    db.execute("INSERT INTO profiles VALUES (?,?,0) ON CONFLICT(id) DO UPDATE SET state=excluded.state",
               (r["profile"],dump(state)))
    r["drift"]=result
    for alert in result.get("events",[]):
        change(db,r,"drift",alert)
    return result.get("quarantine",False)


def ingest(store:Store, event:Event):
    stamp=event.observed_at.astimezone(timezone.utc).isoformat()
    thread=store.key(event.client,event.source,event.conversation_id)
    message=store.key(thread,event.message_id)
    receipt=store.key(event.client,event.source,event.event_id)
    text=scrub(event.text)
    prompt=scrub(event.prompt)
    with store.db() as db:
        settings=store.settings(db)
    if not settings["capture_enabled"] or event.client=="codex" and not settings["codex_enabled"]:
        raise PermissionError("采集已暂停")
    timing=event.timing.model_dump(mode="json",exclude_none=True)
    tools=[t.model_dump(exclude_none=True) for t in event.tools]
    features={}
    with store.db(True) as db:
        settings=store.settings(db)
        if not settings["capture_enabled"] or event.client=="codex" and not settings["codex_enabled"]:
            raise PermissionError("采集已暂停")
        previous=db.execute("SELECT * FROM replies WHERE id=?",(message,)).fetchone()
        duplicate=db.execute("SELECT reply_id FROM receipts WHERE id=?",(receipt,)).fetchone()
        if duplicate and duplicate[0]!=message:
            raise ValueError("事件标识冲突")
        if previous and (duplicate or event.sequence<=previous["sequence"] or
                         previous["phase"]!="partial" and event.phase=="partial"):
            return {"accepted":False,"record":summary(previous)}
        old=summary(previous) if previous else {}
        meta=old.get("metadata",{}) | event.metadata.model_dump(exclude_none=True)
        if "intervals_ms" not in event.timing.model_fields_set:
            timing.pop("intervals_ms",None)
        timing=old.get("timing",{}) | timing
        if "tools" not in event.model_fields_set:
            tools=old.get("tools",[])
        if "text" not in event.model_fields_set:
            features=old.get("features",{})
        elif settings["features_enabled"] and text:
            from .ml import extract
            features=extract(text,prompt,timing,tools)
        reported,comparison,conflicts=evidence(meta)
        inference=EMPTY.copy()
        if settings["inference_enabled"] and features and event.phase in ("partial","final"):
            from .ml import predict
            inference=predict(features,event.client,store.root/"models",
                              metadata=dict(meta,reported_model=reported))
        if not settings["store_vectors"]:
            features.pop("semantic",None)
        profile=store.key(event.client,event.source,reported or meta.get("configured_model"),
                          meta.get("model_version"),meta.get("reasoning_effort"),features.get("language"),
                          features.get("task"),features.get("version"))
        family=store.key("family",event.family_id or prompt.casefold().strip()) if event.family_id or prompt else old.get("family_id",thread)
        r=dict(id=message,client=event.client,source=event.source,conversation_id=thread,message_id=message,
               observed_at=old.get("observed_at",stamp),updated_at=stamp,sequence=event.sequence,phase=event.phase,
               profile=profile,family_id=family,reported_model=reported,comparison=comparison,conflicts=conflicts,
               metadata=meta,timing=timing,tools=tools,features=features,inference=inference,drift=old.get("drift"))
        raw=None
        if settings["save_raw"]:
            saved=json.loads(previous["raw"]) if previous and previous["raw"] else {}
            raw=dump(dict(text=text if "text" in event.model_fields_set else saved.get("text",""),
                          prompt=prompt if "prompt" in event.model_fields_set else saved.get("prompt","")))
        db.execute("""INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                   updated_at=excluded.updated_at,sequence=excluded.sequence,phase=excluded.phase,profile=excluded.profile,
                   record=excluded.record,raw=excluded.raw""",
                   (message,event.client,event.source,thread,message,r["observed_at"],stamp,event.sequence,event.phase,profile,dump(r),raw))
        db.execute("INSERT INTO receipts VALUES (?,?)",(receipt,message))
        if reported and reported!=old.get("reported_model"):
            seen=db.execute("""SELECT 1 FROM replies WHERE client=? AND source=? AND id<>?
                AND json_extract(record,'$.reported_model')=? LIMIT 1""",(event.client,event.source,message,reported)).fetchone()
            if not seen:
                change(db,r,"new_identifier",{"model":reported})
            if old.get("reported_model"):
                change(db,r,"report_revision",{"from":old["reported_model"],"to":reported})
            refresh_thread(db,thread)
        for conflict in set(conflicts)-set(old.get("conflicts",[])):
            change(db,r,conflict,meta)
        if comparison=="different_identifiers" and comparison!=old.get("comparison"):
            change(db,r,comparison,{"selected":meta["selected_model"],"reported":reported})
        quarantine=bool(conflicts) or inference["status"]=="unknown"
        if event.phase=="final" and old.get("phase")!="final" and settings["drift_enabled"] and features:
            quarantine=monitor(db,r) or quarantine
        if old.get("phase")=="final" and profile!=old.get("profile"):
            r["drift"]=None
            quarantine=True
        review="quarantined" if quarantine else old.get("review","pending")
        if review=="approved" and (old.get("features")!=features or old.get("profile")!=profile):
            review="pending"
        r["status"]="anomaly" if review=="quarantined" else inference["status"]
        db.execute("UPDATE replies SET record=?,review=? WHERE id=?",(dump(r),review,message))
        return {"accepted":True,"record":dict(r,review=review)}


def purge(store):
    with store.db(True) as db:
        days=store.settings(db)["retention_days"]
        if days:
            cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat()
            db.execute("DELETE FROM replies WHERE updated_at<?",(cutoff,))
            db.execute("DELETE FROM diagnostics WHERE created<?",(cutoff,))
        db.execute("DELETE FROM sessions WHERE expires<=unixepoch()")
        db.execute("DELETE FROM pairing WHERE expires<=unixepoch()")


def training_rows(db,client):
    for row in db.execute("SELECT * FROM replies WHERE client=? AND review='approved' AND phase='final' AND source!='replay' ORDER BY observed_at",(client,)):
        r=summary(row)
        if not r["reported_model"] or not r["features"]:
            continue
        yield dict(client=client,features=r["features"],label=r["reported_model"],label_source="reported",
                   conversation_id=r["conversation_id"],family_id=r["family_id"],timestamp=r["observed_at"],
                   environment=r["metadata"].get("client_version") or client,sample_id=r["id"],
                   metadata=dict(r["metadata"],reported_model=r["reported_model"]))

