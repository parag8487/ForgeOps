// SPDX-License-Identifier: Apache-2.0
import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-[10px] text-sm font-medium leading-none transition-[background-color,border-color,transform] duration-150 active:translate-y-px focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default: "border border-ink bg-ink text-paper hover:border-press hover:bg-press",
        destructive: "border border-bad bg-bad text-paper hover:opacity-90",
        outline: "border border-rule-2 bg-transparent text-ink hover:bg-sunk",
        secondary: "border border-transparent bg-sunk text-ink hover:bg-rule",
        ghost: "border border-transparent text-ink-2 hover:bg-sunk hover:text-ink",
        link: "border border-transparent text-ink underline decoration-rule-2 underline-offset-4 hover:decoration-current",
      },
      size: {
        default: "h-[42px] px-[18px]",
        sm: "h-[34px] px-3 text-[0.9rem]",
        lg: "h-11 px-7",
        icon: "h-[38px] w-[38px] p-0",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>, VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp className={cn(buttonVariants({ variant, size, className }))} ref={ref} {...props} />
    );
  },
);
Button.displayName = "Button";

export { Button, buttonVariants };
