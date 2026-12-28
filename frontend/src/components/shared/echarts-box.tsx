"use client";

import * as React from "react";
import * as echarts from "echarts";
import type { EChartsOption } from "echarts";

export function EChartsBox({
  option,
  onPoint,
  height = 240,
  className = "",
}: {
  option: EChartsOption;
  onPoint?: (index: number) => void;
  height?: number;
  className?: string;
}) {
  const ref = React.useRef<HTMLDivElement | null>(null);
  const instanceRef = React.useRef<echarts.ECharts | null>(null);

  React.useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const chart = echarts.init(el);
    instanceRef.current = chart;
    const ro = new ResizeObserver(() => {
      chart.resize();
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      chart.dispose();
      instanceRef.current = null;
    };
  }, []);

  React.useEffect(() => {
    const chart = instanceRef.current;
    if (!chart || !onPoint) return;
    chart.on("click", (event) => onPoint(event.dataIndex));
    return () => { chart.off("click"); };
  }, [onPoint]);

  React.useEffect(() => {
    instanceRef.current?.setOption(option, { notMerge: true });
  }, [option]);

  return (
    <div
      ref={ref}
      className={className}
      style={{ width: "100%", height: `${height}px` }}
    />
  );
}
