import { Building2 } from 'lucide-react';
import { type Stage } from '@/api/shared/enums';
import { type ProspectDto } from '@/api/prospects/entities/response.entities';
import ContactRow from '../contact-row/ContactRow';

type CompanyCardProps = Readonly<{
  companyName: string;
  contacts: ReadonlyArray<ProspectDto>;
  draggingId: string | null;
  onDragStart: (id: string) => void;
  onDragEnd: () => void;
  onOpen: (id: string) => void;
  onQualify: (id: string, stage: Stage) => void;
  onExcluded: () => void;
}>;

const CompanyCard = ({
  companyName,
  contacts,
  draggingId,
  onDragStart,
  onDragEnd,
  onOpen,
  onQualify,
  onExcluded,
}: CompanyCardProps) => (
  <div className="rounded-xl border border-black/8 bg-[#ffffff] p-2 shadow-[0_8px_20px_-14px_rgba(0,0,0,0.7)]">
    <div className="flex items-center gap-2 px-1.5 pb-2 pt-1">
      <span className="flex size-6 shrink-0 items-center justify-center rounded-md bg-brand-600/[0.14] text-brand-600">
        <Building2 size={13} />
      </span>
      <span className="min-w-0 truncate text-[13px] font-medium tracking-tight text-[#1e1c17]">
        {companyName}
      </span>
      <span className="ml-auto shrink-0 rounded-md border border-black/8 bg-black/[0.04] px-1.5 text-[11px] text-[#9a9583]">
        {contacts.length} 联系人
      </span>
    </div>
    <div className="flex flex-col gap-1.5">
      {contacts.map((prospect) => (
        <ContactRow
          key={prospect.id}
          prospect={prospect}
          dragging={draggingId === prospect.id}
          onOpen={() => onOpen(prospect.id)}
          onDragStart={() => onDragStart(prospect.id)}
          onDragEnd={onDragEnd}
          onQualify={(next) => onQualify(prospect.id, next)}
          onExcluded={onExcluded}
        />
      ))}
    </div>
  </div>
);

export default CompanyCard;
