// SPDX-License-Identifier: Apache-2.0
import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium transition-colors focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2",
  {
    variants: {
      variant: {
        default: "border-transparent bg-primary text-primary-foreground",
        secondary: "border-transparent bg-sunk text-ink",
        destructive: "border-bad/40 bg-bad-soft text-bad",
        outline: "text-ink-2 border-rule-2 bg-transparent",
        // Finished work is steel, never green.
        success: "border-rule-2 bg-sunk text-ink",
        // Static waiting/attention stays monochrome steel so orange is reserved for active work.
        warning: "border-ink/35 bg-surface text-ink",
        // Strictly for work happening right now.
        hot: "border-hot/60 bg-hot/10 text-hot-ink",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}

export { Badge, badgeVariants };
