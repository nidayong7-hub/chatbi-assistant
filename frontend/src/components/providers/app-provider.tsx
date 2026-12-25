"use client";

import * as React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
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
  AgentTrace,
  BusinessRule,
  DatasourceItem,
  EvalFeedbackItem,
  GoldenSqlItem,
  SemanticDimension,
  SemanticMetric,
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

interface AppContextValue {
  user: UserProfile;
  setUser: React.Dispatch<React.SetStateAction<UserProfile>>;
  datasources: DatasourceItem[];
  setDatasources: React.Dispatch<React.SetStateAction<DatasourceItem[]>>;
  traces: Record<string, AgentTrace>;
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
  openTraceDrawer: (traceId: string) => void;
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

  const [user, setUser] = React.useState<UserProfile>(DEMO_USER);
  const [datasources, setDatasources] =
    React.useState<DatasourceItem[]>(INITIAL_DATASOURCES);
  const [traces] = React.useState<Record<string, AgentTrace>>(INITIAL_TRACES);
  const [evalFeedbacks, setEvalFeedbacks] = React.useState<EvalFeedbackItem[]>(
    INITIAL_EVAL_FEEDBACKS
  );

  const [metrics, setMetrics] =
    React.useState<SemanticMetric[]>(INITIAL_METRICS);
  const [dimensions, setDimensions] =
    React.useState<SemanticDimension[]>(INITIAL_DIMENSIONS);
  const [rules, setRules] = React.useState<BusinessRule[]>(INITIAL_RULES);
  const [goldenSqls, setGoldenSqls] =
    React.useState<GoldenSqlItem[]>(INITIAL_GOLDEN_SQLS);

  const [traceDrawerId, setTraceDrawerId] = React.useState<string | null>(null);
  const [metricPopover, setMetricPopover] = React.useState<PopoverState | null>(
    null
  );
  const [metricDrawerCode, setMetricDrawerCode] = React.useState<string | null>(
    null
  );
  const [toasts, setToasts] = React.useState<ToastItem[]>([]);
  const toastSeq = React.useRef(1);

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

  const getMetricByCode = React.useCallback(
    (codeOrAlias: string) => {
      const found = metrics.find(
        (m) => m.code === codeOrAlias || m.aliases.includes(codeOrAlias)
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

  const value: AppContextValue = {
    user,
    setUser,
    datasources,
    setDatasources,
    traces,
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
    openTraceDrawer: (id) => setTraceDrawerId(id),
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
