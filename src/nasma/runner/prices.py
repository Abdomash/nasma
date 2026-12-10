"""Prices written as ``openrouter``: fetched from OpenRouter's model list once, when a run starts.

The episodes then carry the numbers in place of the word, and ``fetched_prices`` says where they came
from and when, so a run's plan.json records what it was priced at. Prices stay out of the episode id.
OpenRouter's per-token prices become per-million ones, and its tiered ``overrides`` are ignored.
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, ValidationError

from ..agents.models.base import Prices

if TYPE_CHECKING:
    from .config import EpisodePlan

URL = 'https://openrouter.ai/api/v1/models'
# our field: OpenRouter's pricing key, in US dollars per token
FIELDS = {
    'input': 'prompt',
    'output': 'completion',
    'cache_read': 'input_cache_read',
    'cache_write': 'input_cache_write',
}
WRITE_THEM_OUT = 'write the prices out in price_usd_per_million_tokens instead'


class FetchedPrices(BaseModel):
    source: str
    fetched_at: str
    models: list[str]


def wanted(episode: 'EpisodePlan') -> set[str]:
    """The model ids whose prices *episode* names as openrouter."""
    model = episode.model
    ids = {model.model or model.name} if model.price_usd_per_million_tokens == 'openrouter' else set()
    return ids | {m for m, p in episode.treatment.price_usd_per_million_tokens.items() if p == 'openrouter'}


def fetch(ids: Iterable[str], transport: httpx.BaseTransport | None = None) -> dict[str, Prices]:
    """OpenRouter's prices for *ids*; a ValueError says which could not be had."""
    ids = sorted(set(ids))
    try:
        with httpx.Client(transport=transport, timeout=30) as client:
            response = client.get(URL)
            response.raise_for_status()
            listed = {m['id']: m.get('pricing') or {} for m in response.json()['data']}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f'cannot fetch OpenRouter prices ({type(exc).__name__}: {exc}); {WRITE_THEM_OUT}') from None
    if missing := [i for i in ids if i not in listed]:
        raise ValueError(f'OpenRouter lists no model {", ".join(missing)}; {WRITE_THEM_OUT}')
    out = {}
    for i in ids:
        try:
            given = listed[i]
            out[i] = Prices(**{ours: _per_million(given[theirs]) for ours, theirs in FIELDS.items() if theirs in given})
        except (ArithmeticError, ValueError, TypeError) as exc:  # a ValidationError is a ValueError
            reason = exc.errors()[0]['msg'] if isinstance(exc, ValidationError) else str(exc)
            raise ValueError(f'OpenRouter prices for {i} are not usable ({reason}); {WRITE_THEM_OUT}') from None
    return out


def _per_million(per_token: Any) -> float:
    return float(Decimal(str(per_token)) * 1_000_000)


def fetched(episodes: list['EpisodePlan'], transport: httpx.BaseTransport | None = None) -> list['EpisodePlan']:
    """*episodes* with OpenRouter's numbers in place of each openrouter price, fetched once for them all."""
    ids = set().union(*(wanted(e) for e in episodes)) if episodes else set()
    if not ids:
        return episodes
    prices = fetch(ids, transport)
    at = datetime.now(UTC).isoformat(timespec='seconds')
    out = []
    for episode in episodes:
        if not (mine := wanted(episode)):
            out.append(episode)
            continue
        model, treatment = episode.model, episode.treatment
        if model.price_usd_per_million_tokens == 'openrouter':
            model = model.model_copy(update={'price_usd_per_million_tokens': prices[model.model or model.name]})
        table = {m: prices[m] if p == 'openrouter' else p for m, p in treatment.price_usd_per_million_tokens.items()}
        treatment = treatment.model_copy(update={'price_usd_per_million_tokens': table})
        record = FetchedPrices(source=URL, fetched_at=at, models=sorted(mine))
        out.append(episode.model_copy(update={'model': model, 'treatment': treatment, 'fetched_prices': record}))
    return out
