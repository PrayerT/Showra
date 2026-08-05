from .base import InventoryProviderError
from .fixture_wms import FixtureWmsProvider

PROVIDERS = {FixtureWmsProvider.key: FixtureWmsProvider()}


def get_inventory_provider(provider_key):
    try:
        return PROVIDERS[provider_key]
    except KeyError as error:
        raise InventoryProviderError(
            f"Unsupported inventory provider: {provider_key}",
            code="PROVIDER_NOT_SUPPORTED",
        ) from error
