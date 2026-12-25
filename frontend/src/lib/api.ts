// ============================================================================
// Unified API Client with clean Mock/Adapter switch (NEXT_PUBLIC_USE_MOCK)
// Strictly aligns with backend/app/modules/auth + v1.1 delta contracts
// ============================================================================
import {
  DEMO_USER,
  EXCLUDE_META,
  EXPLORER_TABLES,
  INITIAL_DATASOURCES,
  INITIAL_EVAL_FEEDBACKS,
  INITIAL_TRACES,
  RANGE_META,
  TRACK1_BASE,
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
  ChatSSEEvent,
  DatasourceItem,
  DatasourceTestResult,
  DomainKey,
  EvalFeedbackItem,
  ExplorerPreviewResponse,
  ExplorerTable,
  GoldenSqlItem,
  LoginRequest,
  RecomputeRequest,
  RecomputeResponse,
  SemanticDimension,
  SemanticMetric,
  TokenResponse,
  UserProfile,
} from "@/types/contracts";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") ??
  "http://localhost:8000/api/v1";

export const USE_MOCK =
  (process.env.NEXT_PUBLIC_USE_MOCK ?? "true").toLowerCase() !== "false";

let accessTokenMemory: string | null = null;

export function setAccessToken(token: string | null) {
  accessTokenMemory = token;
}

export function getAccessToken(): string | null {
  return accessTokenMemory;
}

async function apiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (accessTokenMemory) {
    headers.set("Authorization", `Bearer ${accessTokenMemory}`);
  }
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });
  if (!res.ok) {
    const errText = await res.text().catch(() => res.statusText);
    throw new Error(`API ${res.status}: ${errText || res.statusText}`);
  }
  return (await res.json()) as T;
}

function delay(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Compute Track 1 deterministic result (mirrors backend SemanticQuerySpec compiler)
export function computeTrack1Result(req: RecomputeRequest): RecomputeResponse {
  const rm = RANGE_META[req.range];
  const em = EXCLUDE_META[req.exclude];
  const baseRows = TRACK1_BASE[req.dim];
  const metricLabel = req.metric === "net_rev" ? "净销售额" : "含税 GMV";
  const metricCode = req.metric === "net_rev" ? "net_sales_rev" : "gmv_gross";
  const metricVersion = req.metric === "net_rev" ? "v1.5" : "v1.4";
  const dimLabel = req.dim === "city" ? "城市" : "产品线";

  const rows = baseRows.map((r) => {
    const rawVal = r[req.metric] * rm.mult * em.mult;
    const rawTarget =
      r.target * rm.mult * em.mult * (req.metric === "gmv" ? 1.15 : 1.0);
    const val = Number(rawVal.toFixed(1));
    const target = Number(rawTarget.toFixed(1));
    return {
      name: r.name,
      val,
      target,
      achievePct: Number(((val / Math.max(target, 0.1)) * 100).toFixed(1)),
      yoy: r.yoy,
      mom: r.mom,
    };
  });

  const totalVal = Number(rows.reduce((s, r) => s + r.val, 0).toFixed(1));
  const totalTarget = Number(rows.reduce((s, r) => s + r.target, 0).toFixed(1));
  const totalAchievePct = Number(
    ((totalVal / Math.max(totalTarget, 0.1)) * 100).toFixed(1)
  );
  const avgYoy = Number(
    (rows.reduce((s, r) => s + r.yoy, 0) / rows.length).toFixed(1)
  );

  const trendWeights = [0.16, 0.19, 0.22, 0.25, 0.18];
  const trendValues = trendWeights.map((w) => Number((totalVal * w).toFixed(1)));

  const top = [...rows].sort((a, b) => b.val - a.val)[0];
  const weakest = [...rows].sort((a, b) => a.achievePct - b.achievePct)[0];
  const dimCol = req.dim === "city" ? "city_name" : "product_line";
  const aggExpr =
    req.metric === "net_rev"
      ? "SUM(paid_amt - refund_amt - tax_amt)"
      : "SUM(paid_amt)";

  const sql = `SELECT ${dimCol},
  ROUND(${aggExpr} / 10000.0, 1) AS ${req.metric}_wan,
  ROUND(SUM(target_amt) / 10000.0, 1) AS target_wan
FROM dw_sales.dws_sales_order_day
WHERE ${rm.sqlRange}${em.sqlClause}
  AND order_status NOT IN ('test', 'canceled', 'risk_blocked') /* [BR-001] */
  AND region_code = 'EAST_CN' /* [AST RLS Injected] */
GROUP BY ${dimCol}
ORDER BY ${req.metric}_wan DESC
LIMIT 1000;`;

  const summaryText = `**${rm.label}** 华东大区${metricLabel}（${em.label}）合计 **${totalVal.toLocaleString("zh-CN", { minimumFractionDigits: 1 })} 万元**，目标达成率 **${totalAchievePct}%**，同比 **+${avgYoy}%**。其中 **${top.name}** 贡献最高（${top.val.toLocaleString("zh-CN", { minimumFractionDigits: 1 })} 万元，达成 ${top.achievePct}%）；**${weakest.name}** 达成率相对偏低（${weakest.achievePct}%），建议重点跟进。`;

  return {
    metric: req.metric,
    metricLabel,
    metricCode,
    metricVersion,
    rangeLabel: rm.label,
    excludeLabel: em.label,
    dimLabel,
    rows,
    totalVal,
    totalTarget,
    totalAchievePct,
    avgYoy,
    trendLabels: rm.trendLabels,
    trendValues,
    summaryText,
    sql,
    durationMs: 36 + Math.floor(Math.random() * 24),
    traceId: "tr_20251225_98a1f",
  };
}

// ============================================================================
// Exported API Functions (auto-switches between live FastAPI and Mock Adapter)
// ============================================================================

export const api = {
  // --- Auth (/api/v1/auth/*) ---
  async login(payload: LoginRequest): Promise<TokenResponse> {
    if (!USE_MOCK) {
      const data = await apiFetch<TokenResponse>("/auth/login", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setAccessToken(data.access_token);
      return data;
    }
    await delay(280);
    const token = "mock-jwt-access-token";
    setAccessToken(token);
    return {
      access_token: token,
      token_type: "bearer",
      expires_in: 900,
      user: { ...DEMO_USER, email: payload.username || DEMO_USER.email },
    };
  },

  async logout(): Promise<{ ok: boolean }> {
    if (!USE_MOCK) {
      return apiFetch<{ ok: boolean }>("/auth/logout", { method: "POST" });
    }
    setAccessToken(null);
    return { ok: true };
  },

  async getMe(): Promise<UserProfile> {
    if (!USE_MOCK) {
      return apiFetch<UserProfile>("/auth/me");
    }
    return DEMO_USER;
  },

  // --- Chat Track 1 Recompute (/api/v1/chat/recompute) ---
  async recomputeTrack1(req: RecomputeRequest): Promise<RecomputeResponse> {
    if (!USE_MOCK) {
      return apiFetch<RecomputeResponse>("/chat/recompute", {
        method: "POST",
        body: JSON.stringify(req),
      });
    }
    const start = performance.now();
    await delay(38);
    const result = computeTrack1Result(req);
    result.durationMs = Math.max(24, Math.round(performance.now() - start));
    return result;
  },

  // --- Chat SSE Ask (/api/v1/chat/sessions/{id}/ask) ---
  async *streamAsk(params: {
    sessionId: string;
    domain: DomainKey;
    question: string;
    anchoredTable?: string | null;
    simulateError?: boolean;
    signal?: AbortSignal;
  }): AsyncGenerator<ChatSSEEvent, void, unknown> {
    if (!USE_MOCK) {
      const res = await fetch(
        `${API_BASE_URL}/chat/sessions/${encodeURIComponent(params.sessionId)}/ask`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(accessTokenMemory
              ? { Authorization: `Bearer ${accessTokenMemory}` }
              : {}),
          },
          credentials: "include",
          body: JSON.stringify({
            domain: params.domain,
            question: params.question,
            anchored_table: params.anchoredTable ?? undefined,
          }),
          signal: params.signal,
        }
      );
      if (!res.ok || !res.body) {
        throw new Error(`SSE 请求失败 (${res.status})`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let currentEvent = "message";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() ?? "";
        for (const chunk of parts) {
          let dataLine = "";
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) {
              currentEvent = line.slice(6).trim();
            } else if (line.startsWith("data:")) {
              dataLine += line.slice(5).trim();
            }
          }
          if (dataLine) {
            const parsed = JSON.parse(dataLine);
            yield { event: currentEvent, ...parsed } as ChatSSEEvent;
          }
        }
      }
      return;
    }

    // Mock 6-step SSE stream with realistic timings
    const stages = [
      { stage: "rewrite", message: "意图识别与多轮指代改写" },
      { stage: "retrieve", message: "权限裁剪与语义检索" },
      { stage: "plan", message: "智能体规划 / 生成查询" },
      { stage: "guardrail", message: "sqlglot AST 安全校验与 RLS 改写" },
      { stage: "execute", message: "只读数据源执行查询" },
      { stage: "summary", message: "生成本地规则模板摘要" },
    ];

    for (let i = 0; i < stages.length; i++) {
      if (params.signal?.aborted) return;
      yield { event: "stage", stage: stages[i].stage, message: stages[i].message };
      await delay(240);
      if (params.simulateError && i === 3) {
        yield {
          event: "error",
          code: "AST_VALIDATION_TIMEOUT",
          detail: "模拟演示：sqlglot AST 校验节点瞬时超时，已保留已完成步骤，请点击重试。",
          request_id: "req_demo_err_01",
        };
        yield { event: "done", status: "failed", query_trace_id: "tr_20251225_51b09" };
        return;
      }
    }

    const isExcel = Boolean(
      params.domain === "excel" ||
        params.anchoredTable?.includes("upload_q4_sales")
    );
    const isFinance = params.domain === "finance";
    const isBlocked = /drop\s+table|delete\s+from|薪资/i.test(params.question);

    if (isBlocked) {
      yield {
        event: "error",
        code: "SQL_GUARD_BLOCKED",
        detail: "AST 网关已阻断：检测到非法 DDL/DML 或跨敏感域无权表访问，已写入安全审计日志（0 行数据暴露）。",
        request_id: "req_guard_block_51b09",
      };
      yield { event: "done", status: "failed", query_trace_id: "tr_20251225_51b09" };
      return;
    }

    yield {
      event: "interpretation",
      track: isExcel ? "file_sandbox" : "track1_spec",
      explanation: isFinance
        ? "高敏财务域：强制绑定法人主体 RLS 与 no_egress 防出网策略。"
        : isExcel
        ? "本地 DuckDB 沙箱探索性口径（LIMIT 1000），原始明细 0 出网。"
        : "Track 1 已认证语义口径编译，已强制注入华东大区 RLS。",
      sql_preview: isExcel
        ? 'SELECT city, COUNT(*) AS store_cnt, ROUND(SUM(gmv_amount), 2) AS total_gmv\nFROM sandbox_u1024."upload_q4_sales"\nGROUP BY city\nORDER BY total_gmv DESC\nLIMIT 1000;'
        : isFinance
        ? "SELECT entity_id, ROUND(SUM(gl_credit_amt - gl_debit_amt)/10000.0, 2) AS fin_rev_wan\nFROM dw_fin.dws_gl_rev\nWHERE posting_date BETWEEN '2025-11-01' AND '2025-11-30'\n  AND entity_id IN ('CN01', 'CN02') /* [AST RLS · no_egress] */\nGROUP BY entity_id;"
        : "SELECT city_name, ROUND(SUM(paid_amt - refund_amt - tax_amt)/10000.0, 1) AS net_rev_wan\nFROM dw_sales.dws_sales_order_day\nWHERE order_date BETWEEN '2025-11-01' AND '2025-11-30'\n  AND region_code = 'EAST_CN' /* [AST RLS Injected] */\nGROUP BY city_name\nORDER BY net_rev_wan DESC\nLIMIT 1000;",
    };

    yield {
      event: "result",
      columns: isFinance
        ? ["法人主体", "确认收入(万元)", "预算达成率(%)"]
        : isExcel
        ? ["城市", "异常门店数", "涉及促销额(元)"]
        : ["城市", "净销售额(万元)", "同比(%)"],
      column_types: ["string", "number", "number"],
      rows: isFinance
        ? [
            ["CN01 上海主体", 618.0, 103.0],
            ["CN02 浙江主体", 482.5, 104.9],
          ]
        : isExcel
        ? [
            ["上海", 4, 645100],
            ["南京", 3, 512400],
            ["苏州", 2, 428600],
            ["杭州", 3, 389200],
          ]
        : [
            ["上海", 462.5, 18.4],
            ["杭州", 360.2, 21.1],
            ["南京", 238.6, 12.6],
            ["苏州", 194.8, 15.2],
          ],
      row_count: isFinance ? 2 : 4,
      truncated: isExcel,
      duration_ms: isFinance ? 1190 : isExcel ? 1580 : 1420,
      chart_hint: "bar",
    };

    yield {
      event: "summary",
      content: isFinance
        ? "本地规则摘要（已禁用外部 AI）：2025-11 授权法人主体 CN01、CN02 合计确认收入 1,100.5 万元，均达成月度预算目标，明细 0 出网。"
        : isExcel
        ? `本地规则摘要：基于沙箱表 ${params.anchoredTable || "upload_q4_sales"} 共匹配 4 个城市门店汇总，上海涉及促销额最高（645,100 元）；结果已按 LIMIT 1000 保护。`
        : "本地规则摘要：华东核心 4 城净销售额合计 1,256.1 万元，杭州同比增速领先（+21.1%）。已自动注入 region_code = 'EAST_CN'。",
      dlp_level: isFinance ? "L3" : "L1",
    };

    yield {
      event: "done",
      query_trace_id: isFinance
        ? "tr_20251225_39d44"
        : isExcel
        ? "tr_20251225_74c2e"
        : "tr_20251225_98a1f",
      status: "completed",
    };
  },

  // --- Data Explorer (v1.1 delta) ---
  async getExplorerTables(): Promise<ExplorerTable[]> {
    if (!USE_MOCK) {
      return apiFetch<ExplorerTable[]>("/datasources/all/explorer/tree");
    }
    return Object.values(EXPLORER_TABLES);
  },

  async previewExplorerTable(tableId: string, limit = 50): Promise<ExplorerPreviewResponse> {
    if (!USE_MOCK) {
      return apiFetch<ExplorerPreviewResponse>(
        `/datasources/default/explorer/tables/${encodeURIComponent(tableId)}/preview`,
        { method: "POST", body: JSON.stringify({ page: 1, page_size: limit }) }
      );
    }
    const table = EXPLORER_TABLES[tableId] ?? EXPLORER_TABLES.dws_sales_order_day;
    return {
      tableId: table.id,
      limit,
      hasMore: table.rows.length >= limit,
      rows: table.rows.slice(0, limit),
      durationMs: 42,
      traceId: "tr_20251225_98a1f",
    };
  },

  // --- Agent Traces (/api/v1/audit/traces) ---
  async getTraces(): Promise<AgentTrace[]> {
    if (!USE_MOCK) {
      return apiFetch<AgentTrace[]>("/audit/traces");
    }
    return Object.values(INITIAL_TRACES);
  },

  async getTraceById(traceId: string): Promise<AgentTrace | null> {
    if (!USE_MOCK) {
      return apiFetch<AgentTrace>(`/audit/traces/${encodeURIComponent(traceId)}`);
    }
    return INITIAL_TRACES[traceId] ?? null;
  },

  // --- Datasources (/api/v1/datasources) ---
  async getDatasources(): Promise<DatasourceItem[]> {
    if (!USE_MOCK) {
      return apiFetch<DatasourceItem[]>("/datasources");
    }
    return INITIAL_DATASOURCES;
  },

  async testDatasourceConnection(): Promise<DatasourceTestResult> {
    if (!USE_MOCK) {
      return apiFetch<DatasourceTestResult>("/datasources/test", { method: "POST" });
    }
    await delay(420);
    return {
      ok: true,
      latency_ms: 19,
      server_version: "PostgreSQL 16.4",
      is_read_only_verified: true,
    };
  },

  // --- Semantic Layer (/api/v1/semantic/*) ---
  async getSemanticBundle(): Promise<{
    metrics: SemanticMetric[];
    dimensions: SemanticDimension[];
    rules: BusinessRule[];
    goldenSqls: GoldenSqlItem[];
  }> {
    if (!USE_MOCK) {
      return apiFetch("/semantic/bundle");
    }
    return {
      metrics: INITIAL_METRICS,
      dimensions: INITIAL_DIMENSIONS,
      rules: INITIAL_RULES,
      goldenSqls: INITIAL_GOLDEN_SQLS,
    };
  },

  // --- Feedback & Eval (/api/v1/eval/*) ---
  async getEvalFeedbacks(): Promise<EvalFeedbackItem[]> {
    if (!USE_MOCK) {
      return apiFetch<EvalFeedbackItem[]>("/eval/feedbacks");
    }
    return INITIAL_EVAL_FEEDBACKS;
  },
};
