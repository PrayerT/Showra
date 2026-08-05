from .mock import MockChannelProvider

_PROVIDERS = {MockChannelProvider.key: MockChannelProvider()}


def get_channel_provider(provider_key: str):
    try:
        return _PROVIDERS[provider_key]
    except KeyError as exc:
        raise ValueError(f"Unsupported channel provider: {provider_key}") from exc

