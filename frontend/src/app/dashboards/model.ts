import type { ChartSpec } from "@/types/contracts";
import type { ChartData } from "@/components/shared/chart-renderer";
import { apiFetch, getSessionSignal, USE_MOCK } from "@/lib/api";
import { mockRequest } from "./mock";
export type Chart = ChartSpec["chart_type"];
export type Named = { id: string; name: string };
export type Domain = Named & { code: string };
export type Dataset = Named & {
  timed: boolean;
  metrics: (Named & { status: string; groupable: boolean })[];
  dimensions: (Named & { kind: string })[];
};
export type EditCard = {
  id?: string;
  dataset_id: string;
  metric_id: string | null;
  kind: "metric" | "record_count";
  title: string | null;
  chart_type: Chart;
  width: "half" | "full";
  position: number;
  options: {
    dimension_ids: string[];
    top_n: number;
    time_dimension_id?: string | null;
    comparisons?: string[];
  };
};
export type Card = Pick<
  EditCard,
  "dataset_id" | "metric_id" | "chart_type" | "width" | "position"
> & {
  title: string;
  card_key: string;
  metric_name: string;
  unit: string | null;
  status: string;
  pending: boolean;
  actions: string[];
};
export type Range =
  | { kind: "relative"; days: number }
  | { kind: "absolute"; start: string; end: string };
export type Board = {
  domain: Domain;
  revision: number;
  layout_token: string;
  mode: string;
  tier: string;
  range: Range;
  can_edit: boolean;
  datasets: Dataset[];
  filters: {
    key: string;
    label: string;
    dataset_id: string | null;
    applicable_keys: string[];
  }[];
  grains: string[];
  cards: Card[];
  ai: { enabled: boolean; reason: string };
};
export type Editor = Omit<Board, "cards"> & { cards: EditCard[] };
export type Filters = {
  dataset_ids: string[];
  start: string;
  end: string;
  grain: string;
  enums: { key: string; refs: string[] }[];
};
export type Profile = {
  dataset_count: number;
  table_count: number;
  earliest: string | null;
  latest: string | null;
  eligible: number;
  covered: number;
  certified: number;
  draft: number;
  rls: boolean;
  scope_label: string;
  warnings: string[];
};
export type Result = ChartData & {
  card_key: string;
  result_ref: string;
  computed_at: string;
  conditions: string[];
  skipped: { reason: string }[];
  warnings: string[];
  sql?: string[];
  trace_id?: string;
  cache_hit?: boolean;
};
export type Handoff = {
  id: string;
  domain_name: string;
  dataset_name: string;
  domain_code: string;
  prefill: string;
  block_reason?: string;
};
export const storageKey = "chatbi.dashboard.handoff";
export async function request<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
  method = body ? "POST" : "GET",
): Promise<T> {
  const auth = getSessionSignal();
  const combined = signal ? AbortSignal.any([auth, signal]) : auth;
  const data = USE_MOCK
    ? await mockRequest(path, body, combined)
    : await apiFetch<T>(path, {
        method,
        signal: combined,
        body: body ? JSON.stringify(body) : undefined,
        cache: "no-store",
      });
  combined.throwIfAborted();
  return data as T;
}
export const day = (time: number) => new Date(time).toISOString().slice(0, 10);
export function defaults(board: Board): Filters {
  const end = USE_MOCK ? "2026-11-30" : day(Date.now() + 8 * 3600000);
  const range = board.range;
  return {
    dataset_ids: [],
    start:
      range.kind === "relative"
        ? day(Date.parse(end) - (range.days - 1) * 86400000)
        : range.start,
    end: range.kind === "relative" ? end : range.end,
    grain: board.grains[0] ?? "day",
    enums: [],
  };
}
