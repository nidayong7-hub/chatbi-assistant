"use client";

import * as React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  advanceSessionEpoch,
  SESSION_EXPIRED,
  DELEGATION_REVOKED,
  api,
  getSessionEpoch,
  setAccessToken,
  setActiveTenantId,
  USE_MOCK,
} from "@/lib/api";
import { clearDelegation, readDelegation, saveDelegation } from "@/lib/delegation";
import {
  canAccessDevTrace,
  isSuperAdminUser,
  sanitizeTraceForBusinessView,
  sanitizeTraceMapForUser,
} from "@/lib/authz";
import {
  DEMO_USER,
  INITIAL_DATASOURCES,
  INITIAL_EVAL_FEEDBACKS,
  INITIAL_TRACES,
} from "@/lib/mock-data";
import {
  INITIAL_DIMENSIONS,
  INITIAL_GOLDEN_SQLS,
  INITIAL_METRICS,
  INITIAL_RULES,
} from "@/lib/mock-semantic-data";
import type {
  ActiveTenantContext,
  AgentTrace,
  BusinessRule,
  DatasourceItem,
  EvalFeedbackItem,
  GoldenSqlItem,
  LoginRequest,
  SemanticDimension,
  SemanticMetric,
  TenantItem,
  UserProfile,
} from "@/types/contracts";

export interface ToastItem {
  id: number;
  message: string;
}

export interface PopoverState {
  code: string;
  rect: { top: number; left: number; bottom: number; right: number };
}

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";
export type TraceViewMode = "biz" | "dev";

interface AppContextValue {
  user: UserProfile | null;
  setUser: React.Dispatch<React.SetStateAction<UserProfile | null>>;
  authStatus: AuthStatus;
  setAuthStatus: React.Dispatch<React.SetStateAction<AuthStatus>>;
  canViewDevTrace: boolean;
  activeTenant: ActiveTenantContext | null;
  managedTenants: TenantItem[];
  refreshManagedTenants: () => Promise<void>;
  refreshCurrentUser: () => Promise<UserProfile | null>;
  switchActiveTenant: (
    target: { id: string; code: string; name: string } | null
  ) => Promise<UserProfile | null>;
  resetUserScopedState: () => void;
  switchUser: (
    nextUser: UserProfile | null,
    opts?: { preserveEpoch?: boolean }
  ) => void;
  login: (payload: LoginRequest) => Promise<UserProfile | null>;
  logout: () => Promise<boolean>;

  datasources: DatasourceItem[];
  setDatasources: React.Dispatch<React.SetStateAction<DatasourceItem[]>>;
  traces: Record<string, AgentTrace>;
  upsertTrace: (trace: AgentTrace) => void;
  evalFeedbacks: EvalFeedbackItem[];
  addFeedback: (item: Omit<EvalFeedbackItem, "id" | "time" | "status">) => void;
  updateFeedbackStatus: (id: string, status: EvalFeedbackItem["status"]) => void;

  // Semantic layer shared live state
  metrics: SemanticMetric[];
  setMetrics: React.Dispatch<React.SetStateAction<SemanticMetric[]>>;
  dimensions: SemanticDimension[];
  setDimensions: React.Dispatch<React.SetStateAction<SemanticDimension[]>>;
  rules: BusinessRule[];
  setRules: React.Dispatch<React.SetStateAction<BusinessRule[]>>;
  goldenSqls: GoldenSqlItem[];
  setGoldenSqls: React.Dispatch<React.SetStateAction<GoldenSqlItem[]>>;
  getMetricByCode: (codeOrAlias: string) => SemanticMetric | null;

  // Global overlays
  traceDrawerId: string | null;
  traceDrawerInitialMode: TraceViewMode;
  openTraceDrawer: (traceId: string, mode?: TraceViewMode) => void;
  closeTraceDrawer: () => void;

  metricPopover: PopoverState | null;
  openMetricPopover: (el: HTMLElement, codeOrAlias: string) => void;
  closeMetricPopover: () => void;

  metricDrawerCode: string | null;
  openMetricDrawer: (codeOrAlias: string) => void;
  closeMetricDrawer: () => void;

  // Toast
  toast: (message: string) => void;
  copyText: (text: string, msg?: string) => void;
}

const AppContext = React.createContext<AppContextValue | null>(null);

export function useApp() {
  const ctx = React.useContext(AppContext);
  if (!ctx) throw new Error("useApp must be used inside AppProvider");
  return ctx;
}

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [queryClient] = React.useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 30_000, refetchOnWindowFocus: false },
        },
      })
  );

  // In LIVE mode NEVER initialize with demo user or demo data!
  // In Mock mode, traces are sanitized strictly by DEMO_USER's role (analyst -> NO dev fields in state!).
  const [user, setUser] = React.useState<UserProfile | null>(
    USE_MOCK ? DEMO_USER : null
  );
  const [authStatus, setAuthStatus] = React.useState<AuthStatus>(
    USE_MOCK ? "authenticated" : "loading"
  );
  const [delegatedTenant, setDelegatedTenant] =
    React.useState<ActiveTenantContext | null>(null);
  const [managedTenants, setManagedTenants] = React.useState<TenantItem[]>([]);

  const [datasources, setDatasources] = React.useState<DatasourceItem[]>(() =>
    USE_MOCK ? INITIAL_DATASOURCES : []
  );
  const [traces, setTraces] = React.useState<Record<string, AgentTrace>>(() =>
    USE_MOCK ? sanitizeTraceMapForUser(INITIAL_TRACES, DEMO_USER) : {}
  );
  const [evalFeedbacks, setEvalFeedbacks] = React.useState<EvalFeedbackItem[]>(
    () => (USE_MOCK ? INITIAL_EVAL_FEEDBACKS : [])
  );

  const [metrics, setMetrics] = React.useState<SemanticMetric[]>(() =>
    USE_MOCK ? INITIAL_METRICS : []
  );
  const [dimensions, setDimensions] = React.useState<SemanticDimension[]>(() =>
    USE_MOCK ? INITIAL_DIMENSIONS : []
  );
  const [rules, setRules] = React.useState<BusinessRule[]>(() =>
    USE_MOCK ? INITIAL_RULES : []
  );
  const [goldenSqls, setGoldenSqls] = React.useState<GoldenSqlItem[]>(() =>
    USE_MOCK ? INITIAL_GOLDEN_SQLS : []
  );

  const [traceDrawerId, setTraceDrawerId] = React.useState<string | null>(null);
  const [traceDrawerInitialMode, setTraceDrawerInitialMode] =
    React.useState<TraceViewMode>("biz");
  const [metricPopover, setMetricPopover] = React.useState<PopoverState | null>(
    null
  );
  const [metricDrawerCode, setMetricDrawerCode] = React.useState<string | null>(
    null
  );
  const [toasts, setToasts] = React.useState<ToastItem[]>([]);
  const toastSeq = React.useRef(1);
  const prevUserIdRef = React.useRef<string | null>(
    USE_MOCK ? DEMO_USER.id : null
  );
  // Only server-confirmed identities may preserve delegation across role refreshes.
  const confirmedTenantRef = React.useRef<{
    user: UserProfile | null;
    delegated: ActiveTenantContext | null;
  }>({ user: null, delegated: null });
  const switchSeqRef = React.useRef(0);
  const profileRefresh = React.useRef(new AbortController());
  const pendingSwitch = React.useRef<number | null>(null);
  const tenantListSeq = React.useRef(0);

  const canViewDevTrace = React.useMemo(() => canAccessDevTrace(user), [user]);

  const resetUserScopedState = React.useCallback(() => {
    setDatasources([]);
    setTraces({});
    setEvalFeedbacks([]);
    setMetrics([]);
    setDimensions([]);
    setRules([]);
    setGoldenSqls([]);
    setTraceDrawerId(null);
    setTraceDrawerInitialMode("biz");
    setMetricPopover(null);
    setMetricDrawerCode(null);
    queryClient.clear();
  }, [queryClient]);

  const switchUser = React.useCallback(
    (
      nextUser: UserProfile | null,
      opts?: { preserveEpoch?: boolean; preserveDelegation?: boolean }
    ) => {
      ++switchSeqRef.current;
      pendingSwitch.current = null;
      ++tenantListSeq.current;
      if (!opts?.preserveEpoch) {
        advanceSessionEpoch();
      }
      const keepDelegation = Boolean(
        opts?.preserveDelegation && nextUser && isSuperAdminUser(nextUser) &&
        confirmedTenantRef.current.user?.id === nextUser.id
      );
      if (!keepDelegation) {
        clearDelegation();
        setActiveTenantId(null);
        setDelegatedTenant(null);
        setManagedTenants([]);
        confirmedTenantRef.current = {
          user: nextUser,
          delegated: null,
        };
      } else {
        confirmedTenantRef.current = {
          user: nextUser,
          delegated: confirmedTenantRef.current.delegated,
        };
      }
      resetUserScopedState();
      if (!nextUser || prevUserIdRef.current !== nextUser.id) setToasts([]);
      prevUserIdRef.current = nextUser?.id ?? null;

      if (!nextUser) {
        setUser(null);
        setAuthStatus("unauthenticated");
        return;
      }

      setUser(nextUser);
      setAuthStatus("authenticated");

      if (USE_MOCK) {
        setDatasources(INITIAL_DATASOURCES);
        setTraces(sanitizeTraceMapForUser(INITIAL_TRACES, nextUser));
        setEvalFeedbacks(INITIAL_EVAL_FEEDBACKS);
        setMetrics(INITIAL_METRICS);
        setDimensions(INITIAL_DIMENSIONS);
        setRules(INITIAL_RULES);
        setGoldenSqls(INITIAL_GOLDEN_SQLS);
      }
    },
    [resetUserScopedState]
  );

  React.useEffect(() => {
    if (USE_MOCK) return;
    const expire = () => switchUser(null);
    const recoverHome = async () => {
      // Hide stale permissions immediately, then re-authenticate in home scope.
      switchUser(null);
      setAuthStatus("loading");
      const epoch = getSessionEpoch();
      try {
        const profile = await api.getMe();
        if (epoch === getSessionEpoch()) switchUser(profile);
      } catch {
        if (epoch === getSessionEpoch()) switchUser(null);
      }
    };
    window.addEventListener(SESSION_EXPIRED, expire);
    window.addEventListener(DELEGATION_REVOKED, recoverHome);
    return () => {
      window.removeEventListener(SESSION_EXPIRED, expire);
      window.removeEventListener(DELEGATION_REVOKED, recoverHome);
    };
  }, [switchUser]);

  // Refresh after a role change or revocation in another tab/device.
  // Ignore checks begun before a tenant switch and pause new ones until it settles.
  React.useEffect(() => {
    if (USE_MOCK || !user) return;
    const abort = new AbortController();
    async function check() {
      if (document.hidden || pendingSwitch.current !== null) return;
      const seq = switchSeqRef.current;
      const reqEpoch = getSessionEpoch();
      try {
        const signal = AbortSignal.any([abort.signal, profileRefresh.current.signal]);
        const profile = await api.getMe(signal);
        if (abort.signal.aborted || reqEpoch !== getSessionEpoch() || seq !== switchSeqRef.current) return;
        if (profile.id !== user?.id ||
            profile.access_revision !== user?.access_revision ||
            isSuperAdminUser(profile) !== isSuperAdminUser(user)) {
          switchUser(profile, { preserveDelegation: true });
        }
      } catch {
        // The API handles 401 and revoked delegation. Retry transient failures on the next check.
      }
    }
    const timer = window.setInterval(check, 30000);
    window.addEventListener("focus", check);
    return () => {
      abort.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
    };
  }, [user, switchUser]);
  // Guard against direct setUser() changes across different account IDs
  React.useEffect(() => {
    const nextId = user?.id ?? null;
    if (!USE_MOCK && (prevUserIdRef.current !== nextId ||
        (confirmedTenantRef.current.delegated && !isSuperAdminUser(user)))) {
      switchUser(user);
      return;
    }
    if (USE_MOCK && prevUserIdRef.current !== nextId) {
      prevUserIdRef.current = nextId;
      if (user) {
        setTraces(sanitizeTraceMapForUser(INITIAL_TRACES, user));
      } else {
        resetUserScopedState();
      }
    }
  }, [resetUserScopedState, switchUser, user]);

  // Atomic login owned by root AppProvider: even if /login unmounts mid-flight,
  // access token and user identity are ALWAYS committed together under the exact same sessionEpoch.
  const login = React.useCallback(
    async (payload: LoginRequest): Promise<UserProfile | null> => {
      const { response, epoch } = await api.login(payload);
      if (epoch !== getSessionEpoch()) {
        return null;
      }
      if (!setAccessToken(response.access_token, epoch)) {
        return null;
      }
      switchUser(response.user, { preserveEpoch: true });
      return response.user;
    },
    [switchUser]
  );

  // Restore server session in LIVE mode via POST /auth/refresh + GET /auth/me.
  // Token and user identity are committed atomically ONLY after BOTH succeed under the same sessionEpoch.
  React.useEffect(() => {
    if (USE_MOCK) return;
    let cancelled = false;
    const epoch = getSessionEpoch();
    const controller = new AbortController();
    (async () => {
      try {
        const refreshed = await api.refreshSession(epoch);
        if (cancelled || epoch !== getSessionEpoch()) return;
        const profile = await api.getMe(
          controller.signal,
          refreshed.response.access_token
        );
        if (cancelled || epoch !== getSessionEpoch()) return;
        const saved = readDelegation(profile);
        if (saved) {
          try {
            const delegated = await api.getMe(controller.signal, refreshed.response.access_token, saved.id);
            if (cancelled || epoch !== getSessionEpoch()) return;
            if (delegated.id === profile.id && isSuperAdminUser(delegated) &&
                delegated.acting_tenant_id === saved.id) {
              const tenant = {
                ...saved,
                name: delegated.acting_tenant_name ?? saved.name,
                code: delegated.acting_tenant_code ?? saved.code,
              };
              setAccessToken(refreshed.response.access_token, epoch);
              setActiveTenantId(tenant.id);
              setDelegatedTenant(tenant);
              confirmedTenantRef.current = { user: delegated, delegated: tenant };
              switchUser(delegated, { preserveEpoch: true, preserveDelegation: true });
              return;
            }
          } catch {
            if (cancelled || epoch !== getSessionEpoch()) return;
            // A removed or inaccessible tenant must not lock out the home account.
          }
        }
        if (setAccessToken(refreshed.response.access_token, epoch)) {
          switchUser(profile, { preserveEpoch: true });
        }
      } catch {
        if (cancelled || epoch !== getSessionEpoch()) return;
        setAccessToken(null, epoch);
        switchUser(null, { preserveEpoch: true });
      }
    })();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [switchUser]);

  const logout = React.useCallback(async (): Promise<boolean> => {
    const logoutEpoch = advanceSessionEpoch();
    setAccessToken(null, logoutEpoch);
    switchUser(null, { preserveEpoch: true });
    try {
      await api.logoutRequest(logoutEpoch);
    } finally {
      // Only clear if no newer login superseded this logout
      setAccessToken(null, logoutEpoch);
    }
    if (logoutEpoch !== getSessionEpoch()) {
      return false;
    }
    if (USE_MOCK) {
      switchUser(DEMO_USER, { preserveEpoch: true });
    }
    return true;
  }, [switchUser]);

  const toast = React.useCallback((message: string) => {
    const id = toastSeq.current++;
    setToasts((prev) => [...prev.slice(-3), { id, message }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3000);
  }, []);

  const copyText = React.useCallback(
    (text: string, msg = "已复制到剪贴板") => {
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        navigator.clipboard.writeText(text).catch(() => undefined);
      }
      toast(msg);
    },
    [toast]
  );

  // Always sanitize before storing in client state when current role lacks dev privilege
  const upsertTrace = React.useCallback(
    (trace: AgentTrace) => {
      const safeTrace = canAccessDevTrace(user)
        ? trace
        : sanitizeTraceForBusinessView(trace);
      setTraces((prev) => ({ ...prev, [safeTrace.id]: safeTrace }));
    },
    [user]
  );

  const getMetricByCode = React.useCallback(
    (codeOrAlias: string) => {
      const found = metrics.find(
        (m) => m.recordId === codeOrAlias || m.code === codeOrAlias || m.aliases.includes(codeOrAlias)
      );
      return found ?? null;
    },
    [metrics]
  );

  const addFeedback = React.useCallback(
    (item: Omit<EvalFeedbackItem, "id" | "time" | "status">) => {
      setEvalFeedbacks((prev) => [
        {
          ...item,
          id: `fb-${Date.now()}`,
          time: "刚刚",
          status: "待复核",
        },
        ...prev,
      ]);
    },
    []
  );

  const updateFeedbackStatus = React.useCallback(
    (id: string, status: EvalFeedbackItem["status"]) => {
      setEvalFeedbacks((prev) =>
        prev.map((f) => (f.id === id ? { ...f, status } : f))
      );
    },
    []
  );

  const openMetricPopover = React.useCallback(
    (el: HTMLElement, codeOrAlias: string) => {
      const r = el.getBoundingClientRect();
      const m = metrics.find(
        (x) => x.code === codeOrAlias || x.aliases.includes(codeOrAlias)
      );
      setMetricPopover({
        code: m ? m.code : codeOrAlias,
        rect: {
          top: r.top,
          left: r.left,
          bottom: r.bottom,
          right: r.right,
        },
      });
    },
    [metrics]
  );

  const openTraceDrawer = React.useCallback(
    (id: string, mode: TraceViewMode = "biz") => {
      setTraceDrawerInitialMode(canAccessDevTrace(user) ? mode : "biz");
      setTraceDrawerId(id);
    },
    [user]
  );

  const activeTenant: ActiveTenantContext | null = React.useMemo(() => {
    if (delegatedTenant) return delegatedTenant;
    if (!user?.tenant_id) return null;
    return {
      id: user.tenant_id,
      code: user.tenant_code ?? "default",
      name: user.tenant_name ?? "默认租户",
      isDelegated: false,
    };
  }, [delegatedTenant, user?.tenant_code, user?.tenant_id, user?.tenant_name]);

  const refreshManagedTenants = React.useCallback(async () => {
    if (!isSuperAdminUser(user)) {
      setManagedTenants([]);
      return;
    }
    try {
      const seq = ++tenantListSeq.current;
      const epoch = getSessionEpoch();
      const resp = await api.getPlatformTenants({ page_size: 100 });
      if (seq !== tenantListSeq.current || epoch !== getSessionEpoch() ||
          user?.id !== prevUserIdRef.current) return;
      // Strictly exclude archived tenants; trust backend /auth/me effective counts (never Math.max with total).
      const effectiveTenants = resp.items.filter((t) => t.status !== "archived");
      setManagedTenants(effectiveTenants);
    } catch {
      // Keep existing tenant list on transient failure
    }
  }, [user]);

  React.useEffect(() => {
    if (authStatus !== "authenticated" || !isSuperAdminUser(user)) {
      setManagedTenants([]);
      return;
    }
    void refreshManagedTenants();
  }, [authStatus, refreshManagedTenants, user]);

  const refreshCurrentUser = React.useCallback(async (): Promise<UserProfile | null> => {
    if (USE_MOCK) return user;
    if (pendingSwitch.current !== null) return null;
    const seq = switchSeqRef.current;
    const epoch = getSessionEpoch();
    try {
      const profile = await api.getMe(profileRefresh.current.signal);
      if (getSessionEpoch() === epoch && seq === switchSeqRef.current) {
        setUser(profile);
        return profile;
      }
    } catch {
      // Keep current user on transient failure
    }
    return null;
  }, [user]);

  const switchActiveTenant = React.useCallback(
    async (
      target: { id: string; code: string; name: string } | null
    ): Promise<UserProfile | null> => {
      if (!isSuperAdminUser(user)) return null;
      // Verify using only a request-scoped header. The current tenant, its
      // workspace and storage stay intact until the new profile is confirmed.
      const seq = ++switchSeqRef.current;
      pendingSwitch.current = seq;
      // Invalidate old profile requests before apiFetch can dispatch revocation.
      profileRefresh.current.abort();
      profileRefresh.current = new AbortController();
      const epoch = getSessionEpoch();
      const nextDelegated: ActiveTenantContext | null =
        !target || target.id === user?.tenant_id
          ? null
          : {
              id: target.id,
              code: target.code,
              name: target.name,
              isDelegated: true,
            };
      const nextTenantId = nextDelegated ? nextDelegated.id : null;
      try {
        const refreshed = USE_MOCK ? user : await api.getMe(undefined, undefined, nextTenantId);
        if (switchSeqRef.current !== seq || getSessionEpoch() !== epoch) {
          throw new Error("租户切换已被新操作取消");
        }
        if (!refreshed || refreshed.id !== user?.id || !isSuperAdminUser(refreshed)) {
          switchUser(refreshed);
          return refreshed;
        }
        if (!USE_MOCK && (refreshed.acting_tenant_id ?? null) !== nextTenantId) {
          throw new Error("服务端未确认目标租户");
        }
        advanceSessionEpoch();
        resetUserScopedState();
        setActiveTenantId(nextTenantId);
        setDelegatedTenant(nextDelegated);
        if (!USE_MOCK) saveDelegation(refreshed, nextDelegated);
        confirmedTenantRef.current = {
          user: refreshed,
          delegated: nextDelegated,
        };
        setUser(refreshed);
        return refreshed;
      } finally {
        if (pendingSwitch.current === seq) pendingSwitch.current = null;
      }
    },
    [resetUserScopedState, switchUser, user]
  );

  const value: AppContextValue = {
    user,
    setUser,
    authStatus,
    setAuthStatus,
    canViewDevTrace,
    activeTenant,
    managedTenants,
    refreshManagedTenants,
    refreshCurrentUser,
    switchActiveTenant,
    resetUserScopedState,
    switchUser,
    login,
    logout,
    datasources,
    setDatasources,
    traces,
    upsertTrace,
    evalFeedbacks,
    addFeedback,
    updateFeedbackStatus,
    metrics,
    setMetrics,
    dimensions,
    setDimensions,
    rules,
    setRules,
    goldenSqls,
    setGoldenSqls,
    getMetricByCode,
    traceDrawerId,
    traceDrawerInitialMode,
    openTraceDrawer,
    closeTraceDrawer: () => setTraceDrawerId(null),
    metricPopover,
    openMetricPopover,
    closeMetricPopover: () => setMetricPopover(null),
    metricDrawerCode,
    openMetricDrawer: (code) => {
      setMetricPopover(null);
      setMetricDrawerCode(code);
    },
    closeMetricDrawer: () => setMetricDrawerCode(null),
    toast,
    copyText,
  };

  return (
    <QueryClientProvider client={queryClient}>
      <AppContext.Provider value={value}>
        {children}
        {/* Global Toast Stack */}
        <div className="pointer-events-none fixed bottom-5 right-5 z-[100] flex flex-col gap-2">
          {toasts.map((t) => (
            <div
              key={t.id}
              className="flex items-center gap-2 rounded-[9px] bg-slate-900 px-3.5 py-2.5 text-[12.5px] text-slate-50 shadow-cb-lg"
            >
              <span>{t.message}</span>
            </div>
          ))}
        </div>
      </AppContext.Provider>
    </QueryClientProvider>
  );
}
