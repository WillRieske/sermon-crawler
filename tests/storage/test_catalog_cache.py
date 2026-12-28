import json
from datetime import timedelta
from pathlib import Path

import pytest

from sermon_crawler.storage.catalog_cache import (
    CachedCatalog,
    CacheInvalid,
    is_usable,
    load_catalog,
    save_catalog,
)
from tests.factories import CHURCH, make_sermon
from tests.fakes import START

SERMONS = (
    make_sermon(),
    make_sermon(id="2", slug="b", speaker=None, passages=("Hezekiah 1", "Jn 3:16"), position=1),
    make_sermon(id="3", slug="c", series=None, position=None, series_size=None, published=None),
)


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS, built_at=START, complete=True)
    assert load_catalog(path, CHURCH) == CachedCatalog(SERMONS, START, True)


def test_missing_file_is_none(tmp_path: Path) -> None:
    assert load_catalog(tmp_path / "absent.json", CHURCH) is None


GOOD_HEAD = (
    '"schema_version": 2, "church": "grace-fellowship", "built_at": "2026-10-01T12:00:00+00:00"'
)


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"schema_version": 99}',
        '{"schema_version": 2, "church": "other", "built_at": "2026-10-01T12:00:00+00:00", '
        '"complete": true, "sermons": []}',
        '{"schema_version": 2, "church": "grace-fellowship", "built_at": "2026-10-01T12:00:00", '
        '"complete": true, "sermons": []}',
        "{" + GOOD_HEAD + ', "complete": "yes", "sermons": []}',
        "{" + GOOD_HEAD + ', "complete": true, "sermons": [{"id": 1}]}',
    ],
)
def test_unreadable_cache_raises_cache_invalid(tmp_path: Path, content: str) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)


@pytest.mark.parametrize(
    ("age", "complete", "refresh", "usable"),
    [
        (timedelta(hours=11, minutes=59), True, False, True),
        (timedelta(hours=12), True, False, False),
        (timedelta(minutes=1), False, False, False),
        (timedelta(minutes=1), True, True, False),
    ],
)
def test_is_usable(age: timedelta, complete: bool, refresh: bool, usable: bool) -> None:
    cached = CachedCatalog(SERMONS, START, complete)
    assert is_usable(cached, now=START + age, refresh=refresh) is usable


def test_a_future_built_at_is_not_usable() -> None:
    cached = CachedCatalog(SERMONS, START + timedelta(hours=1), True)
    assert is_usable(cached, now=START, refresh=False) is False


def test_deeply_nested_json_reads_as_cache_invalid(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)


def test_a_boolean_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(
        '{"schema_version": true, "church": "grace-fellowship", '
        '"built_at": "2026-10-01T12:00:00+00:00", "complete": true, "sermons": []}',
        encoding="utf-8",
    )
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)


def test_a_zero_byte_catalog_reads_as_cache_invalid(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_bytes(b"")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)


def test_a_schema_1_cache_from_m2_is_invalid_so_the_catalog_rebuilds(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS, built_at=START, complete=True)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["schema_version"] = 1
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CacheInvalid, match="schema version 1, expected 2"):
        load_catalog(path, CHURCH)


def test_a_cached_position_without_a_series_is_invalid(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS, built_at=START, complete=True)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["sermons"][0]["series"] = None
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)


@pytest.mark.parametrize(
    ("where", "bad"),
    [
        (("id",), None),
        (("series", "id"), {"x": 1}),
        (("speaker", "id"), [1]),
        (("id",), 7),
    ],
)
def test_a_non_text_id_in_the_cache_raises_cache_invalid(
    tmp_path: Path, where: tuple[str, ...], bad: object
) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS[:1], built_at=START, complete=True)
    document = json.loads(path.read_text(encoding="utf-8"))
    target = document["sermons"][0]
    for key in where[:-1]:
        target = target[key]
    target[where[-1]] = bad
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)
