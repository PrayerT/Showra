import { type ComponentProps } from 'react';
import { cva, type VariantProps } from 'class-variance-authority';
import { cn } from '@/utils/lib/utils';

const badgeVariants = cva(
  'inline-flex items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 py-1 text-[11px] font-medium',
  {
    variants: {
      variant: {
        brand: 'bg-brand-600/[0.12] text-brand-700',
        success: 'bg-[rgba(22,163,74,0.12)] text-[#15803d]',
        warning: 'bg-[rgba(217,119,6,0.12)] text-[#b45309]',
        danger: 'bg-[rgba(225,29,72,0.12)] text-[#be123c]',
        neutral: 'border border-black/8 bg-white/50 text-[#5d6b62]',
      },
    },
    defaultVariants: { variant: 'brand' },
  },
);

type BadgeProps = ComponentProps<'span'> & VariantProps<typeof badgeVariants>;

const Badge = ({ className, variant, ...props }: BadgeProps) => (
  <span data-slot="badge" className={cn(badgeVariants({ variant }), className)} {...props} />
);

export { Badge, badgeVariants };
