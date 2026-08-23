import { type ReactNode } from 'react';
import { CreditCard } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/store/context/auth.context';
import useRetrieveBillingStatus from './hooks/useRetrieveBillingStatus';
import useSubscribe from './hooks/useSubscribe';

type Properties = Readonly<{ children: ReactNode }>;

const BillingGate = ({ children }: Properties) => {
  const { state } = useAuth();
  const { data: billing, status } = useRetrieveBillingStatus();
  const subscribe = useSubscribe();
  const organizationId = state.user?.activeOrganizationId ?? null;

  const blocked =
    status === 'success' &&
    billing.state === 'expired' &&
    organizationId !== null;

  if (!blocked) {
    return <>{children}</>;
  }

  const firstVisit = !billing.hadSubscription;

  return (
    <div className="flex h-full w-full items-center justify-center px-6">
      <div className="glass-card flex w-full max-w-md flex-col items-center gap-5 p-10 text-center">
        <div className="flex size-12 items-center justify-center rounded-full bg-black/[0.07]">
          <CreditCard size={22} className="text-[#EDECF5]" />
        </div>
        <div className="flex flex-col gap-2">
          <h2 className="text-lg font-semibold text-[#EDECF5]">
            {firstVisit ? 'Start your 14-day free trial' : '你的订阅已结束'}
          </h2>
          <p className="text-sm leading-relaxed text-[#6b6757]">
            {firstVisit
              ? "Add your payment details to activate Tanchi. You won't be charged before your trial ends, and you can cancel anytime."
              : '更新账单信息以恢复获客与外联。你的数据和未完成草稿是安全的。'}
          </p>
        </div>
        <Button
          type="button"
          size="lg"
          isLoading={subscribe.isLoading}
          onClick={() => subscribe.onFetch(organizationId)}
        >
          {firstVisit ? '开始免费试用' : '更新账单'}
        </Button>
      </div>
    </div>
  );
};

export default BillingGate;
