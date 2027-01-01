// Owner/Manager analytics (docs/15 §6). Every figure comes from apps/portal/analytics.py,
// which names the table or view it reads; nothing here invents or smooths data.
import { Column, Heatmap, Line, Pie } from "@ant-design/plots";
import { Card, Col, ConfigProvider, Empty, Row, Segmented, Skeleton, Statistic, Tooltip } from "antd";
import { useEffect, useRef, useState } from "react";
import { getJSON } from "../lib/http";
import { formatInt, formatMoney, formatPercent } from "../lib/format";
import { antdTheme } from "../theme/antd";
import { tokens } from "../theme/tokens";

const RANGES = [
  { label: "30 days", value: "30d" },
  { label: "90 days", value: "90d" },
  { label: "12 months", value: "12m" },
  { label: "3 years", value: "3y" },
  { label: "All time", value: "all" },
];
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function Delta({ value, previous }) {
  if (previous === null || previous === undefined || previous === 0) return null;
  const change = (value - previous) / previous;
  const up = change >= 0;
  return (
    <span className={`delta ${up ? "delta-up" : "delta-down"}`}>
      {up ? "▲" : "▼"} {formatPercent(Math.abs(change))}
    </span>
  );
}

function Kpi({ title, hint, value, formatter, children }) {
  return (
    <Card size="small" className="kpi-card">
      <Statistic
        title={
          <Tooltip title={hint}>
            <span className="kpi-title">{title}</span>
          </Tooltip>
        }
        value={value}
        formatter={formatter}
      />
      <div className="kpi-foot">{children}</div>
    </Card>
  );
}

function Panel({ title, source, extra, children, empty }) {
  return (
    <Card
      title={<span className="panel-title">{title}</span>}
      extra={extra}
      className="panel-card"
      styles={{ body: { minHeight: 280 } }}
    >
      {empty ? <Empty description={empty} image={Empty.PRESENTED_IMAGE_SIMPLE} /> : children}
      <p className="panel-source">Source: {source}</p>
    </Card>
  );
}

function RevenueChart({ rows, split }) {
  const field = split === "method" ? "method" : "type";
  const data = rows.map((r) => ({ ...r, series: r[field].replaceAll("_", " ") }));
  return (
    <Column
      data={data}
      xField="month"
      yField="amount"
      colorField="series"
      stack
      height={280}
      scale={{ color: { range: tokens.series } }}
      axis={{ y: { labelFormatter: (v) => formatInt(v) } }}
      tooltip={{ items: [{ channel: "y", valueFormatter: (v) => formatMoney(v) }] }}
      legend={{ color: { position: "top", layout: { justifyContent: "flex-start" } } }}
    />
  );
}

export default function StaffOverview({ initial, endpoint }) {
  const [data, setData] = useState(initial);
  const [range, setRange] = useState(initial.range.key);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [split, setSplit] = useState("method");
  const first = useRef(true);

  useEffect(() => {
    if (first.current) {
      first.current = false;
      return undefined;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    getJSON(`${endpoint}?range=${encodeURIComponent(range)}`, controller.signal)
      .then(setData)
      .catch((err) => err.name !== "AbortError" && setError("The figures could not be loaded."))
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, [range, endpoint]);

  const k = data.kpis;
  const heat = data.checkin_heatmap;
  return (
    <ConfigProvider theme={antdTheme}>
      <div className="overview">
        <div className="overview-toolbar">
          <span className="overview-period">
            {data.range.start ? `${data.range.start} – ${data.range.end}` : "All recorded data"}
          </span>
          <div className="overview-ranges">
            <Segmented options={RANGES} value={range} onChange={setRange} disabled={loading} />
          </div>
        </div>
        {error && <p className="overview-error" role="alert">{error}</p>}

        <Skeleton active loading={loading} paragraph={{ rows: 2 }}>
          <Row gutter={[16, 16]}>
            <Col xs={24} sm={12} xl={6}>
              <Kpi
                title="Active members"
                hint="Members with an Active subscription period today (member_subscriptions)"
                value={k.active_members}
                formatter={formatInt}
              >
                {formatInt(k.frozen_members)} frozen · {formatInt(k.expiring_7d)} expire within 7 days
              </Kpi>
            </Col>
            <Col xs={24} sm={12} xl={6}>
              <Kpi
                title="Revenue"
                hint="Sum of payments in the period (payments_and_pos), compared with the period before"
                value={k.revenue.value}
                formatter={formatMoney}
              >
                <Delta value={k.revenue.value} previous={k.revenue.previous} /> {formatInt(k.revenue.count)} payments
              </Kpi>
            </Col>
            <Col xs={24} sm={12} xl={6}>
              <Kpi
                title="New members"
                hint="Member accounts that joined in the period (users.joined_at)"
                value={k.new_members.value}
                formatter={formatInt}
              >
                {k.new_members.previous === null ? "since the first record" : (
                  <>
                    <Delta value={k.new_members.value} previous={k.new_members.previous} /> vs previous period
                  </>
                )}
              </Kpi>
            </Col>
            <Col xs={24} sm={12} xl={6}>
              <Kpi
                title="Class fill, next 7 days"
                hint="Booked places ÷ capacity of scheduled classes in the next 7 days (class_schedules)"
                value={k.class_fill_7d.capacity ? k.class_fill_7d.booked / k.class_fill_7d.capacity : 0}
                formatter={formatPercent}
              >
                {formatInt(k.class_fill_7d.booked)} of {formatInt(k.class_fill_7d.capacity)} places,{" "}
                {formatInt(k.class_fill_7d.classes)} classes
              </Kpi>
            </Col>
          </Row>

          <Row gutter={[16, 16]} className="overview-row">
            <Col xs={24} xl={16}>
              <Panel
                title="Revenue by month"
                source="vw_admin_monthly_revenue (View 1)"
                empty={data.revenue_by_month.length ? null : "No payments in this period"}
                extra={
                  <Segmented
                    size="small"
                    value={split}
                    onChange={setSplit}
                    options={[
                      { label: "By method", value: "method" },
                      { label: "By type", value: "type" },
                    ]}
                  />
                }
              >
                <RevenueChart rows={data.revenue_by_month} split={split} />
              </Panel>
            </Col>
            <Col xs={24} xl={8}>
              <Panel
                title="Plan mix of active members"
                source="member_subscriptions ⋈ membership_plans"
                empty={data.plan_mix.length ? null : "No active subscriptions today"}
              >
                <Pie
                  data={data.plan_mix}
                  angleField="count"
                  colorField="plan"
                  innerRadius={0.62}
                  height={280}
                  scale={{ color: { range: tokens.series } }}
                  label={{ text: (d) => formatInt(d.count), position: "outside" }}
                  legend={{ color: { position: "bottom", layout: { justifyContent: "center" } } }}
                />
              </Panel>
            </Col>
          </Row>

          <Row gutter={[16, 16]} className="overview-row">
            <Col xs={24} xl={12}>
              <Panel
                title="New members per month"
                source="users.joined_at (role Member)"
                empty={data.new_members_by_month.length ? null : "No new members in this period"}
              >
                <Line
                  data={data.new_members_by_month}
                  xField="month"
                  yField="count"
                  height={280}
                  shapeField="smooth"
                  style={{ lineWidth: 2 }}
                  scale={{ color: { range: tokens.series } }}
                  axis={{ y: { labelFormatter: (v) => formatInt(v) } }}
                />
              </Panel>
            </Col>
            <Col xs={24} xl={12}>
              <Panel
                title="Class fill by category"
                source="vw_trainer_daily_roster (View 2), classes in the period"
                empty={data.class_fill.length ? null : "No classes in this period"}
              >
                <Column
                  data={data.class_fill.flatMap((c) => [
                    { category: c.category, kind: "Booked", value: c.enrolled },
                    { category: c.category, kind: "Free places", value: Math.max(c.capacity - c.enrolled, 0) },
                  ])}
                  xField="category"
                  yField="value"
                  colorField="kind"
                  stack
                  height={280}
                  scale={{ color: { range: [tokens.brand[600], tokens.slate[200]] } }}
                  legend={{ color: { position: "top", layout: { justifyContent: "flex-start" } } }}
                />
              </Panel>
            </Col>
          </Row>

          <Row gutter={[16, 16]} className="overview-row">
            <Col xs={24}>
              <Panel
                title="When members come in"
                source={
                  heat.total
                    ? `attendance_checkins, all ${formatInt(heat.total)} check-ins from ${heat.first} to ${heat.last} (local time)`
                    : "attendance_checkins"
                }
                empty={heat.total ? null : "No check-ins recorded yet"}
              >
                <Heatmap
                  data={heat.cells.map((c) => ({ ...c, day: WEEKDAYS[c.weekday - 1], hour: `${String(c.hour).padStart(2, "0")}:00` }))}
                  xField="hour"
                  yField="day"
                  colorField="count"
                  mark="cell"
                  height={300}
                  scale={{
                    color: { type: "linear", range: [tokens.brand[50], tokens.brand[600], tokens.brand[900]] },
                    y: { domain: WEEKDAYS },
                  }}
                  style={{ inset: 1 }}
                  legend={{ color: { position: "right", length: 220, title: false } }}
                  tooltip={{ title: (d) => `${d.day} ${d.hour}`, items: [{ field: "count", name: "Check-ins", valueFormatter: formatInt }] }}
                />
              </Panel>
            </Col>
          </Row>
        </Skeleton>
      </div>
    </ConfigProvider>
  );
}
