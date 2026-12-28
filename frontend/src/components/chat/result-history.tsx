"use client";
import { useRef, useState } from "react";
import { api, getSessionSignal } from "@/lib/api";
import type { ChatMessageItem, ChartSpec } from "@/types/contracts";
import { ChartRenderer } from "@/components/shared/chart-renderer";

export function ResultHistory({ sessionId }: { sessionId: string }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [items, setItems] = useState<ChatMessageItem[]>([]);
  const [status, setStatus] = useState("");
  async function open() {
    const signal = getSessionSignal();
    setItems([]);
    setStatus("正在读取会话…");
    ref.current?.showModal();
    try {
      const messages = await api.getChatMessages(sessionId, signal);
      if (signal.aborted) return;
      setItems(messages);
      setStatus(messages.length ? "" : "暂无历史消息");
    } catch {
      setStatus("当前无法读取历史消息。");
    }
  }
  return (
    <>
      <button onClick={open} className="text-xs text-blue-700">
        回放本次会话
      </button>
      <dialog
        aria-label="会话回放"
        ref={ref}
        className="m-auto max-h-[85vh] w-[min(900px,94vw)] overflow-auto rounded-xl p-6 text-sm shadow-xl backdrop:bg-slate-900/30"
      >
        <header className="mb-4 flex justify-between">
          <b>会话回放</b>
          <button onClick={() => ref.current?.close()}>关闭</button>
        </header>
        {status}
        {items.map((m) => {
          const { columns, rows, chart_spec, truncated } = m.metadata_json;
          return (
            <section key={m.id} className="mb-5 border-b pb-4">
              <p className={m.role === "user" ? "font-bold" : "text-slate-600"}>
                {m.content}
              </p>
              {Array.isArray(columns) &&
                columns.every((x) => typeof x === "string") &&
                Array.isArray(rows) &&
                rows.every(Array.isArray) && (
                  <ChartRenderer
                    data={{
                      columns,
                      rows,
                      chart_spec: chart_spec as ChartSpec | null,
                      truncated: !!truncated,
                    }}
                  />
                )}
            </section>
          );
        })}
      </dialog>
    </>
  );
}
