// Members directory (docs/15 §6, U4): MUI Data Grid with server-side search, state filter,
// sorting and paging. The server renders the same list without JavaScript; this island reads
// /staff/api/members/ (same guard and audit as the page) and keeps the URL in step, so a
// reload or a shared link shows the same view.
import { useEffect, useRef, useState } from "react";
import { DataGrid } from "@mui/x-data-grid";
import Alert from "@mui/material/Alert";
import Avatar from "@mui/material/Avatar";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import InputAdornment from "@mui/material/InputAdornment";
import Link from "@mui/material/Link";
import Tab from "@mui/material/Tab";
import Tabs from "@mui/material/Tabs";
import TextField from "@mui/material/TextField";
import SearchIcon from "@mui/icons-material/Search";
import { getJSON } from "../lib/http";
import { formatInt } from "../lib/format";
import { tokens } from "../theme/tokens";

const STATUS = {
  Active: { label: "Active", color: "success" },
  Frozen: { label: "Frozen", color: "info" },
  Pending: { label: "Pending", color: "warning" },
  Upcoming: { label: "Starts later", color: "primary" },
  Expired: { label: "Expired", color: "default" },
  None: { label: "No membership", color: "default" },
};
const DATE = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric" });
const formatDate = (iso) => (iso ? DATE.format(new Date(`${iso}T00:00:00`)) : "—");
const SORTABLE = new Set(["name", "ends", "joined"]);

function daysLeft(row) {
  if (row.days_left === null) return "";
  if (row.days_left === 0) return "ends today";
  return `${row.days_left} day${row.days_left === 1 ? "" : "s"} left`;
}

function toParams(query) {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.state !== "all") params.set("state", query.state);
  if (query.sort !== "name" || query.dir !== "asc") {
    params.set("sort", query.sort);
    params.set("dir", query.dir);
  }
  if (query.page > 1) params.set("page", String(query.page));
  if (query.size !== 25) params.set("size", String(query.size));
  return params;
}

export default function MembersGrid({ initial, states, pageSizes, endpoint, memberUrl }) {
  const [data, setData] = useState(initial);
  const [query, setQuery] = useState({ ...initial.query, page: initial.page, size: initial.size });
  const [text, setText] = useState(initial.query.q);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const first = useRef(true);
  const urlFor = (id) => memberUrl.replace(/\/0\/$/, `/${id}/`);

  // Search as you type, 300 ms after the last key.
  useEffect(() => {
    if (text === query.q) return undefined;
    const timer = setTimeout(() => setQuery((q) => ({ ...q, q: text, page: 1 })), 300);
    return () => clearTimeout(timer);
  }, [text, query.q]);

  useEffect(() => {
    if (first.current) {
      first.current = false; // the server already rendered this view
      return undefined;
    }
    const params = toParams(query);
    window.history.replaceState(null, "", `${window.location.pathname}${params.size ? `?${params}` : ""}`);
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    const ask = new URLSearchParams(params);
    ask.set("size", String(query.size));
    getJSON(`${endpoint}?${ask}`, ctrl.signal)
      .then(setData)
      .catch((err) => {
        if (err.name !== "AbortError") setError("The member list could not be loaded. Try again.");
      })
      .finally(() => !ctrl.signal.aborted && setLoading(false));
    return () => ctrl.abort();
  }, [query, endpoint]);

  const columns = [
    {
      field: "name", headerName: "Member", flex: 1.3, minWidth: 210,
      renderCell: ({ row }) => (
        <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, height: "100%" }}>
          <Avatar sx={{ width: 32, height: 32, fontSize: 13, fontWeight: 600,
                        bgcolor: tokens.brand[100], color: tokens.brand[700] }}>{row.initials}</Avatar>
          <Link href={urlFor(row.id)} underline="hover" fontWeight={500}>{row.name}</Link>
        </Box>
      ),
    },
    { field: "email", headerName: "E-mail", flex: 1.3, minWidth: 220 },
    { field: "phone", headerName: "Phone", width: 140, valueFormatter: (v) => v || "—" },
    {
      field: "status", headerName: "Membership", width: 150,
      renderCell: ({ value }) => {
        const s = STATUS[value] ?? { label: value, color: "default" };
        return <Chip size="small" label={s.label} color={s.color} variant={s.color === "default" ? "outlined" : "filled"} />;
      },
    },
    { field: "plan", headerName: "Plan", width: 110, valueFormatter: (v) => v || "—" },
    {
      field: "ends", headerName: "Ends", width: 170,
      renderCell: ({ row }) => (
        <Box sx={{ display: "flex", flexDirection: "column", justifyContent: "center", height: "100%", lineHeight: 1.3 }}>
          <div>{formatDate(row.ends)}</div>
          {row.ends && (
            <Box component="div" sx={{ fontSize: 12, color: row.days_left < 7 && !row.renewed ? "warning.main" : "text.secondary" }}>
              {row.renewed ? "renewed" : daysLeft(row)}
            </Box>
          )}
        </Box>
      ),
    },
    { field: "joined", headerName: "Joined", width: 130, valueFormatter: (v) => formatDate(v) },
  ].map((c) => ({ ...c, sortable: SORTABLE.has(c.field) }));

  return (
    <div>
      <Box sx={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 2, mb: 2 }}>
        <Tabs
          value={query.state}
          onChange={(_, state) => setQuery((q) => ({ ...q, state, page: 1 }))}
          variant="scrollable"
          allowScrollButtonsMobile
          aria-label="Membership state"
          sx={{ minHeight: 40, maxWidth: "100%" }}
        >
          {Object.entries(states).map(([key, label]) => (
            <Tab
              key={key}
              value={key}
              sx={{ minHeight: 40, px: 1.5 }}
              label={
                <span>
                  {label}{" "}
                  <Box component="span" sx={{ color: "text.secondary", fontSize: 12, fontVariantNumeric: "tabular-nums" }}>
                    {formatInt(data.counts?.[key] ?? 0)}
                  </Box>
                </span>
              }
            />
          ))}
        </Tabs>
        <TextField
          size="small"
          type="search"
          value={text}
          onChange={(e) => setText(e.target.value.slice(0, 100))}
          placeholder="Name, e-mail or phone"
          sx={{ width: { xs: "100%", sm: 300 }, bgcolor: "background.paper" }}
          slotProps={{
            htmlInput: { "aria-label": "Search members", maxLength: 100 },
            input: { startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> },
          }}
        />
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      <div className="card overflow-hidden p-0">
        <DataGrid
          rows={data.rows}
          columns={columns}
          rowCount={data.total}
          loading={loading}
          autoHeight
          rowHeight={56}
          paginationMode="server"
          sortingMode="server"
          paginationModel={{ page: data.page - 1, pageSize: query.size }}
          onPaginationModelChange={(m) => setQuery((q) => ({ ...q, page: m.page + 1, size: m.pageSize }))}
          pageSizeOptions={pageSizes}
          sortModel={[{ field: query.sort, sort: query.dir }]}
          sortingOrder={["asc", "desc"]}
          onSortModelChange={(m) => setQuery((q) => ({ ...q, sort: m[0]?.field ?? "name", dir: m[0]?.sort ?? "asc", page: 1 }))}
          onRowClick={({ id }, event) => {
            if (!event.target.closest("a")) window.location.assign(urlFor(id));
          }}
          disableColumnMenu
          disableColumnFilter
          disableRowSelectionOnClick
          localeText={{ noRowsLabel: "No members match. Try another search or state." }}
          sx={{
            border: 0,
            "& .MuiDataGrid-row": { cursor: "pointer" },
            "& .MuiDataGrid-columnHeaderTitle": { fontWeight: 600, fontSize: 12, color: "text.secondary" },
            "& .MuiDataGrid-cell:focus, & .MuiDataGrid-columnHeader:focus": { outline: "none" },
            "& .MuiDataGrid-cell:focus-visible": { outline: `2px solid ${tokens.brand[600]}`, outlineOffset: -2 },
          }}
        />
      </div>
    </div>
  );
}
