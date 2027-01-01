// SQL audit log (docs/15 §6, U5; FR-ADM-06): query_logs in an MUI Data Grid with server-side
// filters and paging, and statements per minute for the last hour. Only stored columns are
// shown: the SQL template and param_count, never parameter values (NFR-06). Every request to
// the endpoint is itself audited, so the newest rows include this page's own reads.
import { useEffect, useRef, useState } from "react";
import { DataGrid } from "@mui/x-data-grid";
import { Column } from "@ant-design/plots";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Chip from "@mui/material/Chip";
import MenuItem from "@mui/material/MenuItem";
import TextField from "@mui/material/TextField";
import Tooltip from "@mui/material/Tooltip";
import { getJSON } from "../lib/http";
import { formatInt } from "../lib/format";
import { tokens } from "../theme/tokens";

const STATUS_COLOR = {
  COMMITTED: "success", ROLLED_BACK: "error", ERROR: "error", PENDING_TX: "warning",
  UNTRACKED_TX: "default", UNKNOWN_INTERRUPTED: "warning",
};
const TIME = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
});

function toParams(query) {
  const params = new URLSearchParams();
  for (const key of ["type", "status", "user", "q"]) if (query[key]) params.set(key, query[key]);
  if (query.page > 1) params.set("page", String(query.page));
  if (query.size !== 50) params.set("size", String(query.size));
  return params;
}

export default function AuditLog({ initial, endpoint, types, statuses, pageSizes }) {
  const [data, setData] = useState(initial);
  const [query, setQuery] = useState({ ...initial.query, page: initial.page, size: initial.size });
  const [text, setText] = useState(initial.query.q);
  const [user, setUser] = useState(initial.query.user);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [tick, setTick] = useState(0);
  const first = useRef(true);

  useEffect(() => {
    if (text === query.q && user === query.user) return undefined;
    const timer = setTimeout(() => setQuery((q) => ({ ...q, q: text, user, page: 1 })), 350);
    return () => clearTimeout(timer);
  }, [text, user, query.q, query.user]);

  useEffect(() => {
    if (first.current) {
      first.current = false;
      return undefined;
    }
    const params = toParams(query);
    window.history.replaceState(null, "", `${window.location.pathname}${params.size ? `?${params}` : ""}`);
    const ask = new URLSearchParams(params);
    ask.set("size", String(query.size));
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    getJSON(`${endpoint}?${ask}`, ctrl.signal)
      .then(setData)
      .catch((err) => err.name !== "AbortError" && setError("The audit log could not be loaded."))
      .finally(() => !ctrl.signal.aborted && setLoading(false));
    return () => ctrl.abort();
  }, [query, endpoint, tick]);

  const columns = [
    { field: "id", headerName: "ID", width: 100 },
    { field: "at", headerName: "Executed at", width: 170, valueFormatter: (v) => TIME.format(new Date(v)) },
    { field: "user", headerName: "User ID", width: 90, valueFormatter: (v) => v ?? "—" },
    { field: "type", headerName: "Type", width: 90 },
    {
      field: "status", headerName: "Status", width: 160,
      renderCell: ({ value }) => (
        <Chip size="small" label={value} color={STATUS_COLOR[value] ?? "default"}
              variant={value === "ERROR" || value === "ROLLED_BACK" ? "filled" : "outlined"} />
      ),
    },
    { field: "params", headerName: "Params", width: 80, type: "number" },
    { field: "ms", headerName: "ms", width: 80, type: "number", valueFormatter: (v) => (v === null ? "—" : v.toFixed(1)) },
    {
      field: "sql", headerName: "SQL template", flex: 1, minWidth: 320,
      renderCell: ({ value }) => (
        <Tooltip title={<code style={{ whiteSpace: "pre-wrap" }}>{value}</code>} placement="bottom-start">
          <code className="truncate text-xs">{value}</code>
        </Tooltip>
      ),
    },
  ].map((c) => ({ ...c, sortable: false }));

  const select = (key, label, options) => (
    <TextField select size="small" label={label} value={query[key]} sx={{ minWidth: 150 }}
      onChange={(e) => setQuery((q) => ({ ...q, [key]: e.target.value, page: 1 }))}>
      <MenuItem value="">All</MenuItem>
      {options.map((o) => <MenuItem key={o} value={o}>{o}</MenuItem>)}
    </TextField>
  );

  return (
    <div className="space-y-4">
      <div className="card">
        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-semibold text-slate-900">Statements per minute, last hour</h2>
          <span className="text-sm text-slate-500">
            {formatInt(data.minutes.reduce((s, m) => s + m.count, 0))} statements ·{" "}
            {formatInt(data.minutes.reduce((s, m) => s + m.failed, 0))} failed or rolled back
          </span>
        </div>
        {data.minutes.length ? (
          <Column
            data={data.minutes.flatMap((m) => [
              { minute: m.minute, kind: "OK", n: m.count - m.failed },
              { minute: m.minute, kind: "Failed / rolled back", n: m.failed },
            ])}
            xField="minute" yField="n" colorField="kind" stack height={160}
            scale={{ color: { range: [tokens.brand[600], tokens.status.danger] } }}
            axis={{ x: { labelAutoHide: true }, y: { labelFormatter: (v) => formatInt(v) } }}
            legend={{ color: { position: "top", layout: { justifyContent: "flex-start" } } }}
          />
        ) : (
          <p className="text-sm text-slate-500">No statements in the last hour.</p>
        )}
      </div>
      <Box sx={{ display: "flex", flexWrap: "wrap", gap: 1.5, alignItems: "center" }}>
        {select("type", "Type", types)}
        {select("status", "Status", statuses)}
        <TextField size="small" label="User ID" value={user} sx={{ width: 120 }}
          onChange={(e) => setUser(e.target.value.replace(/\D/g, "").slice(0, 12))}
          slotProps={{ htmlInput: { inputMode: "numeric" } }} />
        <TextField size="small" label="SQL contains" value={text} sx={{ flex: "1 1 220px" }}
          onChange={(e) => setText(e.target.value.slice(0, 100))} />
        <Button variant="outlined" onClick={() => setTick((t) => t + 1)}>Refresh</Button>
      </Box>
      {error && <Alert severity="error">{error}</Alert>}
      <div className="card overflow-hidden p-0">
        <DataGrid
          rows={data.rows}
          columns={columns}
          rowCount={data.total}
          loading={loading}
          autoHeight
          density="compact"
          paginationMode="server"
          paginationModel={{ page: data.page - 1, pageSize: query.size }}
          onPaginationModelChange={(m) => setQuery((q) => ({ ...q, page: m.page + 1, size: m.pageSize }))}
          pageSizeOptions={pageSizes}
          disableColumnMenu
          disableColumnFilter
          disableRowSelectionOnClick
          localeText={{ noRowsLabel: "No statements match these filters." }}
          sx={{
            border: 0,
            "& .MuiDataGrid-columnHeaderTitle": { fontWeight: 600, fontSize: 12, color: "text.secondary" },
            "& .MuiDataGrid-cell:focus, & .MuiDataGrid-columnHeader:focus": { outline: "none" },
          }}
        />
      </div>
    </div>
  );
}
