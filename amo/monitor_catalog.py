"""Watch explicit model release markers, without keeping a catalog copy."""

import json
import os
import re
from functools import lru_cache

from .monitor_policy import session_root
from .monitor_signals import _model
from .reply_display import _GRAY_MARKER, _GRAY_STAGE, _GRAY_TITLE
from .storage import dump

CURSOR = "bg:model-catalog-v1"
ADDED = "gray_catalog_added"
RELEASED = "gray_catalog_released"
_LIMIT = 16 * 1024 * 1024
_FORMAL = (
    r"(?:ga|general[-_ ]availability|generally[-_ ]available|stable|正式(?:发布|版)?)"
)
_FORMAL_TITLE = re.compile(rf"[\[（(【]\s*{_FORMAL}\s*[\]）)】]", re.IGNORECASE)


def _marker(item, slug):
    stage = item.get("release_stage")
    title = item.get("display_name")
    if not isinstance(stage, str):
        stage = ""
    if not isinstance(title, str):
        title = ""
    gray = None
    formal = None
    if item.get("is_gray_test") is True:
        gray = "is_gray_test"
    elif re.fullmatch(_GRAY_STAGE, stage, re.IGNORECASE):
        gray = "release_stage"
    elif _GRAY_TITLE.search(title):
        gray = "display_name"
    elif _GRAY_MARKER.search(slug):
        gray = "model_name"
    if re.fullmatch(_FORMAL, stage, re.IGNORECASE):
        formal = "release_stage"
    elif _FORMAL_TITLE.search(title):
        formal = "display_name"
    if gray and (formal or item.get("is_gray_test") is False):
        return None
    if gray:
        return ADDED, gray
    if formal:
        return RELEASED, formal
    return None


def _signature(stat):
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=1)
def _read(path, signature):
    with path.open("rb") as stream:
        if _signature(os.fstat(stream.fileno())) != signature:
            return None
        payload = stream.read(_LIMIT + 1)
        if (
            len(payload) != signature[-1]
            or _signature(os.fstat(stream.fileno())) != signature
        ):
            return None
    data = json.loads(payload)
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list) or not models:
        return None
    markers = {}
    seen = set()
    for item in models:
        slug = _model(item.get("slug")) if isinstance(item, dict) else None
        if not slug:
            continue
        if slug in seen:
            markers.pop(slug, None)  # Duplicate entries are ambiguous.
        elif marker := _marker(item, slug):
            markers[slug] = marker
        seen.add(slug)
    return markers if seen else None


def snapshot():
    path = session_root().parent / "models_cache.json"
    try:
        if path.is_symlink():
            return None
        signature = _signature(path.stat())
        if 0 < signature[-1] <= _LIMIT:
            return _read(path, signature)
    except (OSError, ValueError, RecursionError, OverflowError):
        pass
    return None


def active_since(store, db, since, markers):
    """Do not project a newly seen directory marker onto older replies."""
    if not markers:
        return {}
    row = db.execute("SELECT state FROM cursors WHERE id=?", (CURSOR,)).fetchone()
    state = json.loads(row[0]) if row else {}
    origins = state["gray"] if state.get("epoch") == since.isoformat() else {}
    return {
        slug: origins.get(store.key("catalog-model", slug))
        for slug, (kind, _) in markers.items()
        if kind == ADDED
    }


def changes(store, db, since, current, markers):
    """The cursor and all corresponding notices commit in the same transaction.

    Only an explicit release for the same slug can end a gray period. A cache
    rotation, absent field, hidden entry or false flag does not end it.
    """
    if markers is None:
        return []
    row = db.execute("SELECT state FROM cursors WHERE id=?", (CURSOR,)).fetchone()
    state = json.loads(row[0]) if row else {}
    epoch = since.isoformat()
    at = current.isoformat()
    baseline = state.get("epoch") != epoch
    if baseline:
        state = {"epoch": epoch, "sequence": 0, "generation": at, "gray": {}}
    active = state["gray"]
    notices = []
    for slug, (kind, basis) in sorted(markers.items()):
        key = store.key("catalog-model", slug)
        if (key in active) == (kind == ADDED):
            continue
        if kind == ADDED:
            active[key] = at
        else:
            del active[key]
        if not baseline:
            state["sequence"] += 1
            uid = (epoch, state["generation"], state["sequence"], key)
            notices.append(
                (kind, uid, at, "model_catalog", {"model": slug, "basis": basis}, [])
            )
    if baseline or notices:
        db.execute(
            "INSERT OR REPLACE INTO cursors(id,state) VALUES (?,?)",
            (CURSOR, dump(state | {"updated": at})),
        )
    return notices
