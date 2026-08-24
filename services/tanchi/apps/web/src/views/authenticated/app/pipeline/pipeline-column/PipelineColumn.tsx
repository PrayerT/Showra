import { type DragEvent } from 'react';
import { type Stage } from '@/api/shared/enums';
import { type ProspectDto } from '@/api/prospects/entities/response.entities';
import { STAGE_LABEL } from '@/utils/prospect-display';
import CompanyCard from '../company-card/CompanyCard';
import { groupByCompany } from '../utils';

type PipelineColumnProps = Readonly<{
  stage: Stage;
  cards: ReadonlyArray<ProspectDto>;
  due: number;
  over: boolean;
  emptyHint: string;
  draggingId: string | null;
  onDragOver: (event: DragEvent) => void;
  onDrop: () => void;
  onOpen: (id: string) => void;
  onDragStart: (id: string) => void;
  onDragEnd: () => void;
  onQualify: (id: string, stage: Stage) => void;
  onExcluded: () => void;
}>;

const PipelineColumn = ({
  stage,
  cards,
  due,
  over,
  emptyHint,
  draggingId,
  onDragOver,
  onDrop,
  onOpen,
  onDragStart,
  onDragEnd,
  onQualify,
  onExcluded,
}: PipelineColumnProps) => (
  <div
    onDragOver={onDragOver}
    onDrop={onDrop}
    className="flex w-[236px] shrink-0 flex-col rounded-[14px] border backdrop-blur-[14px]"
    style={{
      background: over ? 'rgba(5,150,105,0.14)' : 'rgba(0,0,0,0.04)',
      borderColor: over ? 'rgba(52,211,153,0.55)' : 'rgba(255,255,255,0.06)',
    }}
  >
    <div className="flex items-center justify-between gap-2 px-[13px] pb-2.5 pt-3">
      <div className="flex items-center gap-[7px]">
        <span className="whitespace-nowrap text-[13px] font-medium tracking-tight text-[#1e1c17]">
          {STAGE_LABEL[stage]}
        </span>
        <span className="min-w-5 rounded-[9px] border border-black/8 bg-black/[0.06] px-[7px] text-center text-[11px] text-[#6b6757]">
          {cards.length}
        </span>
      </div>
      {due > 0 && (
        <span className="text-brand-400 whitespace-nowrap text-[10.5px] font-medium">
          {due} due today
        </span>
      )}
    </div>
    <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto px-2.5 pb-3">
      {groupByCompany(cards).map((group) => (
        <CompanyCard
          key={group.key}
          companyName={group.name}
          contacts={group.contacts}
          draggingId={draggingId}
          onDragStart={onDragStart}
          onDragEnd={onDragEnd}
          onOpen={onOpen}
          onQualify={onQualify}
          onExcluded={onExcluded}
        />
      ))}
      {cards.length === 0 && (
        <div className="rounded-[10px] border border-dashed border-black/10 px-2.5 py-4 text-center text-[11.5px] text-[#9a9583]">
          {emptyHint}
        </div>
      )}
    </div>
  </div>
);

export default PipelineColumn;
