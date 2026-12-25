"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft } from "lucide-react";
import { api, USE_MOCK } from "@/lib/api";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";

export default function LoginPage() {
  const router = useRouter();
  const { setUser, setAuthStatus, toast } = useApp();
  const [username, setUsername] = React.useState(
    USE_MOCK ? "wangming@company.internal" : ""
  );
  const [password, setPassword] = React.useState(USE_MOCK ? "demo-password" : "");
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const handleLogin = async (providerLabel?: string) => {
    if (!username.trim() || !password) {
      setError("请输入用户名/企业邮箱和密码");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.login({ username: username.trim(), password });
      setUser(res.user);
      setAuthStatus("authenticated");
      toast(
        providerLabel
          ? `已通过「${providerLabel}」登录：${res.user.display_name}`
          : `欢迎回来，${res.user.display_name}`
      );
      router.push("/");
    } catch (err) {
      setAuthStatus("unauthenticated");
      setError(
        err instanceof Error ? err.message : "登录失败，请检查账号密码或后端连接"
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-cb-bg">
      <div className="flex items-center justify-between gap-2 bg-slate-900 px-5 py-2 text-[12.5px] text-slate-100">
        <span>
          {USE_MOCK
            ? "当前处于演示模式（支持企业账号与 OIDC / 企微 / 飞书 SSO 交互）"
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
              <div className="text-[13px] font-semibold">Langfuse 全链路追踪</div>
              <div className="mt-1 text-[12px] text-slate-400">
                DLP 脱敏 / SQL 改写 / 自修复全透明
              </div>
            </div>
          </div>
        </div>

        {/* Right Login Form */}
        <div className="grid place-items-center bg-cb-bg p-8">
          <div className="w-full max-w-[400px] rounded-2xl border border-cb-border bg-cb-surface p-7 shadow-cb-sm">
            <h2 className="text-[20px] font-bold text-cb-text">
              登录智问 BI 工作台
            </h2>
            <p className="mb-4 mt-1 text-[12.5px] text-cb-text-3">
              请使用企业统一身份认证或域账号登录
            </p>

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
