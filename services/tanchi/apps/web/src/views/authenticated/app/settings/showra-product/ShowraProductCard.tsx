import { type CatalogProductDto } from '@/api/settings/entities/settings.entities';
import SettingsSection from '../settings-section/SettingsSection';

type ShowraProductCardProps = Readonly<{
  products: ReadonlyArray<CatalogProductDto>;
  loading: boolean;
}>;

const statusLabel = (status: string): string => {
  if (status === 'ACTIVE' || status === 'PUBLISHED') return '已发布';
  if (status === 'ARCHIVED') return '已归档';
  return status;
};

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
    <SettingsSection title="产品（来自 Catalog）">
      <div className="flex flex-col gap-2">
        {products.map((product) => (
          <div
            key={product.snapshot_id}
            className="flex items-center justify-between gap-3 rounded-lg border border-black/[0.07] px-3 py-2"
          >
            <span className="truncate text-sm text-[#1e1c17]">{product.name}</span>
            <span className="shrink-0 text-xs text-[#9a9583]">
              {product.category ?? '—'} · {statusLabel(product.status)}
            </span>
          </div>
        ))}
      </div>
    </SettingsSection>
  );
};

export default ShowraProductCard;
