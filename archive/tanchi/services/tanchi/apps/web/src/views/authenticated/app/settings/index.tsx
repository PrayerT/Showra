import { useEffect, useState } from 'react';
import { useForm, useFieldArray } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { Plus } from 'lucide-react';
import { AppScreen } from '../AppScreen';
import { AppError, AppLoader } from '@/components/AsyncState';
import { Button } from '@/components/ui/button';
import { Form } from '@/components/ui/form';
import MarketCard from './market-card/MarketCard';
import ShowraProductCard from './showra-product/ShowraProductCard';
import { type CatalogProductDto } from '@/api/settings/entities/settings.entities';
import { getCatalogProductsAxios } from '@/api/api';
import useRetrieveSettings from './hooks/useRetrieveSettings';
import useUpdateSettings from './hooks/useUpdateSettings';
import {
  DEFAULT_SETTINGS,
  EMPTY_MARKET,
  settingsSchema,
  toFormValues,
  type SettingsFormValues,
} from './utils';

const Settings = () => {
  const form = useForm<SettingsFormValues>({
    resolver: zodResolver(settingsSchema),
    mode: 'onChange',
    defaultValues: DEFAULT_SETTINGS,
  });
  const markets = useFieldArray({ control: form.control, name: 'markets' });
  const [catalogProducts, setCatalogProducts] = useState<
    ReadonlyArray<CatalogProductDto> | null
  >(null);

  useEffect(() => {
    getCatalogProductsAxios()
      .then(setCatalogProducts)
      .catch(() => setCatalogProducts([]));
  }, []);

  const { status, refetch } = useRetrieveSettings({
    onLoaded: (data) => {
      form.reset(toFormValues(data));
    },
  });
  const { onFetch: save, isLoading: saving } = useUpdateSettings({
    onSaved: (data) => form.reset(toFormValues(data)),
  });

  if (status === 'loading') {
    return (
      <AppScreen title="设置">
        <AppLoader />
      </AppScreen>
    );
  }
  if (status === 'error') {
    return (
      <AppScreen title="设置">
        <AppError onRetry={refetch} />
      </AppScreen>
    );
  }

  return (
    <AppScreen title="设置">
      <div className="h-full overflow-y-auto px-[30px] py-7">
        <Form {...form}>
          <form
            onSubmit={form.handleSubmit((values) => save(values))}
            className="mx-auto flex max-w-[720px] flex-col gap-4"
          >
            <div className="flex items-center justify-between">
              <p className="text-sm text-[#6b6757]">
                定义产品、市场和目标客户，引擎据此自动发现企业与起草外联。
              </p>
              <Button
                type="submit"
                size="lg"
                isLoading={saving}
                disabled={!form.formState.isValid}
              >
                保存
              </Button>
            </div>

            <ShowraProductCard products={catalogProducts ?? []} loading={catalogProducts === null} />

            <div className="mt-2 flex items-center justify-between">
              <h2 className="text-sm font-medium text-[#1e1c17]">市场</h2>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => markets.append(EMPTY_MARKET)}
              >
                <Plus size={14} /> 添加市场
              </Button>
            </div>

            <div className="flex flex-col gap-3.5">
              {markets.fields.map((item, index) => (
                <MarketCard
                  key={item.id}
                  control={form.control}
                  index={index}
                  canRemove={markets.fields.length > 1}
                  onRemove={() => markets.remove(index)}
                />
              ))}
            </div>
          </form>
        </Form>
      </div>
    </AppScreen>
  );
};

export default Settings;
