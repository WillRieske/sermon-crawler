"""Source for sites built on the "Loud" WordPress sermons plugin (spec section 4.2)."""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import traceback
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import ValidationError
from selectolax.parser import HTMLParser

from sermon_crawler.clock import Clock
from sermon_crawler.config import API_PAGE_SIZE, SITE_CONCURRENCY
from sermon_crawler.domain.bible import Passage, parse_passage
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.positions import assign_positions
from sermon_crawler.domain.sermon import Series, Sermon, SermonDraft, Speaker
from sermon_crawler.http import request_with_retry
from sermon_crawler.issues import IssueLog
from sermon_crawler.sources.loud.api import SERMON_FIELDS, TERM_FIELDS, ApiSermon, ApiTerm
from sermon_crawler.sources.loud.pages import (
    canonical_page_url,
    parse_audio_url,
    parse_series_items,
    parse_sermon_page_date,
)
from sermon_crawler.sources.protocol import CatalogBuild, CatalogUnavailable, NoAudio

API_PREFIX = "/wp-json/wp/v2"
STAGE = "catalog"


@dataclass(frozen=True)
class _Terms:
    series: dict[int, ApiTerm]
    speakers: dict[int, ApiTerm]
    passages: dict[int, ApiTerm]

    def missing(self, api: ApiSermon) -> list[str]:
        return [
            *(f"series {i}" for i in api.loud_sermon_series if i not in self.series),
            *(f"speaker {i}" for i in api.loud_sermon_speaker if i not in self.speakers),
            *(f"passage {i}" for i in api.loud_sermon_passage if i not in self.passages),
        ]


@dataclass(frozen=True)
class _Pending:
    api: ApiSermon
    url: str
    series: Series
    speaker: Speaker | None
    passages: tuple[Passage, ...]


@dataclass(frozen=True)
class _SeriesDates:
    url: str
    dates: dict[str, dt.date]
    unreadable: dict[str, str]  # sermon URL -> the date text the series page shows
    failure: str | None


def _canonical_or_raw(link: str) -> str:
    """The canonical page URL, or the raw link if it cannot be canonicalised."""
    try:
        return canonical_page_url(link)
    except Exception:
        return link


def _plain_title(rendered: str) -> str:
    """``title.rendered`` as plain text: tags removed, entities decoded."""
    if "<" not in rendered and "&" not in rendered:
        return rendered
    return HTMLParser(f"<body>{rendered}</body>").text().strip()


def _log_unexpected(log: IssueLog, exc: Exception, sermon_id: str, url: str) -> None:
    log.error(
        STAGE,
        type(exc).__name__,
        str(exc) or type(exc).__name__,
        sermon_id=sermon_id,
        url=url,
        traceback=traceback.format_exc(),
    )


async def _all_or_cancel[T](*coros: Coroutine[Any, Any, T]) -> list[T]:
    """Run ``coros`` together; if one fails, cancel and await the rest, then re-raise."""
    tasks = [asyncio.ensure_future(coro) for coro in coros]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


class LoudWordPressSource:
    """Builds a catalog from the REST API plus series pages, and resolves mp3 URLs."""

    def __init__(
        self,
        church: Church,
        client: httpx.AsyncClient,
        clock: Clock,
        *,
        page_size: int = API_PAGE_SIZE,
        concurrency: int = SITE_CONCURRENCY,
    ) -> None:
        self.church = church
        self._client = client
        self._clock = clock
        self._page_size = page_size
        self._gate = asyncio.Semaphore(concurrency)

    async def build_catalog(self, log: IssueLog) -> CatalogBuild:
        """Fetch every sermon; raise CatalogUnavailable if the REST API itself fails."""
        try:
            api_sermons = [
                ApiSermon.model_validate(item)
                for item in await self._get_all("loud_sermon", SERMON_FIELDS)
            ]
            series_terms, speaker_terms, passage_terms = await _all_or_cancel(
                self._terms("loud_sermon_series"),
                self._terms("loud_sermon_speaker"),
                self._terms("loud_sermon_passage"),
            )
            terms = _Terms(series=series_terms, speakers=speaker_terms, passages=passage_terms)
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            msg = f"{type(exc).__name__}: {exc}"
            raise CatalogUnavailable(msg) from exc
        pending = [p for p in (self._safely(api, terms, log) for api in api_sermons) if p]
        series = {p.series.url: p.series for p in pending}
        listed: dict[str, dt.date] = {}
        unreadable: dict[str, str] = {}
        failures: dict[str, str] = {}
        for result in await asyncio.gather(*(self._series_dates(s) for s in series.values())):
            listed.update(result.dates)
            unreadable.update(result.unreadable)
            if result.failure is not None:
                failures[result.url] = result.failure
        dated = await asyncio.gather(
            *(self._safely_dated(p, listed, unreadable, failures, log) for p in pending)
        )
        drafts = [draft for draft in dated if draft is not None]
        return CatalogBuild(
            sermons=tuple(assign_positions(drafts)), complete=len(drafts) == len(api_sermons)
        )

    async def resolve_audio_url(self, sermon: Sermon) -> str:
        """Return the sermon's mp3 URL; raise NoAudio if its page has none."""
        response = await self._get(sermon.page_url)
        url = parse_audio_url(response.text, sermon.page_url)
        if url is None:
            msg = f"no <audio> source on {sermon.page_url}"
            raise NoAudio(msg)
        return url

    async def series_listing(self, series: Series) -> frozenset[str]:
        """The sermon page URLs the live series page lists (spec section 5, step 6)."""
        response = await self._get(series.url)
        return self.parse_series_listing(response.text, series.url)

    def parse_series_listing(self, html: str, base_url: str = "") -> frozenset[str]:
        """The canonical sermon URLs on a series page, live or from a snapshot."""
        return frozenset(item.url for item in parse_series_items(html, base_url))

    async def _get(self, url: str, params: dict[str, str | int] | None = None) -> httpx.Response:
        async with self._gate:
            return await request_with_retry(
                self._client, "GET", url, clock=self._clock, params=params
            )

    async def _get_all(self, endpoint: str, fields: str) -> list[Any]:
        url = f"{self.church.base_url}{API_PREFIX}/{endpoint}"
        items: list[Any] = []
        page, pages = 1, 1
        counted = False  # True once a response has said how many pages there are
        previous: list[Any] | None = None
        while page <= pages:
            params: dict[str, str | int] = {
                "per_page": self._page_size,
                "page": page,
                "_fields": fields,
            }
            try:
                response = await self._get(url, params)
            except httpx.HTTPStatusError as exc:
                # Without X-WP-TotalPages, a full last page is followed by one past the end,
                # which WordPress answers with HTTP 400.
                if exc.response.status_code == 400 and page > 1 and not counted:
                    break
                raise
            batch = response.json()
            if not isinstance(batch, list):
                msg = f"{endpoint} page {page} is not a JSON list"
                raise ValueError(msg)
            total = response.headers.get("X-WP-TotalPages")
            if total is not None:
                pages, counted = int(total), True
            else:
                # A proxy may strip the header: keep paging until a short or empty page.
                if batch and batch == previous:
                    msg = f"{endpoint} page {page} repeats page {page - 1}; paging would not end"
                    raise ValueError(msg)
                pages = page + 1 if len(batch) >= self._page_size else page
            previous = batch
            items.extend(batch)
            page += 1
        return items

    async def _terms(self, endpoint: str) -> dict[int, ApiTerm]:
        items = await self._get_all(endpoint, TERM_FIELDS)
        return {term.id: term for term in (ApiTerm.model_validate(item) for item in items)}

    def _pending(self, api: ApiSermon, terms: _Terms, log: IssueLog) -> _Pending | None:
        sermon_id = str(api.id)
        url = canonical_page_url(api.link)
        if not api.loud_sermon_series:
            log.error(
                STAGE, "no_series", f"sermon {api.id} has no series", sermon_id=sermon_id, url=url
            )
            return None
        missing = terms.missing(api)
        if missing:
            log.error(
                STAGE,
                "unknown_term",
                f"sermon {api.id} references unknown terms: {', '.join(missing)}",
                sermon_id=sermon_id,
                url=url,
            )
            return None
        for label, ids in (
            ("series", api.loud_sermon_series),
            ("speaker", api.loud_sermon_speaker),
        ):
            if len(ids) > 1:
                log.warning(
                    STAGE,
                    "multiple_terms",
                    f"sermon {api.id} has {len(ids)} {label} terms; using the first",
                    sermon_id=sermon_id,
                    url=url,
                )
        series_term = terms.series[api.loud_sermon_series[0]]
        speaker = None
        if api.loud_sermon_speaker:
            term = terms.speakers[api.loud_sermon_speaker[0]]
            speaker = Speaker(id=str(term.id), name=html.unescape(term.name), slug=term.slug)
        passages = tuple(
            parse_passage(html.unescape(terms.passages[i].name)) for i in api.loud_sermon_passage
        )
        for passage in passages:
            if passage.book is None:
                log.warning(
                    STAGE,
                    "passage_unparsed",
                    f"no Bible book matched {passage.raw!r}",
                    sermon_id=sermon_id,
                    url=url,
                )
        series = Series(
            id=str(series_term.id),
            name=html.unescape(series_term.name),
            slug=series_term.slug,
            url=canonical_page_url(series_term.link),
        )
        return _Pending(api=api, url=url, series=series, speaker=speaker, passages=passages)

    async def _series_dates(self, series: Series) -> _SeriesDates:
        try:
            response = await self._get(series.url)
            items = parse_series_items(response.text, series.url)
        except Exception as exc:  # E11: any failure on one series page degrades to the fallback
            failure = f"series page {series.url} failed ({type(exc).__name__})"
            return _SeriesDates(series.url, {}, {}, failure)
        return _SeriesDates(
            series.url,
            {i.url: i.date for i in items if i.date is not None},
            {i.url: i.unreadable_date for i in items if i.unreadable_date is not None},
            None,
        )

    def _safely(self, api: ApiSermon, terms: _Terms, log: IssueLog) -> _Pending | None:
        """`_pending`, but an unexpected exception drops this sermon, not the catalog (E32)."""
        try:
            return self._pending(api, terms, log)
        except Exception as exc:  # E32
            _log_unexpected(log, exc, str(api.id), _canonical_or_raw(api.link))
            return None

    async def _safely_dated(
        self,
        pending: _Pending,
        listed: dict[str, dt.date],
        unreadable: dict[str, str],
        failures: dict[str, str],
        log: IssueLog,
    ) -> SermonDraft | None:
        """`_dated`, but an unexpected exception drops this sermon, not the catalog (E32)."""
        try:
            return await self._dated(pending, listed, unreadable, failures, log)
        except Exception as exc:  # E32
            _log_unexpected(log, exc, str(pending.api.id), pending.url)
            return None

    async def _dated(
        self,
        pending: _Pending,
        listed: dict[str, dt.date],
        unreadable: dict[str, str],
        failures: dict[str, str],
        log: IssueLog,
    ) -> SermonDraft | None:
        date = listed.get(pending.url)
        if date is None:
            if pending.url in unreadable:
                reason = (
                    f"{pending.series.url} lists the sermon, but its date "
                    f"{unreadable[pending.url]!r} did not parse"
                )
            else:
                reason = failures.get(
                    pending.series.url, f"the sermon is not listed on {pending.series.url}"
                )
            try:
                response = await self._get(pending.url)
                date = parse_sermon_page_date(response.text)
            except (httpx.HTTPError, ValueError) as exc:
                log.error(
                    STAGE,
                    "date_unavailable",
                    f"{reason}, and its own page gave no date ({type(exc).__name__}: {exc})",
                    sermon_id=str(pending.api.id),
                    url=pending.url,
                )
                return None
            log.warning(
                STAGE,
                "date_fallback",
                f"{reason}; used the date on the sermon's own page",
                sermon_id=str(pending.api.id),
                url=pending.url,
            )
        return SermonDraft(
            church=self.church,
            id=str(pending.api.id),
            slug=pending.api.slug,
            title=_plain_title(pending.api.title.rendered),
            date=date,
            published=pending.api.date,
            series=pending.series,
            speaker=pending.speaker,
            passages=pending.passages,
            page_url=pending.url,
        )
