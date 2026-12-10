"""Prices written as openrouter: fetched once when a run starts, recorded in plan.json, never in the id."""

import json

import httpx
import pytest

from nasma.agents.models.base import Prices
from nasma.runner import experiment, prices
from nasma.runner.config import Paths, plan

from ..conftest import CONFIGS
from .test_episodes import experiment_for

LISTING = {
    'data': [
        {
            'id': 'openai/gpt-6-luna',
            'pricing': {'prompt': '0.000000125', 'completion': '0.0000005', 'input_cache_read': '0.0000000125'},
        },
        {
            'id': 'anthropic/claude-haiku-5.5',
            'pricing': {
                'prompt': '0.0000001',
                'completion': '0.0000005',
                'input_cache_read': '0.00000001',
                'input_cache_write': '0.000000125',
                'overrides': [{'prompt': '0.0000002', 'min_prompt_tokens': 100000}],
            },
        },
        {'id': 'openrouter/auto', 'pricing': {'prompt': '-1', 'completion': '-1'}},
    ]
}
CODEX = ['codex', 'exec', '-m', 'openai/gpt-6-luna', '{brief}']
CLAUDE = ['claude', '-p', '{brief}', '--model', 'anthropic/claude-haiku-5.5']


def serving(body=LISTING, status=200) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == prices.URL
        return httpx.Response(status, json=body)

    return httpx.MockTransport(answer)


def test_openrouter_prices_per_token_become_prices_per_million_and_overrides_are_ignored():
    got = prices.fetch(['openai/gpt-6-luna', 'anthropic/claude-haiku-5.5'], serving())
    assert got['openai/gpt-6-luna'] == Prices(input=0.125, output=0.5, cache_read=0.0125)
    assert got['anthropic/claude-haiku-5.5'] == Prices(input=0.1, output=0.5, cache_read=0.01, cache_write=0.125)


@pytest.mark.parametrize(
    ('ids', 'transport', 'problem'),
    [
        (['openai/gpt-6-luna'], serving(status=503), 'cannot fetch OpenRouter prices'),
        (['openai/gpt-6-luna'], serving(body={'models': []}), 'cannot fetch OpenRouter prices'),
        (['openai/gpt-7'], serving(), 'OpenRouter lists no model openai/gpt-7'),
        (['openrouter/auto'], serving(), 'OpenRouter prices for openrouter/auto are not usable'),
    ],
)
def test_prices_that_cannot_be_fetched_say_to_write_them_out(ids, transport, problem):
    with pytest.raises(ValueError, match=problem) as caught:
        prices.fetch(ids, transport)
    assert str(caught.value).endswith('write the prices out in price_usd_per_million_tokens instead')


def planned(model_prices, treatment_prices):
    treatment = {
        'name': 'mixed',
        'agent': 'external',
        'command': CLAUDE,
        'commands': {'hosting': CODEX},
        'price_usd_per_million_tokens': treatment_prices,
    }
    model = {
        'name': 'm',
        'provider': 'openai',
        'model': 'openai/gpt-6-luna',
        'price_usd_per_million_tokens': model_prices,
    }
    (episode,) = plan(experiment_for(['client-prefix-acl'], [treatment], models=[model]), Paths(CONFIGS))
    return episode


def test_fetched_prices_replace_the_word_and_plan_json_says_where_and_when_they_came_from():
    haiku = {'input': 0.1, 'output': 0.5, 'cache_read': 0.01, 'cache_write': 0.125}
    written = planned(haiku, {'anthropic/claude-haiku-5.5': haiku, 'openai/gpt-6-luna': haiku})
    episode = planned('openrouter', {'anthropic/claude-haiku-5.5': haiku, 'openai/gpt-6-luna': 'openrouter'})
    assert episode.id == written.id  # prices stay out of the episode id
    (priced,) = prices.fetched([episode], serving())
    recorded = json.loads(priced.model_dump_json())  # what plan.json holds
    luna = {'input': 0.125, 'output': 0.5, 'cache_read': 0.0125, 'cache_write': None}
    assert recorded['model']['price_usd_per_million_tokens'] == luna
    assert recorded['treatment']['price_usd_per_million_tokens'] == {
        'anthropic/claude-haiku-5.5': haiku,  # written out: kept as written
        'openai/gpt-6-luna': luna,
    }
    assert recorded['fetched_prices']['source'] == 'https://openrouter.ai/api/v1/models'
    assert recorded['fetched_prices']['models'] == ['openai/gpt-6-luna']
    assert recorded['fetched_prices']['fetched_at'].startswith('20')
    assert prices.fetched([written], serving(status=500)) == [written]  # nothing to fetch, so no request


def test_a_run_whose_prices_cannot_be_fetched_does_not_start(tmp_path, monkeypatch):
    def down(ids, transport=None):
        raise ValueError('cannot fetch OpenRouter prices (ConnectError: no route)')

    monkeypatch.setattr(prices, 'fetch', down)
    model = {'name': 'oracle', 'provider': 'oracle', 'price_usd_per_million_tokens': 'openrouter'}
    exp = experiment_for(['client-prefix-acl'], models=[model], output=str(tmp_path / 'out'))
    with pytest.raises(SystemExit, match='not starting: cannot fetch OpenRouter prices'):
        experiment.run(exp, Paths(CONFIGS), report=lambda _: None)
    assert not (tmp_path / 'out').exists()


def test_a_run_fetches_once_and_records_the_prices_in_each_plan_json(tmp_path, monkeypatch):
    asked = []

    def listing(ids, transport=None):
        asked.append(sorted(ids))
        return {'oracle': Prices(input=1, output=2)}

    monkeypatch.setattr(prices, 'fetch', listing)
    model = {'name': 'oracle', 'provider': 'oracle', 'price_usd_per_million_tokens': 'openrouter'}
    exp = experiment_for(['client-prefix-acl'], ['native', 'independent'], models=[model], output=str(tmp_path))
    experiment.run(exp, Paths(CONFIGS), report=lambda _: None)
    assert asked == [['oracle']]
    plans = [json.loads(p.read_text()) for p in sorted((tmp_path / 'test').glob('*/plan.json'))]
    assert len(plans) == 2
    for recorded in plans:
        assert recorded['model']['price_usd_per_million_tokens'] == {
            'input': 1.0,
            'output': 2.0,
            'cache_read': None,
            'cache_write': None,
        }
        assert recorded['fetched_prices']['models'] == ['oracle']
    stored = json.loads((tmp_path / 'test' / 'experiment.json').read_text())
    assert stored['experiment']['models'][0]['price_usd_per_million_tokens'] == 'openrouter'  # as configured
