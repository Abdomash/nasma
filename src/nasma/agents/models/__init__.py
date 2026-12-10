"""Model adapters by provider."""

from .base import Model, ModelError, ModelRequestError, ModelSpec, ToolCall, Turn, Usage


def create(
    spec: ModelSpec, *, api_key: str | None = None, base_url: str | None = None, seed: int | None = None
) -> Model:
    """A model for one agent. The oracle is built by the runner, which knows the scenario."""
    if spec.provider == 'openai':
        from .openai_compat import OpenAICompatible

        return OpenAICompatible(spec, api_key=api_key, base_url=base_url, seed=seed)
    if spec.provider == 'noop':
        from .noop import NoOp

        return NoOp()
    if spec.provider == 'anthropic':
        from .anthropic import AnthropicModel

        return AnthropicModel(spec, api_key=api_key, base_url=base_url)
    raise ValueError(f'provider {spec.provider!r} is built by the runner, not here')


__all__ = ['Model', 'ModelError', 'ModelRequestError', 'ModelSpec', 'ToolCall', 'Turn', 'Usage', 'create']
