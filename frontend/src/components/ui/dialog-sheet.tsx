"use client";

import * as React from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export const Sheet = DialogPrimitive.Root;
export const SheetTrigger = DialogPrimitive.Trigger;
export const SheetClose = DialogPrimitive.Close;

export function SheetContent({
  className,
  children,
  widthClass = "w-[460px]",
  ...props
}: React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content> & {
  widthClass?: string;
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-slate-900/45 backdrop-blur-[1px] transition-opacity" />
      <DialogPrimitive.Content
        className={cn(
          "fixed inset-y-0 right-0 z-50 flex h-full max-w-[96vw] flex-col bg-cb-surface shadow-cb-lg outline-none",
          widthClass,
          className
        )}
        {...props}
      >
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

export function SheetHeader({
  className,
  children,
  showClose = true,
}: {
  className?: string;
  children: React.ReactNode;
  showClose?: boolean;
}) {
  return (
    <div
      className={cn(
        "flex items-center justify-between gap-2.5 border-b border-cb-border bg-cb-surface px-[18px] py-3.5",
        className
      )}
    >
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
        {children}
      </div>
      {showClose && (
        <DialogPrimitive.Close
          className="rounded-md p-1 text-cb-text-3 transition hover:bg-cb-surface-2 hover:text-cb-text"
          aria-label="关闭抽屉"
        >
          <X className="h-4 w-4" />
        </DialogPrimitive.Close>
      )}
    </div>
  );
}

export const SheetTitle = DialogPrimitive.Title;

export const Dialog = DialogPrimitive.Root;
export const DialogClose = DialogPrimitive.Close;

export function DialogContent({
  className,
  children,
  widthClass = "w-[460px]",
  ...props
}: React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content> & {
  widthClass?: string;
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-slate-900/45 backdrop-blur-[1px]" />
      <DialogPrimitive.Content
        className={cn(
          "fixed left-1/2 top-1/2 z-50 flex max-h-[90vh] max-w-[95vw] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-[14px] bg-cb-surface shadow-cb-lg outline-none",
          widthClass,
          className
        )}
        {...props}
      >
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

export function DialogHeader({
  className,
  children,
}: {
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        "flex items-center justify-between gap-2.5 border-b border-cb-border bg-cb-surface px-[18px] py-3.5",
        className
      )}
    >
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2.5">
        {children}
      </div>
      <DialogPrimitive.Close
        className="rounded-md p-1 text-cb-text-3 transition hover:bg-cb-surface-2 hover:text-cb-text"
        aria-label="关闭弹窗"
      >
        <X className="h-4 w-4" />
      </DialogPrimitive.Close>
    </div>
  );
}
export const DialogTitle = DialogPrimitive.Title;
