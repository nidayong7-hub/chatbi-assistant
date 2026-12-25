import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-[2px] text-[11.5px] font-medium leading-[1.4]",
  {
    variants: {
      variant: {
        emerald:
          "border-cb-emerald-border bg-cb-emerald-bg text-cb-emerald",
        amber: "border-cb-amber-border bg-cb-amber-bg text-cb-amber",
        indigo: "border-cb-indigo-border bg-cb-indigo-bg text-cb-indigo",
        purple: "border-cb-purple-border bg-cb-purple-bg text-cb-purple",
        rose: "border-cb-rose-border bg-cb-rose-bg text-cb-rose",
        blue: "border-cb-primary-border bg-cb-primary-soft text-cb-primary",
        slate: "border-cb-border bg-cb-surface-2 text-slate-600",
      },
    },
    defaultVariants: {
      variant: "slate",
    },
  }
);

export interface TrustBadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function TrustBadge({
  className,
  variant,
  ...props
}: TrustBadgeProps) {
  return (
    <span className={cn(badgeVariants({ variant }), className)} {...props} />
  );
}
