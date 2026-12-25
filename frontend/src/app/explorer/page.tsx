import * as React from "react";
import { DataExplorer } from "@/components/explorer/data-explorer";

export default function ExplorerPage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex flex-1 items-center justify-center text-[13px] text-cb-text-3">
          正在加载数据浏览...
        </div>
      }
    >
      <DataExplorer />
    </React.Suspense>
  );
}
