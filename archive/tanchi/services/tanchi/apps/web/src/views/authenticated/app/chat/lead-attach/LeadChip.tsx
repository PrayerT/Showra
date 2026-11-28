import { X } from 'lucide-react';
import { type ChatLeadDto } from '@/api/chat/entities/response.entities';

type LeadChipProps = Readonly<{
  lead: ChatLeadDto;
  onRemove: (leadId: string) => void;
}>;

const LeadChip = ({ lead, onRemove }: LeadChipProps) => (
  <span className="flex items-center gap-1.5 rounded-full border border-black/8 bg-black/[0.05] py-1 pl-3 pr-1.5 text-[12px] text-[#1e1c17]">
    <span className="truncate">
      {lead.name} <span className="text-[#9a9583]">· {lead.company}</span>
    </span>
    <button
      type="button"
      onClick={() => onRemove(lead.leadId)}
      aria-label={`Remove ${lead.name}`}
      className="flex size-[18px] items-center justify-center rounded-full text-[#9a9583] transition-colors hover:bg-black/10 hover:text-[#1e1c17]"
    >
      <X size={12} />
    </button>
  </span>
);

export default LeadChip;
