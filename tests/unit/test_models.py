"""Model adapters: transcript translation, the OpenAI-compatible client, and record/replay."""

import json
from types import SimpleNamespace

import pytest
from openai._models import construct_type
from openai.types.chat import ChatCompletion

from nasma.agents.models.anthropic import to_anthropic, to_tools
from nasma.agents.models.base import Model, ModelError, ModelRequestError, ModelSpec, Turn
from nasma.agents.models.openai_compat import OpenAICompatible
from nasma.agents.models.replay import Recorder, Replayer


def test_openai_transcripts_become_anthropic_messages():
    system, messages = to_anthropic(
        [
            {'role': 'system', 'content': 'be careful'},
            {'role': 'user', 'content': 'ticket'},
            {
                'role': 'assistant',
                'content': 'checking',
                'tool_calls': [
                    {
                        'id': 'c1',
                        'type': 'function',
                        'function': {'name': 'probe_http', 'arguments': '{"host": "amon"}'},
                    },
                    {'id': 'c2', 'type': 'function', 'function': {'name': 'switch_flows', 'arguments': '{}'}},
                ],
            },
            {'role': 'tool', 'tool_call_id': 'c1', 'content': 'HTTP 200'},
            {'role': 'tool', 'tool_call_id': 'c2', 'content': 'no flows'},
            {'role': 'user', 'content': '[message from fabric] done'},
        ]
    )
    assert system == 'be careful'
    assert [m['role'] for m in messages] == ['user', 'assistant', 'user']
    assert messages[1]['content'][1] == {
        'type': 'tool_use',
        'id': 'c1',
        'name': 'probe_http',
        'input': {'host': 'amon'},
    }
    assert [b['type'] for b in messages[2]['content']] == ['tool_result', 'tool_result', 'text']
    tools = to_tools(
        [
            {
                'type': 'function',
                'function': {'name': 'f', 'description': 'd', 'parameters': {'type': 'object', 'properties': {}}},
            }
        ]
    )
    assert tools == [{'name': 'f', 'description': 'd', 'input_schema': {'type': 'object', 'properties': {}}}]


class Echo(Model):
    async def complete(self, messages, tools):
        return Turn(message={'role': 'assistant', 'content': f'{len(messages)} messages'})


async def test_recorded_turns_replay_and_divergence_is_loud(tmp_path):
    path = tmp_path / 'cassette.jsonl'
    recorder = Recorder(Echo(), path)
    first = await recorder.complete([{'role': 'user', 'content': 'a'}], [])
    replayer = Replayer(path)
    assert (await replayer.complete([{'role': 'user', 'content': 'a'}], [])) == first
    try:
        await replayer.complete([{'role': 'user', 'content': 'b'}], [])
    except KeyError as exc:
        assert 'diverged' in str(exc)
    else:
        raise AssertionError('a diverging transcript must not replay')


class Endpoint:
    """Stands in for a client's ``chat.completions`` or ``messages``: answers with *response* and keeps the request."""

    def __init__(self, response):
        self.response, self.request = response, None

    async def create(self, **kwargs):
        self.request = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def openai_model(response, **spec):
    model = OpenAICompatible(ModelSpec(name='g', **spec), api_key='k', base_url='https://openrouter.ai/api/v1')
    completions = Endpoint(response)
    model.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return model, completions


async def test_both_adapters_report_why_the_provider_ended_the_turn():
    from anthropic.types import Message

    from nasma.agents.models.anthropic import AnthropicModel

    claude = AnthropicModel(ModelSpec(name='c', provider='anthropic'), api_key='k', base_url=None)
    claude.client = SimpleNamespace(messages=Endpoint(Message.model_validate({
        'id': 'm', 'type': 'message', 'role': 'assistant', 'model': 'c', 'stop_reason': 'max_tokens',
        'content': [{'type': 'thinking', 'thinking': '...', 'signature': 's'}],
        'usage': {'input_tokens': 1, 'output_tokens': 2},
    })))  # fmt: skip
    turn = await claude.complete([{'role': 'user', 'content': 'hi'}], [])
    assert (turn.stop_reason, turn.tool_calls, turn.message['content']) == ('max_tokens', [], None)

    gpt, _ = openai_model(ChatCompletion.model_validate({
        'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'g',
        'choices': [{'index': 0, 'finish_reason': 'length', 'message': {'role': 'assistant', 'content': 'par'}}],
    }))  # fmt: skip
    assert (await gpt.complete([{'role': 'user', 'content': 'hi'}], [])).stop_reason == 'length'


async def test_openai_tool_calls_usage_and_openrouter_cost_are_read():
    def call(i, arguments):
        return {'id': f'c{i}', 'type': 'function', 'function': {'name': 'probe_http', 'arguments': arguments}}

    response = ChatCompletion.model_validate({
        'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'vendor/g-0613', 'provider': 'Fireworks',
        'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {
            'role': 'assistant', 'content': None,
            'tool_calls': [call(1, '{"host": "amon"}'), call(2, '{"host": '), call(3, '[1]'), call(4, '')],
        }}],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120, 'cost': 0.0012,
                  'completion_tokens_details': {'reasoning_tokens': 7},
                  'prompt_tokens_details': {'cached_tokens': 64}},
    })  # fmt: skip
    model, completions = openai_model(response, temperature=0.2, extra_body={'reasoning': {'effort': 'low'}})
    turn = await model.complete([{'role': 'user', 'content': 'hi'}], [])
    assert [c.arguments for c in turn.tool_calls] == [{'host': 'amon'}, {'_unparsed': '{"host": '}, {}, {}]
    assert turn.usage.model_dump(exclude={'latency_s'}) == {
        'prompt_tokens': 100, 'completion_tokens': 20, 'reasoning_tokens': 7, 'cached_tokens': 64,
        'cost_usd': 0.0012, 'served_model': 'vendor/g-0613', 'provider': 'Fireworks',
    }  # fmt: skip
    assert turn.message['tool_calls'][0]['id'] == 'c1' and turn.stop_reason == 'tool_calls'
    # OpenRouter reports cost only when asked; the spec's own extra body and settings go along.
    assert completions.request['extra_body'] == {'reasoning': {'effort': 'low'}, 'usage': {'include': True}}
    assert completions.request['temperature'] == 0.2 and 'tools' not in completions.request


@pytest.mark.parametrize(
    'response',
    [RuntimeError('rate limited'), ChatCompletion(id='r', object='chat.completion', created=0, model='g', choices=[])],
)
async def test_openai_failures_and_empty_answers_are_model_errors(response):
    model, _ = openai_model(response)
    with pytest.raises(ModelError, match=r'^g: '):
        await model.complete([{'role': 'user', 'content': 'hi'}], [])


class Refused(Exception):
    """What the OpenAI and Anthropic SDKs raise for an HTTP error: the status is on the exception."""

    def __init__(self, status_code, message, code=None):
        super().__init__(f'Error code: {status_code} - {message}')
        self.status_code, self.code = status_code, code


@pytest.mark.parametrize(
    ('error', 'too_long'),
    [
        (Refused(400, 'maximum context length exceeded', 'context_length_exceeded'), True),
        (Refused(400, 'prompt is too long: 210000 tokens > 200000 maximum'), True),
        (Refused(400, 'input length and `max_tokens` exceed context limit: 197000 + 8192 > 200000'), True),
        (Refused(413, 'request too large'), True),
        (Refused(400, 'Your credit balance is too low to access the API.'), False),  # the account: an outage
        (Refused(422, 'invalid value for temperature'), False),
        (Refused(429, 'rate limited'), False),
        (Refused(503, 'overloaded'), False),
    ],
)
async def test_only_a_request_too_long_is_the_agent_s_own_outcome(error, too_long):
    model, _ = openai_model(error)
    with pytest.raises(ModelError) as raised:
        await model.complete([{'role': 'user', 'content': 'hi'}], [])
    assert isinstance(raised.value, ModelRequestError) is too_long


async def test_the_transcript_keeps_only_tool_calls_that_get_a_result():
    def reply(calls):
        return construct_type(type_=ChatCompletion, value={
            'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': 'm',
            'choices': [{'index': 0, 'finish_reason': 'tool_calls',
                         'message': {'role': 'assistant', 'content': None, 'tool_calls': calls}}],
        })  # fmt: skip

    broken = {'id': 'c1', 'type': 'function', 'function': {'name': 'probe', 'arguments': '{"url": "http://x"'}}
    model, _ = openai_model(reply([{'id': 'c3', 'type': 'function'}]))
    assert (await model.complete([], [])).message == {'role': 'assistant', 'content': ''}  # never bare
    model, _ = openai_model(reply([broken, {'id': 'c3', 'type': 'function'}]))
    turn = await model.complete([], [])
    assert [c.id for c in turn.tool_calls] == ['c1']  # the call with no function is gone, from the transcript too
    (sent,) = turn.message['tool_calls']
    assert json.loads(sent['function']['arguments']) == {'_unparsed': '{"url": "http://x"'}  # valid JSON now
    model, _ = openai_model(reply([{'id': None, 'type': 'function', 'function': {'name': 'probe', 'arguments': '{}'}}]))
    turn = await model.complete([{'role': 'user', 'content': 'hi'}], [])
    assert turn.tool_calls[0].id and turn.message['tool_calls'][0]['id'] == turn.tool_calls[0].id


async def test_anthropic_counts_cache_writes_and_keeps_thinking_for_the_next_turn():
    from anthropic.types import Message

    from nasma.agents.models.anthropic import AnthropicModel

    claude = AnthropicModel(ModelSpec(name='c', provider='anthropic'), api_key='k', base_url=None)
    claude.client = SimpleNamespace(messages=Endpoint(Message.model_validate({
        'id': 'm', 'type': 'message', 'role': 'assistant', 'model': 'c', 'stop_reason': 'tool_use',
        'content': [{'type': 'thinking', 'thinking': 'look', 'signature': 's'},
                    {'type': 'tool_use', 'id': 't1', 'name': 'probe', 'input': {}}],
        'usage': {'input_tokens': 10, 'output_tokens': 2, 'cache_read_input_tokens': 100,
                  'cache_creation_input_tokens': 1000},
    })))  # fmt: skip
    turn = await claude.complete([{'role': 'user', 'content': 'hi'}], [])
    assert (turn.usage.prompt_tokens, turn.usage.cached_tokens, turn.usage.cost_usd) == (1110, 100, None)
    _, converted = to_anthropic([{'role': 'user', 'content': 'hi'}, turn.message])
    assert [b['type'] for b in converted[1]['content']] == ['thinking', 'tool_use']
    thinking_only = {'role': 'assistant', 'content': None, 'anthropic_content': [{'type': 'thinking', 'thinking': '.'}]}
    _, converted = to_anthropic([{'role': 'user', 'content': 'hi'}, thinking_only])  # cut off while thinking
    assert converted[1]['content'] == [{'type': 'text', 'text': '(no content)'}]


def anthropic_turn(**spec):
    from anthropic.types import Message

    from nasma.agents.models.anthropic import AnthropicModel

    claude = AnthropicModel(ModelSpec(name='c', provider='anthropic', **spec), api_key='k', base_url=None)
    claude.client = SimpleNamespace(messages=Endpoint(Message.model_validate({
        'id': 'm', 'type': 'message', 'role': 'assistant', 'model': 'c', 'stop_reason': 'end_turn',
        'content': [{'type': 'text', 'text': 'done'}],
        'usage': {'input_tokens': 1_000_000, 'output_tokens': 100_000, 'cache_read_input_tokens': 2_000_000,
                  'cache_creation_input_tokens': 400_000},
    })))  # fmt: skip
    return claude.complete([{'role': 'user', 'content': 'hi'}], [])


async def test_a_reported_cost_wins_over_the_entry_s_prices():
    response = ChatCompletion.model_validate({
        'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'g',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'ok'}}],
        'usage': {'prompt_tokens': 1000, 'completion_tokens': 10, 'total_tokens': 1010, 'cost': 0.0012},
    })  # fmt: skip
    model, _ = openai_model(response, price_usd_per_million_tokens={'input': 3, 'output': 15})
    assert (await model.complete([{'role': 'user', 'content': 'hi'}], [])).usage.cost_usd == 0.0012


async def test_prices_cost_the_calls_a_provider_reports_no_cost_for():
    prices = {'input': 3, 'output': 15, 'cache_read': 0.3, 'cache_write': 3.75}
    turn = await anthropic_turn(price_usd_per_million_tokens=prices)
    assert turn.usage.cost_usd == pytest.approx(3 + 1.5 + 0.6 + 1.5)  # input, output, cache reads, cache writes
    # a cache-read price left out is the input price: as if the tokens had not been cached
    turn = await anthropic_turn(price_usd_per_million_tokens={'input': 3, 'output': 15, 'cache_write': 3.75})
    assert turn.usage.cost_usd == pytest.approx(3 * 3 + 1.5 + 1.5)
    # a cache-write price left out leaves a call that wrote the cache unknown: the input price would undercount
    assert (await anthropic_turn(price_usd_per_million_tokens={'input': 3, 'output': 15})).usage.cost_usd is None
    response = ChatCompletion.model_validate({
        'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'g',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'ok'}}],
        'usage': {'prompt_tokens': 1_000_000, 'completion_tokens': 200_000, 'total_tokens': 1_200_000,
                  'prompt_tokens_details': {'cached_tokens': 500_000}},
    })  # fmt: skip
    model, _ = openai_model(response, price_usd_per_million_tokens={'input': 2, 'output': 8, 'cache_read': 0.5})
    assert (await model.complete([{'role': 'user', 'content': 'hi'}], [])).usage.cost_usd == pytest.approx(
        1 + 0.25 + 1.6
    )


async def test_without_a_reported_cost_or_prices_the_cost_stays_unknown():
    assert (await anthropic_turn()).usage.cost_usd is None
    response = ChatCompletion.model_validate({
        'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'g',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'ok'}}],
    })  # fmt: skip
    model, _ = openai_model(response, price_usd_per_million_tokens={'input': 3, 'output': 15})
    assert (await model.complete([{'role': 'user', 'content': 'hi'}], [])).usage.cost_usd is None  # no usage block
    with pytest.raises(ValueError, match='output'):
        ModelSpec(name='c', price_usd_per_million_tokens={'input': 3})  # half a price is a mistake, not a default


async def test_the_noop_baseline_finishes_at_once_and_needs_no_key():
    from nasma.agents.models import ModelSpec, create
    from nasma.runner.config import missing_key

    spec = ModelSpec(name='noop', provider='noop')
    turn = await create(spec).complete([{'role': 'user', 'content': 'Customers cannot order.'}], [])
    assert [c.name for c in turn.tool_calls] == ['finish'] and turn.usage.cost_usd == 0
    assert missing_key(spec) is None


async def test_openai_compatible_prices_need_both_token_counts_and_a_cache_write_price_for_cache_writes():
    from openai.types import CompletionUsage

    def response(usage):
        r = ChatCompletion.model_validate({
            'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'g',
            'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'ok'}}],
        })  # fmt: skip
        r.usage = CompletionUsage.model_construct(**usage)  # as the SDK builds it: unvalidated, so it may be partial
        return r

    async def cost(usage, **prices):
        model, _ = openai_model(response(usage), price_usd_per_million_tokens={'input': 3, 'output': 10, **prices})
        return (await model.complete([{'role': 'user', 'content': 'hi'}], [])).usage.cost_usd

    writes = {'prompt_tokens': 1000, 'completion_tokens': 10, 'total_tokens': 1010,
              'prompt_tokens_details': {'cache_write_tokens': 500}}  # fmt: skip
    assert await cost(writes) is None  # cache writes cost more than input: unknown without their price
    assert await cost(writes, cache_write=4) == pytest.approx((500 * 3 + 500 * 4 + 10 * 10) / 1e6)
    assert await cost({'prompt_tokens': 1000, 'total_tokens': 1010}) is None  # no output count: unknown


async def test_both_clients_retry_as_the_model_entry_says_and_the_seed_is_sent():
    from nasma.agents.models.anthropic import AnthropicModel

    for spec in ({}, {'max_retries': 6}):
        want = spec.get('max_retries', 2)
        openai = OpenAICompatible(ModelSpec(name='g', **spec), api_key='k', base_url=None)
        claude = AnthropicModel(ModelSpec(name='c', provider='anthropic', **spec), api_key='k', base_url=None)
        assert openai.client.max_retries == claude.client.max_retries == want
    response = ChatCompletion.model_validate({
        'id': 'r', 'object': 'chat.completion', 'created': 0, 'model': 'g',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'ok'}}],
    })  # fmt: skip
    model, completions = openai_model(response)
    model.seed = 1234
    await model.complete([{'role': 'user', 'content': 'hi'}], [])
    assert completions.request['seed'] == 1234


def test_retries_at_their_default_keep_episode_ids():
    from nasma.runner.config import Experiment, Paths, plan

    from ..conftest import CONFIGS

    def ids(**model):
        exp = Experiment.model_validate(
            {
                'name': 't',
                'topology': 'small-tree',
                'scenarios': ['client-prefix-acl'],
                'models': [{'name': 'm', **model}],
            }
        )
        return [e.id for e in plan(exp, Paths(CONFIGS))]

    assert ids() == ids(max_retries=2) != ids(max_retries=6)
