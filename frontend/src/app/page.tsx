import * as React from "react";
import { ChatWorkbench } from "@/components/chat/chat-workbench";

export default function HomePage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex flex-1 items-center justify-center text-[13px] text-cb-text-3">
          正在加载智能问数工作台...
        </div>
      }
    >
      <ChatWorkbench />
    </React.Suspense>
  );
}
