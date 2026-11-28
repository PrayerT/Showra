import { type AxiosInstance } from 'axios';
import { throwApiError } from '@/api/shared/extract-error';
import { SettingsErrors } from './entities/errors';
import { type CatalogProductDto } from './entities/settings.entities';

const getCatalogProducts =
  (axios: AxiosInstance) => async (): Promise<ReadonlyArray<CatalogProductDto>> => {
    try {
      const response = await axios.get<{ products: ReadonlyArray<CatalogProductDto> }>(
        '/settings/products',
      );
      return response.data.products;
    } catch (error: unknown) {
      return throwApiError(error, SettingsErrors.fetchFailed);
    }
  };

export { getCatalogProducts };
