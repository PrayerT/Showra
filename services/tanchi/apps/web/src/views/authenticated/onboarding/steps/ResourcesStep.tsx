import { Sparkles } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { type CompleteOnboardingDto } from '@/api/onboarding/entities/request.entities';
import { DarkInput, DarkTextarea, LabeledField } from '../fields';

type ResourcesStepProps = Readonly<{
  productPageUrl: string;
  salesDeckUrl: string;
  companyProfile: string;
  generating: boolean;
  onChange: (patch: Partial<CompleteOnboardingDto>) => void;
  onGenerate: () => void;
}>;

const ResourcesStep = ({
  productPageUrl,
  salesDeckUrl,
  companyProfile,
  generating,
  onChange,
  onGenerate,
}: ResourcesStepProps) => (
  <div className="flex flex-col gap-3.5">
    <LabeledField label="产品页">
      <DarkInput
        placeholder="https://"
        value={productPageUrl}
        onChange={(event) => onChange({ productPageUrl: event.target.value })}
      />
    </LabeledField>
    <LabeledField label="销售资料">
      <DarkInput
        placeholder="添加链接"
        value={salesDeckUrl}
        onChange={(event) => onChange({ salesDeckUrl: event.target.value })}
      />
    </LabeledField>
    <div>
      <div className="mb-[7px] flex items-center justify-between">
        <span className="text-[13px] text-[#6b6757]">公司介绍</span>
        <Button variant="outline" size="sm" isLoading={generating} onClick={onGenerate}>
          {!generating && <Sparkles size={13} />}
          Generate
        </Button>
      </div>
      <DarkTextarea
        rows={4}
        placeholder="让 AI 根据你的网站起草，或自己填写。"
        value={companyProfile}
        onChange={(event) => onChange({ companyProfile: event.target.value })}
      />
    </div>
  </div>
);

export { ResourcesStep };
