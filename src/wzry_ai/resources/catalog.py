"""Read selected portrait and map inputs without executing or extracting archives."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import os
import re
import uuid
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from wzry_ai.config.heroes.mapping import get_hero_chinese, get_hero_pinyin
from wzry_ai.config.model_manifest import read_labels

TEAMS = ("enemy", "ally", "self")
SUFFIXES = ("red", "blue", "green")
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
ALIASES = {"liuchan": "liushan", "zhouyu": "zhouyv", "yixin": "yixing", "juyoujing": "jvyoujing"}
LANES = {"fashi": "magic", "tank": "tank", "sheshou": "archer", "fuzhu": "support"}


@dataclass(frozen=True)
class Hero:
    key: str
    display: str
    index: int
    original: str

    def class_id(self, team: str) -> int:
        return self.index + len(catalog()) * TEAMS.index(team)


@lru_cache(maxsize=1)
def catalog() -> dict[str, Hero]:
    table = read_labels()
    result = {}
    for i in range(len(table) // 3):
        key = table[i][0].removesuffix("_red")
        if not all(table[i + 129 * j][0] == f"{key}_{suffix}" for j, suffix in enumerate(SUFFIXES)):
            raise ValueError(f"阵营键不一致 {key}")
        if key in result:
            raise ValueError(f"英雄键重复 {key}")
        original = table[i][1]
        # Keep the historical label unmodified in the audit. Stable model keys take precedence.
        display = get_hero_chinese(key) if key in {"mengqi", "mengya"} else original
        result[key] = Hero(key, display, i, original)
    return result


def resolve(name: str) -> str | None:
    """No numeric fallback and no pinyin substring matching (yao != dongfangyao)."""
    name = name.strip().lower()
    if name.isdigit():
        return None
    key = get_hero_pinyin(name)
    key = ALIASES.get(key, key)
    if key.startswith("yuanliuzhizi_") and key.endswith(("_girl", "_boy")):
        key = "yuanliuzhizi_" + LANES.get(key.split("_")[1], "")
    if key in catalog():
        return key
    return next((h.key for h in catalog().values() if h.display == name), None)


def entries(source, *, limit=12_000_000, accept=lambda p: p.suffix.lower() in IMAGE_EXTS):
    """Yield small named members only. Paths inside ZIPs are never used as output paths."""
    src = Path(source)
    if src.is_dir():
        for path in sorted(src.rglob("*")):
            if (
                path.is_file()
                and not path.is_symlink()
                and accept(path)
                and path.stat().st_size <= limit
            ):
                yield PurePosixPath(path.relative_to(src).as_posix()), path.read_bytes()
    elif src.suffix.lower() == ".zip":
        with ZipFile(src) as archive:
            for item in archive.infolist():
                if item.is_dir() or item.file_size > limit:
                    continue
                name = item.filename
                if not item.flag_bits & 0x800:
                    try:
                        name = name.encode("cp437").decode("gb18030")
                    except UnicodeError:
                        pass
                path = PurePosixPath(name.replace(chr(92), "/"))
                if (
                    "__MACOSX" not in path.parts
                    and ".." not in path.parts
                    and not path.is_absolute()
                    and accept(path)
                ):
                    yield path, archive.read(item)
    elif accept(src) and src.stat().st_size <= limit:
        yield PurePosixPath(src.name), src.read_bytes()
    else:
        raise ValueError(f"不支持的素材 {src.name}")


def dump_json(path, obj):
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    tmp = dest.with_name(f".{uuid.uuid4().hex}.pending")
    try:
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def validate_reviews(reviews):
    if not isinstance(reviews, dict) or not all(
        isinstance(k, str)
        and re.fullmatch("[0-9a-f]{64}", k)
        and (v is None or isinstance(v, str) and v in catalog())
        for k, v in reviews.items()
    ):
        raise ValueError("头像审核文件应为图片 SHA-256 到英雄键或 null 的 JSON 字典")
    return reviews


def review_asset(path, sha, hero):
    """Store a human decision against the exact bytes, not a reusable old numeric ID."""
    dest = Path(path)
    if dest.is_symlink() or dest.suffix.lower() != ".json":
        raise ValueError("请将头像审核表保存为独立 JSON 文件")
    data = validate_reviews(json.loads(dest.read_text(encoding="utf-8"))) if dest.exists() else {}
    key = resolve(hero) if hero is not None else None
    if hero is not None and not key:
        raise ValueError("请选择已登记的英雄键")
    data[sha] = key
    dump_json(dest, validate_reviews(data))
    return key


@dataclass
class Assets:
    portraits: dict[str, list[tuple[str, bytes]]]
    backgrounds: dict[str, bytes]
    rings: dict[str, bytes]
    report: dict
    pending: dict[str, bytes]


def collect(sources, *, reviews=None, legacy_index=None) -> Assets:
    """Trust numeric portraits only after review of their actual content fingerprint."""
    if reviews is None:
        reviews = {}
    validate_reviews(reviews)
    if legacy_index is None:
        legacy_index = {}
    legacy = {r["old_key"]: r for r in legacy_index.get("proposed_legacy_matches", [])}
    records = []
    portraits = defaultdict(list)
    by_hash = defaultdict(set)
    files = {}
    backgrounds, rings = {}, {}
    ring_names = {"红": "red", "蓝": "blue", "绿": "green"}
    for source in sources:
        for path, raw in entries(source):
            name = path.stem.lower()
            sha = sha256(raw).hexdigest()
            if name in {"minimap", "小地图", "小地图_434x436"} or path.parent.name == "backgrounds":
                backgrounds[sha] = raw
                continue
            if name in ring_names or (path.parent.name == "ring" and name in SUFFIXES):
                rings[ring_names.get(name, name)] = raw
                continue
            if name in {"screen", "图片2"}:
                continue
            record = {"name": path.name, "sha256": sha}
            key = resolve(name)
            status = "named" if key else "unknown"
            if name.isdigit():
                proposal = legacy.get(name, {})
                status = "unreviewed"
                if proposal.get("portrait_sha256") == sha:
                    status = proposal["review"]
                    record["candidate"] = proposal.get("new_key")
            if sha in reviews:
                key = reviews[sha]
                if key is not None and key not in catalog():
                    raise ValueError(f"审核目标不存在 {key}")
                status = "approved" if key else "excluded"
            record.update(key=key, status=status)
            records.append(record)
            if key:
                by_hash[sha].add(key)
            files[sha] = raw
    for sha, keys in sorted(by_hash.items()):
        if len(keys) == 1:
            portraits[next(iter(keys))].append((sha, files[sha]))
        else:
            for row in records:
                if row["sha256"] == sha:
                    row["status"] = "ambiguous"
    missing = sorted(set(catalog()) - portraits.keys())
    report = {
        "version": 1,
        "portrait_keys": len(portraits),
        "missing_keys": missing,
        "backgrounds": sorted(backgrounds),
        "rings": {k: sha256(v).hexdigest() for k, v in rings.items()},
        "duplicates": len(records) - len({r["sha256"] for r in records}),
        "statuses": dict(Counter(r["status"] for r in records)),
        "records": records,
        "labels": [
            {
                "id": h.class_id(team),
                "key": h.key,
                "display": h.display,
                "source_display": h.original,
                "team": team,
            }
            for team in TEAMS
            for h in catalog().values()
        ],
    }
    pending = {
        r["sha256"]: files[r["sha256"]]
        for r in records
        if r["status"] != "excluded" and (not r["key"] or r["status"] == "ambiguous")
    }
    return Assets(dict(portraits), backgrounds, rings, report, pending)
