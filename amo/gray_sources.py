"""Weekly, model-independent closed-book probes from public structured records."""

import json
import random
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import httpx

from . import gray_lab as lab

_SEED = "knowledge-2026-12-v1.json"
_LIMIT = 1_000_000
_SEMVER = r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}"
_PRIZES = {
    "Literature": ("文学", "literature"),
    "Physics": ("物理学", "physics"),
    "Chemistry": ("化学", "chemistry"),
    "Physiology or Medicine": ("生理学或医学", "medicine"),
    "Peace": ("和平", "peace"),
}


def _read(url):
    # Each source has its own unauthenticated request. Never follow feed URLs.
    with httpx.stream(
        "GET",
        url,
        trust_env=False,
        follow_redirects=False,
        timeout=8,
        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
    ) as response:
        if (
            response.status_code != 200
            or response.headers.get("content-type", "").split(";")[0].strip().lower()
            not in {"application/json", "application/geo+json"}
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            raise ValueError("来源未返回公开 JSON")
        data = bytearray()
        for chunk in response.iter_raw():
            if len(data) + len(chunk) > _LIMIT:
                raise ValueError("来源数据过大")
            data.extend(chunk)
    return json.loads(data)


def _question(day, text, answers, title, url):
    # Q numbers are assigned after interleaving the baseline and recent probes.
    return lab._Question(
        id="Q1",
        group="recent",
        date=day,
        question=text,
        answers=answers,
        source_title=title,
        source_url=url,
    )


def _node(today):
    releases = []
    for row in _read("https://nodejs.org/dist/index.json"):
        if not row.get("lts") or not re.fullmatch("v" + _SEMVER, row["version"]):
            continue
        day = date.fromisoformat(row["date"])
        if 1 <= (today - day).days <= 60 and re.fullmatch(_SEMVER, row["npm"]):
            releases.append((day, row["version"], row["npm"]))
    if releases:
        day, version, npm = max(releases)
        yield _question(
            day,
            f"Node.js {version} 官方发布包自带的 npm 版本是多少？写完整三段版本号。",
            [npm, "v" + npm],
            f"Node.js · {version} 发布档案",
            f"https://nodejs.org/en/download/archive/{version}",
        )


def _nobel(today):
    data = _read("https://api.nobelprize.org/2.1/nobelPrizes?sort=desc&limit=12")
    candidates = []
    for award in data["nobelPrizes"]:
        category = award["category"]["en"]
        if category not in _PRIZES or len(award.get("laureates", [])) != 1:
            continue
        day = date.fromisoformat(award["dateAwarded"])
        if award["awardYear"] != str(day.year) or not 1 <= (today - day).days <= 390:
            continue
        person = award["laureates"][0]
        name = person.get("knownName", {}).get("en")
        if not name:  # Organization or missing personal attribution.
            continue
        prize, slug = _PRIZES[category]
        names = list(
            dict.fromkeys([name, person.get("fullName", {}).get("en") or name])
        )
        if not all(
            len(n) <= 120 and all(c.isalpha() or c in " .-'’" for c in n) for n in names
        ):
            continue
        candidates.append(
            _question(
                day,
                f"{day.year} 年诺贝尔{prize}奖得主是谁？只写官网英文版所用的姓名。",
                names,
                f"诺贝尔奖 · {day.year} 年{prize}奖",
                f"https://www.nobelprize.org/prizes/{slug}/{day.year}/summary/",
            )
        )
    yield from sorted(candidates, key=lambda q: q.date, reverse=True)[:2]


def _utc(ms):
    return datetime.fromtimestamp(ms / 1000, UTC)


def _quake(today):
    data = _read(
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_month.geojson"
    )
    if (
        data["type"] != "FeatureCollection"
        or abs((today - _utc(data["metadata"]["generated"]).date()).days) > 1
    ):
        return
    candidates = []
    for row in data["features"]:
        p = row["properties"]
        if p["type"] != "earthquake" or p["status"] != "reviewed":
            continue
        when = _utc(p["time"])
        region = (p.get("place") or "").rpartition(", ")[2]
        if (
            3 <= (today - when.date()).days <= 30
            and type(p.get("mag")) in (int, float)
            and 6.5 <= p["mag"] <= 10
            and re.fullmatch(r"[a-z0-9]{6,24}", row["id"])
            and re.fullmatch(r"[A-Za-z][A-Za-z' -]{2,55}", region)
        ):
            this_week = (today - when.date()).days <= 9
            candidates.append((this_week, p["mag"], when, region, row["id"]))
    if candidates:
        _, mag, when, region, event = max(candidates)
        yield _question(
            when.date(),
            f"UTC {when:%Y-%m-%d %H:%M} 的 M{mag:g} 地震，USGS 震中描述最后一个逗号后的国家或地区是什么？只写英文。",
            [region],
            f"USGS · {when:%Y-%m-%d} 强震",
            f"https://earthquake.usgs.gov/earthquakes/eventpage/{event}/executive",
        )


def _nhl(start):
    for day in _read(f"https://api-web.nhle.com/v1/schedule/{start}")["gameWeek"]:
        for game in day["games"]:
            if (
                game["gameType"] not in (2, 3)
                or game["gameState"] != "OFF"
                or game["gameScheduleState"] != "OK"
            ):
                continue
            away, home = game["awayTeam"], game["homeTeam"]
            yield (
                date.fromisoformat(day["date"]),
                game["id"],
                away["abbrev"],
                home["abbrev"],
                away["score"],
                home["score"],
            )


def _mlb(start):
    url = f"https://statsapi.mlb.com/api/v1/schedule?sportId=1&startDate={start}&endDate={start + timedelta(days=6)}&hydrate=team"
    for day in _read(url)["dates"]:
        for game in day["games"]:
            if (
                game["gameType"] not in ("R", "F", "D", "L", "W")
                or game["status"]["detailedState"] != "Final"
                or game["doubleHeader"] != "N"
            ):
                continue
            away, home = game["teams"]["away"], game["teams"]["home"]
            yield (
                date.fromisoformat(game["officialDate"]),
                game["gamePk"],
                away["team"]["abbreviation"],
                home["team"]["abbreviation"],
                away["score"],
                home["score"],
            )


def _sport(today):
    # One standout result per week, with a settling interval and no live games.
    start = today - timedelta(days=9)
    nhl = start.month not in (6, 7, 8, 9)
    league = "NHL" if nhl else "MLB"
    games = []
    for day, uid, away, home, a, h in (_nhl if nhl else _mlb)(start):
        if (
            3 <= (today - day).days <= 9
            and type(uid) is int
            and 0 < uid < 10**11
            and all(re.fullmatch("[A-Z]{2,3}", team) for team in (away, home))
            and all(type(n) is int and 0 <= n < 100 for n in (a, h))
            and a != h
            and away != home
        ):
            games.append((abs(a - h), day, uid, away, home, a, h))
    if games:
        _, day, uid, away, home, a, h = max(games)
        url = (
            f"https://www.nhl.com/gamecenter/{away.lower()}-vs-{home.lower()}/{day:%Y/%m/%d}/{uid}"
            if nhl
            else f"https://www.mlb.com/gameday/{uid}/final/box"
        )
        yield _question(
            day,
            f"{league} 官方赛历 {day}，{away} 客场对 {home} 的最终比分是多少？按客队-主队作答。",
            [f"{a}-{h}", f"{a}:{h}", f"{a}–{h}"],
            f"{league} · {away} 对 {home}",
            url,
        )


def _collect(source, today):
    try:
        return list(source(today))
    except (
        httpx.HTTPError,
        ValueError,
        OSError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return []


def build_pack(today: date) -> lab._Pack:
    """Fetch facts only. The caller owns scheduling and atomic installation."""
    try:
        seed = lab._Pack.model_validate_json((lab.PACK_DIR / _SEED).read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError("对照题包不可用，保留上一套题") from exc
    sources = (_nobel, _node, _quake, _sport)
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        feeds = list(pool.map(_collect, sources, [today] * len(sources)))
    recent = [q for feed in feeds for q in feed]
    if sum(bool(feed) for feed in feeds) < 2 or not any(
        (today - q.date).days <= 9 for q in recent
    ):
        raise ValueError("近期来源不足，保留上一套题")

    # Retain the same-year Booker and Oxford comparisons and one older event.
    recent.extend(
        q
        for q in seed.questions
        if q.id in ("Q3", "Q11", "Q9") and 1 <= (today - q.date).days <= 365
    )
    if len(recent) < 3 or not any((today - q.date).days >= 30 for q in recent):
        raise ValueError("缺少跨月对照，保留上一套题")
    mixed = [q for q in seed.questions if q.group != "recent"] + recent
    random.Random(today.isoformat()).shuffle(mixed)
    return lab._Pack(
        id=f"weekly-{today}-v{today.day}",
        version=f"{today:%Y.%m}.{today.day}",
        title=f"{today} · 每周知识对照",
        target_model=None,
        published=today,
        questions=[
            q.model_copy(update={"id": f"Q{i}"}) for i, q in enumerate(mixed, 1)
        ],
    )
