import * as React from "react";
import { SemanticLayer } from "@/components/semantic/semantic-layer";

export default function SemanticPage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex flex-1 items-center justify-center text-[13px] text-cb-text-3">
          正在加载语义层管理...
        </div>
      }
    >
      <SemanticLayer />
    </React.Suspense>
  );
}
