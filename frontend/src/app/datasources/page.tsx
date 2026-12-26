"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Loader2,
  Lock,
  Plus,
  Shield,
  XCircle,
  Zap,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import {
  api,
  getSessionEpoch,
  isAbortError,
  isEndpointUnavailable,
  USE_MOCK,
} from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import { cn } from "@/lib/utils";
import type {
  DatasourceCategory,
  DatasourceItem,
  DatasourceTestResult,
} from "@/types/contracts";

const DEFAULT_PORTS: Record<string, string> = {
  PostgreSQL: "5432",
  MySQL: "3306",
  ClickHouse: "8123",
  StarRocks: "9030",
};

export default function DatasourcesPage() {
  const router = useRouter();
  const { user, canViewDevTrace, datasources, setDatasources, toast } =
    useApp();
  const actionAbortRef = React.useRef<AbortController | null>(null);
  const [catFilter, setCatFilter] = React.useState<"all" | DatasourceCategory>(
    "all"
  );
  const [drawerOpen, setDrawerOpen] = React.useState(false);

  // LIVE fetch state
  const [loading, setLoading] = React.useState(!USE_MOCK);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const [backendUnavailable, setBackendUnavailable] = React.useState(false);

  // New datasource form
  const [dsType, setDsType] = React.useState("PostgreSQL");
  const [dsName, setDsName] = React.useState(
    USE_MOCK ? "华东供应链分析库（只读）" : ""
  );
  const [dsHost, setDsHost] = React.useState(USE_MOCK ? "10.24.8.112" : "");
  const [dsPort, setDsPort] = React.useState("5432");
  const [dsDb, setDsDb] = React.useState(USE_MOCK ? "dw_supply_chain" : "");
  const [dsUser, setDsUser] = React.useState(USE_MOCK ? "bi_ro_reader" : "");
  const [dsPassword, setDsPassword] = React.useState("");
  const [allowUnmodeled, setAllowUnmodeled] = React.useState(true);
  const [updatingId, setUpdatingId] = React.useState<string | null>(null);
  const [testing, setTesting] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [testResult, setTestResult] =
    React.useState<DatasourceTestResult | null>(null);
  const [verifiedFingerprint, setVerifiedFingerprint] = React.useState<
    string | null
  >(null);

  const formFingerprint = React.useMemo(
    () =>
      JSON.stringify([
        dsType,
        dsName.trim(),
        dsHost.trim(),
        dsPort.trim(),
        dsDb.trim(),
        dsUser.trim(),
        dsPassword,
      ]),
    [dsDb, dsHost, dsName, dsPassword, dsPort, dsType, dsUser]
  );

  // Strictly require BOTH ok === true AND is_read_only_verified === true for current config
  const isCurrentConfigVerified =
    testResult?.ok === true &&
    testResult?.is_read_only_verified === true &&
    verifiedFingerprint === formFingerprint;

  // Clear stale datasources and abort in-flight actions whenever account identity changes or unmounts
  React.useEffect(() => {
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;
    const reqEpoch = getSessionEpoch();

    setTestResult(null);
    setVerifiedFingerprint(null);
    setFormError(null);
    setTesting(false);
    setUpdatingId(null);
    setSaving(false);
    setDrawerOpen(false);
    if (USE_MOCK) {
      return () => {
        controller.abort();
      };
    }
    let cancelled = false;
    setDatasources([]);
    setLoading(true);
    setLoadError(null);
    setBackendUnavailable(false);
    api
      .getDatasources(controller.signal)
      .then((list) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setDatasources(list);
      })
      .catch((err) => {
        if (
          cancelled ||
          reqEpoch !== getSessionEpoch() ||
          isAbortError(err)
        ) {
          return;
        }
        // Ensure zero residual datasources from any previous account on 403/error
        setDatasources([]);
        if (isEndpointUnavailable(err)) {
          setBackendUnavailable(true);
        }
        setLoadError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载数据源列表失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [canViewDevTrace, setDatasources, user?.id]);

  const invalidateVerification = () => {
    setTestResult(null);
    setVerifiedFingerprint(null);
  };

  const filtered = React.useMemo(() => {
    if (catFilter === "all") return datasources;
    return datasources.filter((d) => d.cat === catFilter);
  }, [catFilter, datasources]);

  const onlineCount = datasources.filter((d) => d.phase === "一期").length;

  const buildPayload = () => ({
    name: dsName.trim(),
    engine: dsType,
    host: dsHost.trim(),
    port: Number(dsPort) || 5432,
    database: dsDb.trim(),
    username: dsUser.trim(),
    password: dsPassword,
    allow_unmodeled_query: allowUnmodeled,
  });

  const handleTest = async () => {
    if (!dsHost.trim() || !dsDb.trim() || !dsUser.trim()) {
      setFormError("请先填写内网主机、数据库和只读用户名后再测试连接");
      return;
    }
    const reqEpoch = getSessionEpoch();
    const signal = actionAbortRef.current?.signal;
    const testedFingerprint = formFingerprint;
    setTesting(true);
    setTestResult(null);
    setVerifiedFingerprint(null);
    setFormError(null);
    try {
      const res = await api.testDatasourceConnection(buildPayload(), signal);
      if (reqEpoch !== getSessionEpoch() || signal?.aborted) return;
      setTestResult(res);
      if (res.ok === true && res.is_read_only_verified === true) {
        setVerifiedFingerprint(testedFingerprint);
      } else {
        setVerifiedFingerprint(null);
      }
    } catch (err) {
      if (
        reqEpoch !== getSessionEpoch() ||
        signal?.aborted ||
        isAbortError(err)
      ) {
        return;
      }
      setTestResult(null);
      setVerifiedFingerprint(null);
      setFormError(
        isEndpointUnavailable(err)
          ? "后端数据源连通测试端点 (/api/v1/datasources/test) 尚未就绪"
          : formatSafeErrorForUser(err, canViewDevTrace, "测试连接失败")
      );
    } finally {
      if (reqEpoch === getSessionEpoch() && !signal?.aborted) {
        setTesting(false);
      }
    }
  };

  const handleSave = async () => {
    if (!dsName.trim() || !dsHost.trim() || !dsDb.trim() || !dsUser.trim()) {
      setFormError("请完整填写数据源名称、内网主机、数据库和只读用户名");
      return;
    }
    if (!isCurrentConfigVerified) {
      setFormError(
        "当前配置尚未通过只读权限校验：请先点击「测试连接与只读权限」并确保连接成功且只读已验证"
      );
      return;
    }
    const reqEpoch = getSessionEpoch();
    const signal = actionAbortRef.current?.signal;
    setSaving(true);
    setFormError(null);
    try {
      const saved = await api.createDatasource(buildPayload(), signal);
      if (reqEpoch !== getSessionEpoch() || signal?.aborted) return;
      setDatasources((prev) => [saved, ...prev]);
      setDrawerOpen(false);
      invalidateVerification();
      setDsPassword("");
      toast(`已加密保存数据源「${saved.name}」`);
    } catch (err) {
      if (
        reqEpoch !== getSessionEpoch() ||
        signal?.aborted ||
        isAbortError(err)
      ) {
        return;
      }
      // NEVER fake save success in local state on backend failure
      setFormError(
        isEndpointUnavailable(err)
          ? "后端数据源保存端点 (/api/v1/datasources) 尚未就绪，未写入本地状态"
          : formatSafeErrorForUser(err, canViewDevTrace, "保存数据源失败")
      );
    } finally {
      if (reqEpoch === getSessionEpoch() && !signal?.aborted) {
        setSaving(false);
      }
    }
  };

  const updateAccess = async (ds: DatasourceItem, allowed: boolean) => {
    const epoch = getSessionEpoch();
    const signal = actionAbortRef.current?.signal;
    setUpdatingId(ds.id);
    try {
      const saved = await api.setUnmodeledQuery(ds, allowed, signal);
      if (epoch !== getSessionEpoch() || signal?.aborted) return;
      setDatasources((items) => items.map((item) => item.id === ds.id ? saved : item));
      toast(`已更新「${ds.name}」的问数权限`);
    } catch (error) {
      if (epoch === getSessionEpoch() && !signal?.aborted && !isAbortError(error)) {
        toast(formatSafeErrorForUser(error, canViewDevTrace, "更新问数权限失败"));
      }
    } finally {
      if (epoch === getSessionEpoch() && !signal?.aborted) setUpdatingId(null);
    }
  };

  const handleProbeExisting = async (id: string, name: string) => {
    const reqEpoch = getSessionEpoch();
    const signal = actionAbortRef.current?.signal;
    try {
      const res = await api.testExistingDatasource(id, signal);
      if (reqEpoch !== getSessionEpoch() || signal?.aborted) return;
      if (res.ok !== true) {
        toast(
          canViewDevTrace && res.error_message
            ? `${name} 连接失败：${res.error_message}`
            : `${name} 连接失败，请核查连接配置或联系管理员。`
        );
      } else if (res.is_read_only_verified !== true) {
        toast(
          `${name} 已连接（${res.latency_ms}ms），但只读权限未验证，请联系管理员核查`
        );
      } else {
        toast(`${name} 只读校验通过（${res.latency_ms}ms）`);
      }
    } catch (err) {
      if (
        reqEpoch !== getSessionEpoch() ||
        signal?.aborted ||
        isAbortError(err)
      ) {
        return;
      }
      toast(
        isEndpointUnavailable(err)
          ? "后端数据源测活端点尚未就绪"
          : formatSafeErrorForUser(err, canViewDevTrace, "测活失败")
      );
    }
  };

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px]">
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              数据源管理（统一 SPI 连接器）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              已连通的一期数据源支持一键进入「数据浏览」受控预览表结构与脱敏样本；凭据经 AES-256-GCM 加密托管。
            </p>
          </div>
          <div className="flex gap-2">
            <Button asChild variant="outline" size="sm">
              <Link href="/explorer">进入数据浏览 ↗</Link>
            </Button>
            <Button
              size="sm"
              disabled={!USE_MOCK && backendUnavailable}
              title={
                !USE_MOCK && backendUnavailable
                  ? "后端数据源管理端点尚未就绪"
                  : undefined
              }
              onClick={() => {
                setFormError(null);
                invalidateVerification();
                setAllowUnmodeled(true);
                setDrawerOpen(true);
              }}
            >
              <Plus className="h-3.5 w-3.5" />
              新建数据源
            </Button>
          </div>
        </div>

        {!USE_MOCK && backendUnavailable && (
          <div className="mb-4 flex items-start gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3.5 py-2.5 text-[12.5px] text-amber-950">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-amber" />
            <div>
              <strong>后端数据源 API 尚未就绪：</strong>当前 LIVE 模式下{" "}
              <code className="font-mono">/api/v1/datasources</code> 返回 404/501，已禁用伪造保存与模拟连通测试。
            </div>
          </div>
        )}

        {loadError && !backendUnavailable && (
          <div className="mb-4 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3.5 py-2.5 text-[12.5px] text-rose-900">
            加载数据源失败（已清空本地缓存以避免账号间串数据）：{loadError}
          </div>
        )}

        <div className="mb-4 grid grid-cols-2 gap-2.5 lg:grid-cols-4">
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">一期已接入引擎</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              {onlineCount}
            </div>
            <div className="mt-0.5 text-[11.5px] font-semibold text-cb-emerald">
              {USE_MOCK ? "● 演示数据" : onlineCount > 0 ? "● 实时连接" : "暂无接入"}
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">二期规划（异步作业）</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              {datasources.filter((d) => d.cat === "phase2").length}
            </div>
            <div className="mt-0.5 text-[11.5px] text-cb-text-3">
              Hive / MaxCompute / Snowflake
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">只读权限强校验</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              100%
            </div>
            <div className="mt-0.5 text-[11.5px] font-semibold text-cb-emerald">
              AST 拦截全部 DDL/DML
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">凭据加密合规</div>
            <div className="mt-1 font-mono text-[17px] font-bold text-cb-text">
              AES-256-GCM
            </div>
            <div className="mt-0.5 text-[11.5px] text-cb-indigo">
              前端零明文回显
            </div>
          </div>
        </div>

        <div className="mb-3.5 inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
          {[
            ["all", "全部数据源"],
            ["oltp", "一期 · 关系型 (PG/MySQL)"],
            ["olap", "一期 · 分析型 (CH/StarRocks)"],
            ["file", "一期 · Excel 托管"],
            ["phase2", "二期 · 数仓异步作业"],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setCatFilter(key as "all" | DatasourceCategory)}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                catFilter === key
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3 hover:text-cb-text"
              )}
            >
              {label}
            </button>
          ))}
        </div>

        {loading ? (
          <div className="flex items-center justify-center gap-2 py-16 text-[13px] text-cb-text-3">
            <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
            正在查询 /api/v1/datasources...
          </div>
        ) : filtered.length === 0 ? (
          <div className="rounded-[12px] border border-dashed border-cb-border-strong bg-cb-surface py-12 text-center text-[13px] text-cb-text-3">
            {backendUnavailable
              ? "后端数据源管理端点尚未落地，暂无可展示记录"
              : loadError
              ? "当前账号无法获取数据源列表，未展示任何缓存记录"
              : "暂无匹配的数据源"}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
            {filtered.map((ds) => {
              const isPhase2 = ds.cat === "phase2";
              return (
                <div
                  key={ds.id}
                  className={cn(
                    "flex flex-col gap-2.5 rounded-[12px] border p-4 transition hover:shadow-cb-sm",
                    isPhase2
                      ? "border-dashed border-cb-border-strong bg-[#FAFBFD]"
                      : "border-cb-border bg-cb-surface hover:border-cb-border-strong"
                  )}
                >
                  <div className="flex items-start justify-between gap-2.5">
                    <div className="flex min-w-0 items-start gap-2.5">
                      <span
                        className="grid h-9 w-9 shrink-0 place-items-center rounded-[9px] text-[12px] font-bold"
                        style={{ backgroundColor: ds.bg, color: ds.color }}
                      >
                        {ds.abbr}
                      </span>
                      <div className="min-w-0">
                        <div className="truncate text-[14px] font-semibold text-cb-text">
                          {ds.name}
                        </div>
                        <div className="truncate font-mono text-[11.5px] text-cb-text-3">
                          {ds.engine} · {ds.host}
                        </div>
                      </div>
                    </div>
                    <TrustBadge variant={isPhase2 ? "slate" : "emerald"}>
                      {ds.status}
                    </TrustBadge>
                  </div>

                  <div className="text-[12.5px] text-cb-text-2">{ds.note}</div>
                  {!isPhase2 && ds.cat !== "file" && (
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <label className="inline-flex items-center gap-2 text-cb-text-2">
                        <input
                          type="checkbox"
                          checked={ds.allow_unmodeled_query ?? true}
                          disabled={updatingId !== null || (!USE_MOCK && !user?.roles.includes("admin"))}
                          onChange={(event) => void updateAccess(ds, event.target.checked)}
                        />
                        允许无语义层单表冷启动问数
                      </label>
                      {!USE_MOCK && user?.roles.some((role) => ["admin", "analyst"].includes(role)) && (
                        <Link className="text-cb-primary hover:underline" href={`/?datasource_id=${encodeURIComponent(ds.id)}`}>
                          去问数 →
                        </Link>
                      )}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 text-[11.5px] text-cb-text-3">
                    <span className="tabular">
                      {ds.phase} · 延迟：{ds.latency}
                    </span>
                    {!isPhase2 ? (
                      <div className="flex items-center gap-1.5">
                        <Button
                          variant="ghost"
                          size="xs"
                          onClick={() => handleProbeExisting(ds.id, ds.name)}
                        >
                          <Zap className="h-3 w-3" />
                          测活
                        </Button>
                        <Button
                          variant="outline"
                          size="xs"
                          onClick={() =>
                            router.push(
                              `/explorer?datasourceId=${encodeURIComponent(ds.id)}${ds.defaultTable ? `&table=${encodeURIComponent(ds.defaultTable)}` : ""}`
                            )
                          }
                        >
                          浏览数据
                          <ExternalLink className="h-3 w-3" />
                        </Button>
                      </div>
                    ) : (
                      <TrustBadge variant="slate">规划中</TrustBadge>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* New Datasource Drawer */}
      <Sheet
        open={drawerOpen}
        onOpenChange={(open) => {
          setDrawerOpen(open);
          if (!open) {
            setFormError(null);
            invalidateVerification();
          }
        }}
      >
        <SheetContent widthClass="w-[460px]" aria-describedby={undefined}>
          <SheetHeader>
            <SheetTitle className="text-[15px] font-semibold text-cb-text">
              新建数据源连接（一期 SPI）
            </SheetTitle>
          </SheetHeader>

          <div className="flex-1 overflow-y-auto bg-cb-surface px-[18px] py-4">
            <div className="mb-2.5 flex items-start gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3 py-2 text-[12px] text-amber-900">
              <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cb-amber" />
              <div>
                <strong>只读账号强提醒：</strong>请配置仅含{" "}
                <code className="font-mono">SELECT</code> 权限的只读账号；保存前必须通过当前配置的连接与只读权限校验。
              </div>
            </div>
            <div className="mb-4 flex items-start gap-2 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3 py-2 text-[12px] text-indigo-950">
              <Shield className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cb-indigo" />
              <div>
                <strong>AES-256-GCM 加密托管：</strong>密码加密入库，保存后前端永不回显明文。
              </div>
            </div>

            <div className="flex flex-col gap-3 text-[13px]">
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  引擎类型
                </label>
                <select
                  value={dsType}
                  onChange={(e) => {
                    const next = e.target.value;
                    setDsType(next);
                    setDsPort(DEFAULT_PORTS[next] ?? "5432");
                    invalidateVerification();
                  }}
                  className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none focus:border-cb-primary"
                >
                  <option value="PostgreSQL">PostgreSQL 14/16（一期）</option>
                  <option value="MySQL">MySQL 8.0（一期）</option>
                  <option value="ClickHouse">ClickHouse（一期）</option>
                  <option value="StarRocks">StarRocks / Doris（一期）</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  连接名称
                </label>
                <input
                  value={dsName}
                  onChange={(e) => {
                    setDsName(e.target.value);
                    invalidateVerification();
                  }}
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    内网主机
                  </label>
                  <input
                    value={dsHost}
                    onChange={(e) => {
                      setDsHost(e.target.value);
                      invalidateVerification();
                    }}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    端口
                  </label>
                  <input
                    value={dsPort}
                    onChange={(e) => {
                      setDsPort(e.target.value);
                      invalidateVerification();
                    }}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    数据库
                  </label>
                  <input
                    value={dsDb}
                    onChange={(e) => {
                      setDsDb(e.target.value);
                      invalidateVerification();
                    }}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    只读用户名
                  </label>
                  <input
                    value={dsUser}
                    onChange={(e) => {
                      setDsUser(e.target.value);
                      invalidateVerification();
                    }}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  密码（加密托管）
                </label>
                <input
                  type="password"
                  value={dsPassword}
                  onChange={(e) => {
                    setDsPassword(e.target.value);
                    invalidateVerification();
                  }}
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>

              <label className="flex items-center gap-2 text-[12.5px] text-cb-text-2">
                <input
                  type="checkbox"
                  checked={allowUnmodeled}
                  onChange={(event) => setAllowUnmodeled(event.target.checked)}
                />
                允许无语义层单表冷启动问数
              </label>

              {formError && (
                <div className="flex items-start gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-rose-900">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
                  <span>{formError}</span>
                </div>
              )}

              {/* Strict 3-state connection & read-only verification display */}
              {testResult && testResult.ok !== true && (
                <div className="flex items-start gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-rose-900">
                  <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
                  <div>
                    <strong>连接失败：</strong>
                    {canViewDevTrace && testResult.error_message
                      ? testResult.error_message
                      : "目标数据源无法连接或认证未通过（已阻止保存）。"}
                  </div>
                </div>
              )}

              {testResult &&
                testResult.ok === true &&
                testResult.is_read_only_verified !== true && (
                  <div className="flex items-start gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3 py-2 text-[12px] text-amber-950">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-amber" />
                    <div>
                      <strong>已连接但只读未验证：</strong>
                      {testResult.server_version
                        ? `${testResult.server_version} · `
                        : ""}
                      延迟{" "}
                      <span className="tabular font-semibold">
                        {testResult.latency_ms}ms
                      </span>{" "}
                      。后端未确认该账号为只读权限，已禁止保存。
                    </div>
                  </div>
                )}

              {isCurrentConfigVerified && testResult && (
                <div className="flex items-start gap-2 rounded-lg border border-cb-emerald-border bg-cb-emerald-bg px-3 py-2 text-[12px] text-emerald-950">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-cb-emerald" />
                  <div>
                    <strong>只读校验通过：</strong>
                    {testResult.server_version
                      ? `${testResult.server_version} · `
                      : ""}
                    延迟{" "}
                    <span className="tabular font-semibold">
                      {testResult.latency_ms}ms
                    </span>{" "}
                    · 已确认只读权限，可加密保存。
                  </div>
                </div>
              )}
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
            <Button
              variant="outline"
              disabled={testing || saving}
              onClick={handleTest}
            >
              {testing ? "检测中..." : "测试连接与只读权限"}
            </Button>
            <Button
              disabled={saving || testing || !isCurrentConfigVerified}
              title={
                !isCurrentConfigVerified
                  ? "请先测试当前配置并通过只读权限校验后再保存"
                  : undefined
              }
              onClick={handleSave}
            >
              {saving ? "保存中..." : "加密并保存"}
            </Button>
          </div>
        </SheetContent>
      </Sheet>
    </div>
  );
}
