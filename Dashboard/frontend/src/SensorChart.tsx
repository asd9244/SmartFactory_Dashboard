import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent, MarkLineComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { Point } from "./api";
import { formatShort } from "./time";

echarts.use([LineChart, GridComponent, TooltipComponent, MarkLineComponent, CanvasRenderer]);

const css = (el: Element, name: string) => getComputedStyle(el).getPropertyValue(name).trim();

type Props = {
  points: Point[]; label: string; unit: string;
  refLine?: { value: number; label: string };   // 기준선(예: 주의 기준 1.0). 점선 + 글자
  gapMs?: number;                                // 이보다 오래 값이 없으면 선을 끊는다
};

// 센서 1개의 시계열. 선 하나, 축 하나. 마우스를 올리면 시각과 값이 나온다.
export function SensorChart({ points, label, unit, refLine, gapMs = GAP_MS }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const c = echarts.init(el.current!);
    chart.current = c;
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(el.current!);
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const repaint = () => c.setOption(baseOption(el.current!), { notMerge: false });
    mq.addEventListener("change", repaint);
    repaint();
    return () => { ro.disconnect(); mq.removeEventListener("change", repaint); c.dispose(); };
  }, []);

  useEffect(() => {
    chart.current?.setOption({
      tooltip: { valueFormatter: (v: number) => `${v.toFixed(2)} ${unit}` },
      series: [{
        name: label, data: withGaps(points, gapMs),
        markLine: refLine ? {
          silent: true, symbol: "none",
          lineStyle: { color: css(el.current!, "--text-secondary"), type: "dashed", width: 1 },
          label: { formatter: refLine.label, color: css(el.current!, "--text-secondary"), position: "insideEndTop" },
          data: [{ yAxis: refLine.value }],
        } : { data: [] },
      }],
    });
  }, [points, label, unit, refLine?.value, refLine?.label, gapMs]);

  return <div ref={el} className="chart" role="img" aria-label={`${label} 시계열 차트`} />;
}

const GAP_MS = 2 * 60_000; // 공장 시간 2분 넘게 값이 없으면 멈춘 것: 선을 끊는다

function withGaps(points: Point[], gapMs: number): [string, number | null][] {
  const out: [string, number | null][] = [];
  let prev: number | undefined;
  for (const p of points) {
    const t = Date.parse(p.ts);
    if (prev !== undefined && t - prev > gapMs) out.push([new Date(prev + 60_000).toISOString(), null]);
    out.push([p.ts, p.value]);
    prev = t;
  }
  return out;
}

function baseOption(root: Element): echarts.EChartsCoreOption {
  const text2 = css(root, "--text-secondary");
  const grid = css(root, "--grid");
  const series = css(root, "--series-1");
  const surface = css(root, "--surface-1");
  return {
    animation: false,
    grid: { left: 56, right: 24, top: 16, bottom: 36 },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "line", lineStyle: { color: text2, width: 1 } },
      backgroundColor: surface,
      borderColor: grid,
      textStyle: { color: css(root, "--text-primary") },
    },
    xAxis: {
      type: "time",
      axisLine: { lineStyle: { color: grid } },
      axisTick: { show: false },
      axisLabel: { color: text2, formatter: (v: number) => formatShort(v), hideOverlap: true },
      splitLine: { show: false },
    },
    yAxis: {
      type: "value",
      scale: true,
      axisLine: { show: false },
      axisLabel: { color: text2 },
      splitLine: { lineStyle: { color: grid, width: 1, type: "solid" } },
    },
    series: [{
      type: "line",
      showSymbol: false,
      symbolSize: 8,
      connectNulls: false,
      lineStyle: { width: 2, color: series, cap: "round", join: "round" },
      itemStyle: { color: series, borderColor: surface, borderWidth: 2 },
      emphasis: { disabled: true },
      data: [],
    }],
  };
}
