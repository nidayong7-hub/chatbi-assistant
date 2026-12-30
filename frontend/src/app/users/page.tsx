import { Suspense } from "react";
import { AccessConsole } from "@/components/access/console";

export default function UsersPage() {
  return (
    <Suspense fallback={<div className="p-8">正在加载用户与权限…</div>}>
      <AccessConsole />
    </Suspense>
  );
}
