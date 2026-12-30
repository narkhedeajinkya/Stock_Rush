import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from uuid import uuid4

import requests

from config import MARKETS, US_MARKETS, load_massive_api_key
from models import MarketDataError
from modules.finnews import (
    Alert, AlertEvent, Article, Evidence, SourceHealth, Update, assess, headline_key, utc_now,
)
from providers.finnews import DISCLOSURE_SOURCES, DisclosureProvider
from providers.finnews_media import INDIA_FEEDS, US_FEEDS, RssPublisher
from providers.finnews_press import PRESS_SOURCE, PublisherNewsProvider

LOOKBACK = timedelta(days=7)
EVENT_LIMIT = 512
ALERT_LIMIT = 1000
REVISION_STATUSES = {"CORRECTED", "WITHDRAWN"}


@dataclass
class MarketState:
    alerts: dict[str, Alert] = field(default_factory=dict)
    article_ids: dict[tuple[str, str, str], tuple[str, str]] = field(default_factory=dict)
    events: deque[AlertEvent] = field(default_factory=lambda: deque(maxlen=EVENT_LIMIT))
    sequence: int = 0
    sources: list[SourceHealth] = field(default_factory=list)
    task: asyncio.Task | None = None


class NewsMonitor:
    def __init__(self, provider=None, interval=90, clock=utc_now):
        india = tuple((RssPublisher(feed), (feed.name, feed.url)) for feed in INDIA_FEEDS)
        us = tuple((RssPublisher(feed), (feed.name, feed.url)) for feed in US_FEEDS)
        if provider is None and load_massive_api_key():
            us += ((PublisherNewsProvider(), PRESS_SOURCE),)
        disclosures = DisclosureProvider()
        self.providers = {
            market: (
                us if market in US_MARKETS else (*india, (disclosures, DISCLOSURE_SOURCES[market]))
            )
            for market in MARKETS
        }
        if provider is not None:
            self.providers = {
                market: ((provider, sources[0][1]),) for market, sources in self.providers.items()
            }
        self.interval = interval
        self.clock = clock
        self.stream_id = uuid4().hex
        self.markets = {market: MarketState() for market in MARKETS}

    def start(self, market: str) -> bool:
        state = self.markets[market]
        if state.task and not state.task.done():
            return False
        state.task = asyncio.create_task(self.poll(market), name=f"finnews-{market}")
        return True

    async def close(self):
        tasks = [state.task for state in self.markets.values() if state.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def poll(self, market: str):
        delay = self.interval
        while True:
            if await self.refresh(market):
                delay = self.interval
            else:
                delay = min(delay * 2, max(600, self.interval))
            await asyncio.sleep(delay)

    async def refresh(self, market: str) -> bool:
        state = self.markets[market]
        now = self.clock()
        self.expire(state, now)
        previous = {report.source: report for report in state.sources}
        results = await asyncio.gather(*(
            self.collect(provider, info, market, now, previous.get(info[0]))
            for provider, info in self.providers[market]
        ))
        state.sources = [health for health, _ in results]
        articles = (article for _, batch in results for article in batch)
        for article in sorted(articles, key=lambda row: row.published_at):
            if now - LOOKBACK <= article.published_at <= now + timedelta(minutes=10):
                self.ingest(state, market, article, now)
        self.expire(state, now)
        return any(health.status != "UNAVAILABLE" for health, _ in results)

    @staticmethod
    async def collect(provider, info, market, now, prior):
        source, url = info
        try:
            batch = await asyncio.to_thread(provider.fetch, market, now - LOOKBACK, now)
        except requests.HTTPError as error:
            problem = f"HTTP {error.response.status_code}" if error.response is not None else "HTTP request failed"
        except requests.RequestException:
            problem = "Network request failed"
        except MarketDataError as error:
            problem = str(error)
        except (ValueError, TypeError, KeyError, SyntaxError):
            problem = "Feed or listing registry could not be decoded"
        else:
            delayed = batch.newest is not None and now - batch.newest > timedelta(days=3)
            details = []
            if delayed:
                details.append("Latest item is more than three days old.")
            if batch.unresolved:
                details.append(f"{batch.unresolved} entries lacked an unambiguous company mapping.")
            if batch.invalid:
                details.append(f"{batch.invalid} feed entries lacked usable dates or individual source links.")
            return SourceHealth(
                source=source, url=url, status="DELAYED" if delayed else "OK", checked_at=now,
                last_success=now, newest_article=batch.newest, detail=" ".join(details) or None,
            ), batch.articles

        return SourceHealth(
            source=source, url=url, status="UNAVAILABLE", checked_at=now,
            last_success=prior.last_success if prior else None,
            newest_article=prior.newest_article if prior else None,
            detail=problem,
        ), []

    def expire(self, state: MarketState, now: datetime):
        expired = [key for key, alert in state.alerts.items() if alert.updated_at < now - LOOKBACK]
        overflow = len(state.alerts) - len(expired) - ALERT_LIMIT
        if overflow > 0:
            oldest = sorted(
                (alert for alert in state.alerts.values() if alert.updated_at >= now - LOOKBACK),
                key=lambda alert: alert.updated_at,
            )
            expired.extend(alert.alert_id for alert in oldest[:overflow])
        if expired:
            for key in expired:
                del state.alerts[key]
            state.article_ids = {key: value for key, value in state.article_ids.items() if value[0] in state.alerts}
        while state.events and state.events[0].alert.updated_at < now - LOOKBACK:
            state.events.popleft()

    def ingest(self, state: MarketState, market: str, article: Article, now: datetime):
        for company in article.companies:
            alert = assess(article, company, market, now)
            # Routine exchange notices lack the company-news context of publisher headlines.
            if article.official and alert.category == "OTHER" and alert.event_status not in REVISION_STATUSES:
                continue
            article_key = (article.source, article.article_id, company.symbol)
            signature = f"{alert.published_at.isoformat()}\0{alert.headline}\0{alert.summary}"
            known_id, previous_signature = state.article_ids.get(article_key, (alert.alert_id, None))
            if previous_signature == signature:
                continue
            previous = state.alerts.get(known_id) or self.find_story(state, alert)
            if previous:
                self.remember(state, article_key, previous.alert_id, signature)
                if alert.published_at < previous.published_at:
                    continue
                evidence = Evidence(source=alert.source, source_url=alert.source_url, published_at=alert.published_at)
                if evidence in previous.evidence and alert.headline == previous.headline and alert.summary == previous.summary:
                    continue
                conflicting = (
                    alert.source != previous.source and alert.event_status not in REVISION_STATUSES
                    and {alert.sentiment, previous.sentiment} == {"POSITIVE", "NEGATIVE"}
                )
                if conflicting:
                    alert = alert.model_copy(update={
                        "verification_status": "DISPUTED", "event_status": "DEVELOPING",
                        "sentiment": "UNCERTAIN", "confidence_score": min(alert.confidence_score, previous.confidence_score),
                        "rationale": "Matched sources imply opposite effects. Review both original sources. " + alert.rationale,
                    })
                elif (alert.event_status not in REVISION_STATUSES and alert.verification_status == "UNVERIFIED"
                        and previous.verification_status == "CONFIRMED"):
                    continue
                unique_evidence = {(item.source, item.source_url, item.published_at): item
                                   for item in [*previous.evidence, evidence]}
                alert = alert.model_copy(update={
                    "alert_id": previous.alert_id,
                    "detected_at": previous.detected_at,
                    "history": [*previous.history, Update(
                        updated_at=previous.updated_at, headline=previous.headline,
                        source_url=previous.source_url, event_status=previous.event_status,
                    )][-12:],
                    "evidence": list(unique_evidence.values())[-12:],
                })
            self.remember(state, article_key, alert.alert_id, signature)
            state.alerts[alert.alert_id] = alert
            state.sequence += 1
            kind = "CORRECTED" if alert.event_status in REVISION_STATUSES else "UPDATED" if previous else "CREATED"
            state.events.append(AlertEvent(cursor=state.sequence, type=kind, alert=alert))

    @staticmethod
    def remember(state, article_key, alert_id, signature):
        state.article_ids[article_key] = (alert_id, signature)
        if len(state.article_ids) > ALERT_LIMIT * 4:
            del state.article_ids[next(iter(state.article_ids))]

    @staticmethod
    def find_story(state: MarketState, candidate: Alert) -> Alert | None:
        headline = headline_key(candidate.headline)
        correction = candidate.event_status in REVISION_STATUSES
        for alert in reversed(state.alerts.values()):
            if alert.symbol != candidate.symbol or abs(alert.published_at - candidate.published_at) > timedelta(days=2):
                continue
            if alert.source_url == candidate.source_url:
                return alert
            if alert.category != candidate.category and not correction:
                continue
            current = headline_key(alert.headline)
            if not headline or not current:
                continue
            if correction and (current == headline or SequenceMatcher(None, current, headline).ratio() >= 0.90):
                return alert
            if (alert.source != candidate.source and current == headline and len(headline.split()) >= 5
                    and abs(alert.published_at - candidate.published_at) <= timedelta(hours=12)):
                return alert
            # Filings from a single wire are duplicates only when the detailed text also agrees.
            if (current == headline and candidate.summary and alert.summary
                    and headline_key(candidate.summary) == headline_key(alert.summary)):
                return alert
        return None
