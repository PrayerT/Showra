import { type ComponentProps } from 'react';
import { cn } from '@/utils/lib/utils';

const Label = ({ className, ...props }: ComponentProps<'label'>) => (
  <label
    data-slot="label"
    className={cn('text-[13px] text-[#6b6757]', className)}
    {...props}
  />
);

export { Label };
