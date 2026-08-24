import { ExternalLink } from 'lucide-react';
import { type CatalogProductDto } from '@/api/settings/entities/settings.entities';
import SettingsSection from '../settings-section/SettingsSection';

const SHOWRA_ADMIN_ORIGIN =
  import.meta.env.VITE_SHOWRA_ADMIN_ORIGIN ?? 'https://showra-admin.yisuitec.com';

type ShowraProductCardProps = Readonly<{
  products: ReadonlyArray<CatalogProductDto>;
  loading: boolean;
}>;

const ShowraProductCard = ({ products, loading }: ShowraProductCardProps) => {
  if (loading) {
    return (
      <SettingsSection title="产品（来自 Catalog）">
        <p className="text-sm text-[#6b6757]">加载中…</p>
      </SettingsSection>
    );
  }

  return (
    <SettingsSection title="产品（来自 Catalog）">
      <p className="text-sm text-[#6b6757]">
        产品目录由 Showra Catalog 维护，共 {products.length} 个已发布产品。引擎运行时自动从中挑选产品、为每位客户生成定制图册。
      </p>
      <a
        href={SHOWRA_ADMIN_ORIGIN}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1.5 text-sm font-medium text-[#059669] hover:underline"
      >
        在 Catalog 查看产品
        <ExternalLink size={14} />
      </a>
    </SettingsSection>
  );
};

export default ShowraProductCard;
