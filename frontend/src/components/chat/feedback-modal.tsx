"use client";

import * as React from "react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog-sheet";
import { Button } from "@/components/ui/button";
import { useApp } from "@/components/providers/app-provider";
import { cn } from "@/lib/utils";

const FEEDBACK_TAGS = [
  "口径有误",
  "字段理解错",
  "图表不合适",
  "数据权限疑问",
  "行数截断影响判断",
];

export function FeedbackModal({
  open,
  onOpenChange,
  queryText,
  traceId,
  onSubmitted,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  queryText: string;
  traceId: string;
  onSubmitted: () => void;
}) {
  const { user, addFeedback, toast } = useApp();
  const [selectedTags, setSelectedTags] = React.useState<string[]>(["口径有误"]);
  const [comment, setComment] = React.useState("");

  const toggleTag = (tag: string) => {
    setSelectedTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag]
    );
  };

  const handleSubmit = () => {
    addFeedback({
      user: user?.display_name ?? "未知用户",
      query: queryText,
      tags: selectedTags.length > 0 ? selectedTags : ["其他问题"],
      note: comment.trim() || "用户提交点踩反馈，待语义层团队复核。",
      traceId,
    });
    setComment("");
    onSubmitted();
    onOpenChange(false);
    toast("已提交点踩反馈并同步至「评测看板」与对应链路");
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent widthClass="w-[460px]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="text-[15px] font-semibold text-cb-text">
            提交问数点踩反馈
          </DialogTitle>
        </DialogHeader>
        <div className="bg-cb-surface px-[18px] py-4">
          <div className="mb-3 text-[12.5px] text-cb-text-3">
            反馈将自动绑定{" "}
            <code className="rounded bg-cb-surface-2 px-1 font-mono text-[11.5px] text-cb-indigo">
              {traceId}
            </code>{" "}
            并同步至「评测看板」与「链路追踪」。
          </div>
          <div className="mb-2 text-[12.5px] font-semibold text-cb-text-2">
            问题原因（可多选）
          </div>
          <div className="mb-3.5 flex flex-wrap gap-2">
            {FEEDBACK_TAGS.map((tag) => {
              const active = selectedTags.includes(tag);
              return (
                <button
                  key={tag}
                  type="button"
                  onClick={() => toggleTag(tag)}
                  className={cn(
                    "rounded-[7px] border px-2.5 py-1 text-[12.5px] transition",
                    active
                      ? "border-cb-rose-border bg-cb-rose-bg font-semibold text-cb-rose"
                      : "border-cb-border-strong bg-cb-surface text-cb-text-2 hover:bg-cb-surface-2"
                  )}
                >
                  {tag}
                </button>
              );
            })}
          </div>
          <label className="mb-1.5 block text-[12.5px] font-semibold text-cb-text-2">
            补充说明
          </label>
          <textarea
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            rows={3}
            placeholder="描述您期望的口径或展示方式..."
            className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-2 text-[13px] outline-none focus:border-cb-primary focus:ring-2 focus:ring-cb-primary/10"
          />
        </div>
        <div className="flex items-center justify-end gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button onClick={handleSubmit}>提交反馈</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
