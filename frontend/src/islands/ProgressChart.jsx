// Strength progress (docs/15 §6, U6/U7): heaviest set per day for one exercise at a time, from
// member_workout_logs (scoped on the server). The table of records beside it is HTML.
import { Line } from "@ant-design/plots";
import { ConfigProvider, Empty, Select } from "antd";
import { useState } from "react";
import { formatInt } from "../lib/format";
import { antdTheme } from "../theme/antd";
import { tokens } from "../theme/tokens";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const dayLabel = (iso) => {
  const [y, m, d] = iso.split("-");
  return `${d} ${MONTHS[Number(m) - 1]} ${y.slice(2)}`;
};
const kg = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });

export default function ProgressChart({ series }) {
  const [pick, setPick] = useState(series[0]?.exercise ?? null);
  const current = series.find((s) => s.exercise === pick);
  if (!series.length) {
    return <Empty description="Log a workout to see progress." image={Empty.PRESENTED_IMAGE_SIMPLE} />;
  }
  const points = current.points.map((p) => ({ ...p, label: dayLabel(p.date) }));
  const best = Math.max(...points.map((p) => p.kg));
  const first = points[0]?.kg ?? 0;
  return (
    <ConfigProvider theme={antdTheme}>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <Select
          value={pick}
          onChange={setPick}
          showSearch
          aria-label="Exercise"
          style={{ minWidth: 240, maxWidth: "100%" }}
          options={series.map((s) => ({ value: s.exercise, label: `${s.exercise} (${s.points.length})` }))}
        />
        <span className="text-sm text-slate-500">
          Best {kg.format(best)} kg{points.length > 1 ? ` · ${best >= first ? "+" : ""}${kg.format(best - first)} kg since the first log` : ""}
        </span>
      </div>
      {points.length > 1 ? (
        <Line
          data={points}
          xField="label"
          yField="kg"
          height={240}
          animate={false}
          point={{ shapeField: "circle", sizeField: 3, style: { fill: tokens.brand[600] } }}
          style={{ lineWidth: 2, stroke: tokens.brand[600] }}
          axis={{ y: { title: "kg", labelFormatter: (v) => formatInt(v) }, x: { labelAutoHide: true } }}
          tooltip={{ items: [{ channel: "y", name: "Heaviest set", valueFormatter: (v) => `${v} kg` }] }}
        />
      ) : (
        <p className="py-10 text-center text-sm text-slate-500">One log so far ({points[0].kg} kg on {points[0].label}). Log again to see a trend.</p>
      )}
    </ConfigProvider>
  );
}
