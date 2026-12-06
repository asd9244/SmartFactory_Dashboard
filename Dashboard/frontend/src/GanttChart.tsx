import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { CustomChart } from "echarts/charts";
import { GridComponent, MarkLineComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { PRODUCT_COLOR } from "./labels";
import { formatShort } from "./time";

echarts.use([CustomChart, GridComponent, TooltipComponent, MarkLineComponent, CanvasRenderer]);

// 막대 하나: 설비 줄, 시작·끝, 종류(계획 | 실제 | 고장 | 계획 보전), 제품, 툴팁 글
export type GBar = {
  machine: string; start: number; end: number; kind: "plan" | "actual" | "BREAKDOWN" | "MAINT";
  product?: string; tip: string; held?: boolean;
};

const DOWN_COLOR = { BREAKDOWN: "#c62828", MAINT: "#8c8c8c" };

// 설비별 간트 차트. split이면 한 줄을 위(계획)·아래(실제)로 나눈다
export function GanttChart({ machines, bars, now, from, to, split = true, height }: {
  machines: string[]; bars: GBar[]; now?: number; from: number; to: number; split?: boolean; height?: number;
}) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts>();
  useEffect(() => {
    if (!el.current) return;
    chart.current = echarts.init(el.current);
    const onResize = () => chart.current?.resize();
    window.addEventListener("resize", onResize);
    return () => { window.removeEventListener("resize", onResize); chart.current?.dispose(); };
  }, []);
  useEffect(() => {
    const data = bars.map((b) => ({
      value: [machines.indexOf(b.machine), b.start, b.end],
      bar: b,
    }));
    chart.current?.setOption({
      animation: false,
      grid: { left: 56, right: 16, top: 8, bottom: 28 },
      tooltip: { trigger: "item", formatter: (p: { data: { bar: GBar } }) => p.data.bar.tip.replace(/\n/g, "<br/>") },
      xAxis: {
        type: "time", min: from, max: to,
        axisLabel: { color: "#666", formatter: (v: number) => formatShort(v) },
        splitLine: { show: true, lineStyle: { color: "#eee" } },
      },
      yAxis: {
        type: "category", data: machines, inverse: true,
        axisLabel: { color: "#191919" }, axisTick: { show: false },
        splitLine: { show: true, lineStyle: { color: "#e6e6e6" } },
      },
      series: [{
        type: "custom",
        encode: { x: [1, 2], y: 0 },
        data,
        renderItem: (params: unknown, api: {
          value: (i: number) => number; coord: (v: number[]) => number[]; size: (v: number[]) => number[];
        }) => {
          const b = (data[(params as { dataIndex: number }).dataIndex]).bar;
          const row = api.value(0);
          const [x0, yc] = api.coord([api.value(1), row]);
          const [x1] = api.coord([api.value(2), row]);
          const band = api.size([0, 1])[1];
          let y = yc - band * 0.38, h = band * 0.76;
          if (split) {
            h = band * 0.34;
            y = b.kind === "plan" ? yc - band * 0.38 : yc + band * 0.04;
          }
          const w = Math.max(1, x1 - x0);
          const color = b.kind === "BREAKDOWN" || b.kind === "MAINT" ? DOWN_COLOR[b.kind]
            : PRODUCT_COLOR[b.product ?? ""] ?? "#999";
          const plan = b.kind === "plan";
          const children: object[] = [{
            type: "rect",
            shape: { x: x0, y, width: w, height: h, r: 2 },
            style: plan
              ? { fill: color, opacity: 0.28, stroke: color, lineWidth: 1, lineDash: b.held ? [3, 2] : undefined }
              : { fill: color, stroke: "#fff", lineWidth: 1 },
          }];
          if (w > 16 && b.product && b.kind !== "BREAKDOWN" && b.kind !== "MAINT") {
            children.push({ type: "text", style: { text: b.product, x: x0 + 4, y: y + h / 2, verticalAlign: "middle",
              fill: plan ? "#191919" : "#fff", fontSize: 11 } });
          }
          return { type: "group", children };
        },
        markLine: now ? {
          silent: true, symbol: "none", label: { formatter: "지금", color: "#191919" },
          lineStyle: { color: "#191919", type: "solid", width: 1 }, data: [{ xAxis: now }],
        } : undefined,
      }],
    }, true);
  }, [machines, bars, now, from, to, split]);
  return <div ref={el} style={{ height: height ?? machines.length * (split ? 52 : 34) + 40 }} />;
}
