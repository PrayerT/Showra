import { GraduationCap } from 'lucide-react';
import { AppScreen } from '../AppScreen';
import { AppEmpty, AppError, AppLoader } from '@/components/AsyncState';
import useRetrieveLearnings from './hooks/useRetrieveLearnings';
import LearningCard from './learning-card/LearningCard';

const Learnings = () => {
  const { data, status, refetch } = useRetrieveLearnings();

  if (status === 'loading') {
    return (
      <AppScreen title="学习">
        <AppLoader />
      </AppScreen>
    );
  }
  if (status === 'error') {
    return (
      <AppScreen title="学习">
        <AppError onRetry={refetch} />
      </AppScreen>
    );
  }

  const learnings = data ?? [];

  if (learnings.length === 0) {
    return (
      <AppScreen title="学习">
        <AppEmpty
          icon={<GraduationCap size={22} />}
          title="还没有学习记录"
          hint="Agent 与若干企业互动后，会在这里总结每个目标客户有效的方式。"
        />
      </AppScreen>
    );
  }

  return (
    <AppScreen title="学习">
      <div className="h-full overflow-y-auto px-[30px] py-7">
        <div className="mx-auto max-w-[780px]">
          <p className="mb-5 text-sm leading-relaxed text-[#6b6757]">
            What the agent observes about your prospects, summarized plainly. Nothing to
            tune — this refines the next messages.
          </p>
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
            {learnings.map((learning) => (
              <LearningCard key={learning.icp} learning={learning} />
            ))}
          </div>
        </div>
      </div>
    </AppScreen>
  );
};

export default Learnings;
