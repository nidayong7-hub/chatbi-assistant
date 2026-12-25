"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, Shield, Terminal } from "lucide-react";
import {
  api,
  getSessionEpoch,
  isAbortError,
  USE_MOCK,
} from "@/lib/api";
import { DEMO_DEV_USER, DEMO_USER } from "@/lib/mock-data";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";

export default function LoginPage() {
  const router = useRouter();
  const { switchUser, toast } = useApp();
  const [username, setUsername] = React.useState(
    USE_MOCK ? "wangming@company.internal" : ""
  );
  const [password, setPassword] = React.useState(USE_MOCK ? "demo-password" : "");
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const mountedRef = React.useRef(true);
  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleLogin = async (providerLabel?: string, overrideUsername?: string) => {
    const targetUser = (overrideUsername ?? username).trim();
    if (!targetUser || !password) {
      setError("请输入用户名/企业邮箱和密码");
      return;
    }
    setLoading(true);
    setError(null);
    let loginEpoch = getSessionEpoch();
    try {
      const loginPromise = api.login({ username: targetUser, password });
      // api.login synchronously advances sessionEpoch before awaiting fetch
      loginEpoch = getSessionEpoch();
      const res = await loginPromise;
      if (!mountedRef.current || loginEpoch !== getSessionEpoch()) return;
      switchUser(res.user, { preserveEpoch: true });
      toast(
        providerLabel
          ? `已通过「${providerLabel}」登录：${res.user.display_name}`
          : `欢迎回来，${res.user.display_name}`
      );
      router.push("/");
    } catch (err) {
      if (
        !mountedRef.current ||
        loginEpoch !== getSessionEpoch() ||
        isAbortError(err)
      ) {
        return;
      }
      switchUser(null, { preserveEpoch: true });
      setError(
        err instanceof Error ? err.message : "登录失败，请检查账号密码或后端连接"
      );
    } finally {
      if (mountedRef.current && loginEpoch === getSessionEpoch()) {
        setLoading(false);
      }
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-cb-bg">
      <div className="flex items-center justify-between gap-2 bg-slate-900 px-5 py-2 text-[12.5px] text-slate-100">
        <span>
          {USE_MOCK
            ? "当前处于演示模式（支持切换业务分析师 / 平台研发角色验证权限边界）"
            : "已连接后端鉴权服务 /api/v1/auth/login（HttpOnly Refresh Cookie 会话）"}
        </span>
        {USE_MOCK && (
          <Button asChild size="xs" className="bg-blue-600 hover:bg-blue-500">
            <Link href="/">
              <ArrowLeft className="h-3.5 w-3.5" />
              返回问数工作台
            </Link>
          </Button>
        )}
      </div>

      <div className="grid flex-1 grid-cols-1 lg:grid-cols-[1.05fr_0.95fr]">
        {/* Left Brand Panel */}
        <div className="hidden flex-col justify-between bg-gradient-to-br from-slate-900 via-slate-800 to-blue-900 p-12 text-slate-50 lg:flex">
          <div>
            <div className="flex items-center gap-2.5 text-[18px] font-bold">
              <span className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-blue-800 to-blue-500 text-white shadow">
                <svg
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.2"
                >
                  <path d="M3 3v18h18" />
                  <path d="M7 15l4-4 3 3 5-6" />
                </svg>
              </span>
              智问 BI · 企业内部智能问数工作台
            </div>

            <h1 className="mt-10 text-[28px] font-bold leading-[1.35]">
              可验证、可溯源、零出网的
              <br />
              企业级自然语言 BI 引擎
            </h1>
            <p className="mt-3.5 max-w-[440px] text-[14px] leading-[1.7] text-slate-300">
              轻量语义层 + sqlglot AST 权限网关 + Langfuse 风格全链路执行可观测，确保每一次问数口径清晰、权限受控、明细不离内网。
            </p>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-[10px] border border-white/10 bg-white/5 p-3.5">
              <div className="text-[13px] font-semibold">AST 行/列级权限</div>
              <div className="mt-1 text-[12px] text-slate-400">
                自动绑定组织架构 RLS/CLS
              </div>
            </div>
            <div className="rounded-[10px] border border-white/10 bg-white/5 p-3.5">
              <div className="text-[13px] font-semibold">角色隔离全链路追踪</div>
              <div className="mt-1 text-[12px] text-slate-400">
                仅研发/管理员可检视调试载荷
              </div>
            </div>
          </div>
        </div>

        {/* Right Login Form */}
        <div className="grid place-items-center bg-cb-bg p-8">
          <div className="w-full max-w-[420px] rounded-2xl border border-cb-border bg-cb-surface p-7 shadow-cb-sm">
            <h2 className="text-[20px] font-bold text-cb-text">
              登录智问 BI 工作台
            </h2>
            <p className="mb-4 mt-1 text-[12.5px] text-cb-text-3">
              请使用企业统一身份认证或域账号登录
            </p>

            {USE_MOCK && (
              <div className="mb-4 rounded-xl border border-cb-border bg-cb-bg p-3">
                <div className="mb-2 text-[11.5px] font-semibold text-cb-text-2">
                  演示模式角色快速切换（验证 Trace 权限边界）
                </div>
                <div className="flex flex-col gap-1.5">
                  <button
                    type="button"
                    disabled={loading}
                    onClick={() =>
                      handleLogin("业务分析师演示身份", DEMO_USER.email)
                    }
                    className="flex w-full items-center gap-2 rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-left text-[12px] hover:border-cb-primary hover:bg-cb-primary-soft"
                  >
                    <Shield className="h-4 w-4 shrink-0 text-cb-primary" />
                    <div>
                      <div className="font-semibold text-cb-text">
                        {DEMO_USER.display_name} · 华东大区经理 / 分析师
                      </div>
                      <div className="text-[11px] text-cb-text-3">
                        仅业务脱敏摘要（禁止进入 Langfuse 研发视图）
                      </div>
                    </div>
                  </button>
                  <button
                    type="button"
                    disabled={loading}
                    onClick={() =>
                      handleLogin("平台研发演示身份", DEMO_DEV_USER.email)
                    }
                    className="flex w-full items-center gap-2 rounded-lg border border-purple-200 bg-purple-50/70 px-3 py-2 text-left text-[12px] hover:border-purple-400 hover:bg-purple-50"
                  >
                    <Terminal className="h-4 w-4 shrink-0 text-purple-700" />
                    <div>
                      <div className="font-semibold text-purple-950">
                        {DEMO_DEV_USER.display_name} · 平台研发 / 管理员
                      </div>
                      <div className="text-[11px] text-purple-700">
                        含 Langfuse 嵌套 Span 树、Prompt 与 SQL Diff 权限
                      </div>
                    </div>
                  </button>
                </div>
              </div>
            )}

            <div className="flex flex-col gap-2">
              <button
                type="button"
                disabled={loading || !USE_MOCK}
                title={USE_MOCK ? undefined : "SSO 端点尚未在后端启用"}
                onClick={() => USE_MOCK && handleLogin("企业微信 SSO")}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[13px] font-medium hover:border-cb-primary hover:bg-cb-surface-2 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <span className="grid h-[18px] w-[18px] place-items-center rounded bg-[#07C160] text-[11px] font-bold text-white">
                  微
                </span>
                {USE_MOCK ? "企业微信 SSO 一键登录" : "企业微信 SSO（待后端接入）"}
              </button>
              <button
                type="button"
                disabled={loading || !USE_MOCK}
                title={USE_MOCK ? undefined : "SSO 端点尚未在后端启用"}
                onClick={() => USE_MOCK && handleLogin("飞书 SSO")}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[13px] font-medium hover:border-cb-primary hover:bg-cb-surface-2 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <span className="grid h-[18px] w-[18px] place-items-center rounded bg-[#3370FF] text-[11px] font-bold text-white">
                  飞
                </span>
                {USE_MOCK ? "飞书 SSO 一键登录" : "飞书 SSO（待后端接入）"}
              </button>
              <button
                type="button"
                disabled={loading || !USE_MOCK}
                title={USE_MOCK ? undefined : "OIDC 端点尚未在后端启用"}
                onClick={() => USE_MOCK && handleLogin("OIDC 统一认证")}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[13px] font-medium hover:border-cb-primary hover:bg-cb-surface-2 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <span className="grid h-[18px] w-[18px] place-items-center rounded bg-slate-700 text-[10px] font-bold text-white">
                  ID
                </span>
                {USE_MOCK ? "企业 OIDC / LDAP 登录" : "OIDC / LDAP（待后端接入）"}
              </button>
            </div>

            <div className="my-4 flex items-center gap-2.5 text-[12px] text-cb-text-4">
              <div className="h-px flex-1 bg-cb-border" />
              <span>或企业账号</span>
              <div className="h-px flex-1 bg-cb-border" />
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                handleLogin();
              }}
              className="flex flex-col gap-3"
            >
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  企业邮箱 / 用户名
                </label>
                <input
                  value={username}
                  autoComplete="username"
                  placeholder="请输入用户名或企业邮箱"
                  onChange={(e) => setUsername(e.target.value)}
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-2 text-[13px] outline-none focus:border-cb-primary focus:ring-2 focus:ring-cb-primary/10"
                />
              </div>
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  密码
                </label>
                <input
                  type="password"
                  value={password}
                  autoComplete="current-password"
                  placeholder="请输入密码"
                  onChange={(e) => setPassword(e.target.value)}
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-2 text-[13px] outline-none focus:border-cb-primary focus:ring-2 focus:ring-cb-primary/10"
                />
              </div>
              {error && (
                <div className="rounded-md border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-cb-rose">
                  {error}
                </div>
              )}
              <Button
                type="submit"
                disabled={loading}
                className="mt-1 w-full py-2"
              >
                {loading ? "正在登录..." : "登录进入工作台"}
              </Button>
            </form>
          </div>
        </div>
      </div>
    </div>
  );
}
