import { type CatalogProductDto } from '@/api/settings/entities/settings.entities';
import SettingsSection from '../settings-section/SettingsSection';

type ShowraProductCardProps = Readonly<{
  products: ReadonlyArray<CatalogProductDto>;
  loading: boolean;
}>;

const categoryLabels: Readonly<Record<string, string>> = {
  'sintered-bearings-bushings': '滑动轴承与轴套',
  'sintered-pump-rotors': '齿轮泵与转子',
  'sintered-transmission-parts': '传动齿轮',
};

const categoryLabel = (category: string | null): string =>
  category === null ? '—' : (categoryLabels[category] ?? category);

const ShowraProductCard = ({ products, loading }: ShowraProductCardProps) => {
  if (loading) {
    return (
      <SettingsSection title="产品（来自 Catalog）">
        <p className="text-sm text-[#6b6757]">加载中…</p>
      </SettingsSection>
    );
  }

  if (products.length === 0) {
    return (
      <SettingsSection title="产品（来自 Catalog）">
        <p className="text-sm text-[#6b6757]">暂无产品。</p>
      </SettingsSection>
    );
  }

  return (
    <SettingsSection title={`产品（来自 Catalog）· ${products.length}`}>
      <div className="grid grid-cols-1 gap-x-5 gap-y-1.5 sm:grid-cols-2">
        {products.map((product) => (
          <div
            key={product.snapshot_id}
            className="flex items-center justify-between gap-3 border-b border-black/[0.06] py-1.5"
          >
            <span className="truncate text-[13px] font-medium text-[#1e1c17]">
              {product.name}
            </span>
            <span className="shrink-0 rounded-md bg-black/[0.04] px-2 py-0.5 text-[11px] text-[#6b6757]">
              {categoryLabel(product.category)}
            </span>
          </div>
        ))}
      </div>
    </SettingsSection>
  );
};

export default ShowraProductCard;
