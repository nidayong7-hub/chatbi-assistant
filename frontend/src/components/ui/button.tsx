import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-md text-[13px] font-medium transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cb-primary/30 disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default:
          "bg-cb-primary text-white shadow-[0_1px_2px_rgba(29,78,216,0.25)] hover:bg-cb-primary-hover",
        outline:
          "border border-cb-border-strong bg-cb-surface text-cb-text-2 hover:border-slate-400 hover:bg-cb-surface-2",
        ghost: "text-cb-text-3 hover:bg-cb-surface-2 hover:text-cb-text",
        trace:
          "border border-cb-purple-border bg-cb-purple-bg font-semibold text-cb-purple hover:border-purple-300 hover:bg-purple-100",
        danger:
          "border border-cb-rose-border bg-cb-rose-bg font-semibold text-cb-rose hover:bg-rose-100",
      },
      size: {
        default: "px-3 py-1.5",
        sm: "px-2.5 py-1 text-[12px]",
        xs: "rounded-[5px] px-2 py-[3px] text-[11.5px]",
        icon: "h-8 w-8",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  }
);
Button.displayName = "Button";
