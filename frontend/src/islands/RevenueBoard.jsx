// Revenue (docs/15 §6, U5): View 1 vw_admin_monthly_revenue as an interactive stacked column
// chart (@ant-design/plots), replacing Chart.js. The data comes with the page (json_script);
// the table under it stays server-rendered.
import { Column } from "@ant-design/plots";
import { Card, Col, ConfigProvider, Empty, Row, Segmented, Statistic } from "antd";
import { useMemo, useState } from "react";
import { formatInt, formatMoney } from "../lib/format";
import { antdTheme } from "../theme/antd";
import { tokens } from "../theme/tokens";

const LABELS = { POS_Sale: "Shop sale", PT_Package: "PT package", Credit_Card: "Credit card" };
const label = (v) => LABELS[v] ?? v.replaceAll("_", " ");
const RANGES = [
  { label: "12 months", value: 12 },
  { label: "24 months", value: 24 },
  { label: "All", value: 0 },
];

const MONTH = new Intl.DateTimeFormat("en-GB", { month: "short", year: "numeric" });
const monthLabel = (key) => MONTH.format(new Date(`${key}-01T00:00:00`));

// Every calendar month from the first to the last one with payments: empty months show as
// gaps in the bars instead of being skipped (a skipped month would read as continuous growth).
function calendar(keys) {
  if (!keys.length) return [];
  const [first, last] = [keys[0], keys.at(-1)];
  const out = [];
  let [y, m] = first.split("-").map(Number);
  for (;;) {
    const key = `${y}-${String(m).padStart(2, "0")}`;
    out.push(key);
    if (key >= last) return out;
    m += 1;
    if (m > 12) { m = 1; y += 1; }
  }
}

export default function RevenueBoard({ rows }) {
  const [split, setSplit] = useState("type");
  const [range, setRange] = useState(12);
  const months = useMemo(() => calendar([...new Set(rows.map((r) => r.month))].sort()), [rows]);
  const shown = range ? months.slice(-range) : months;
  const keep = new Set(shown);
  const inRange = rows.filter((r) => keep.has(r.month));

  const data = useMemo(() => {
    const sums = new Map();
    const first = inRange.length ? label(inRange[0][split]) : "";
    for (const m of shown) sums.set(`${m}|`, { month: monthLabel(m), sort: m, series: first, amount: 0 });
    for (const r of inRange) {
      const key = `${r.month}|${r[split]}`;
      const prev = sums.get(key) ?? { month: monthLabel(r.month), sort: r.month, series: label(r[split]), amount: 0 };
      prev.amount += r.amount;
      sums.set(key, prev);
    }
    return [...sums.values()].sort((a, b) => a.sort.localeCompare(b.sort));
  }, [inRange, split, shown]);

  const total = inRange.reduce((s, r) => s + r.amount, 0);
  const count = inRange.reduce((s, r) => s + r.count, 0);
  const last = shown.at(-1);
  const lastTotal = rows.filter((r) => r.month === last).reduce((s, r) => s + r.amount, 0);

  if (!rows.length) {
    return <Empty description="No payments yet." image={Empty.PRESENTED_IMAGE_SIMPLE} />;
  }
  return (
    <ConfigProvider theme={antdTheme}>
      <Row gutter={[16, 16]} className="mb-4">
        <Col xs={24} sm={8}><Card size="small"><Statistic title="Revenue in range" value={total} formatter={formatMoney} /></Card></Col>
        <Col xs={24} sm={8}><Card size="small"><Statistic title={`Latest month (${last ? monthLabel(last) : "—"})`} value={lastTotal} formatter={formatMoney} /></Card></Col>
        <Col xs={24} sm={8}><Card size="small"><Statistic title="Payments in range" value={count} formatter={formatInt} /></Card></Col>
      </Row>
      <Card
        title={<span className="panel-title">Monthly revenue</span>}
        extra={
          <div className="overview-ranges flex flex-wrap gap-2">
            <Segmented size="small" value={split} onChange={setSplit}
              options={[{ label: "By type", value: "type" }, { label: "By method", value: "method" }]} />
            <Segmented size="small" value={range} onChange={setRange} options={RANGES} />
          </div>
        }
        className="panel-card"
      >
        <Column
          data={data}
          xField="month"
          yField="amount"
          colorField="series"
          stack
          height={320}
          scale={{ color: { range: tokens.series } }}
          axis={{ y: { labelFormatter: (v) => formatInt(v) } }}
          tooltip={{ items: [{ channel: "y", valueFormatter: (v) => formatMoney(v) }] }}
          legend={{ color: { position: "top", layout: { justifyContent: "flex-start" } } }}
        />
        <p className="panel-source">Source: View 1 vw_admin_monthly_revenue. Click a legend entry to hide it.</p>
      </Card>
    </ConfigProvider>
  );
}
