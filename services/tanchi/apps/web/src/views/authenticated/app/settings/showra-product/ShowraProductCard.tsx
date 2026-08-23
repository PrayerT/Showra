import { type ShowraProduct } from '@/api/settings/entities/settings.entities';
import SettingsSection from '../settings-section/SettingsSection';

type ShowraProductCardProps = Readonly<{ product: ShowraProduct }>;

const ShowraProductCard = ({ product }: ShowraProductCardProps) => {
  if (product.name === '') return null;
  return (
    <SettingsSection title="Showra 产品（来自 Catalog）">
      <div className="flex flex-col gap-4">
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-sm font-medium text-[#1e1c17]">{product.name}</p>
            {product.applicationScenarios.length > 0 && (
              <p className="mt-1 text-xs text-[#6b6757]">
                {product.applicationScenarios.join(' / ')}
              </p>
            )}
          </div>
        </div>

        {product.sellingPoints.length > 0 && (
          <div>
            <p className="mb-1.5 text-[11px] uppercase tracking-[0.06em] text-[#9a9583]">
              卖点
            </p>
            <ul className="flex flex-col gap-1">
              {product.sellingPoints.map((point) => (
                <li key={point} className="text-[13px] text-[#1e1c17]">
                  • {point}
                </li>
              ))}
            </ul>
          </div>
        )}

        {product.parameters.length > 0 && (
          <div>
            <p className="mb-1.5 text-[11px] uppercase tracking-[0.06em] text-[#9a9583]">
              参数
            </p>
            <div className="flex flex-wrap gap-2">
              {product.parameters.map((parameter) => (
                <span
                  key={parameter.key}
                  className="rounded-[8px] border border-black/[0.08] bg-black/[0.03] px-2.5 py-1 text-xs text-[#1e1c17]"
                >
                  {parameter.key}: {parameter.value}
                </span>
              ))}
            </div>
          </div>
        )}

        {product.images.length > 0 && (
          <div>
            <p className="mb-1.5 text-[11px] uppercase tracking-[0.06em] text-[#9a9583]">
              图片
            </p>
            <div className="flex flex-wrap gap-2">
              {product.images.map((image) => (
                <img
                  key={image}
                  src={image}
                  alt={product.name}
                  className="h-16 w-16 rounded-[10px] border border-black/[0.08] object-cover"
                />
              ))}
            </div>
          </div>
        )}
      </div>
    </SettingsSection>
  );
};

export default ShowraProductCard;
