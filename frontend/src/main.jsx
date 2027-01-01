// Mounts React islands (docs/04 K43 (1)). A server-rendered element
//   <div data-island="name" data-props="json-script-id">fallback HTML</div>
// is replaced by the island; its first data comes from {{ value|json_script:"id" }}.
// Islands load lazily, so a page pays only for the islands it has.
import "@fontsource-variable/inter";

const registry = {
  "staff-overview": () => import("./islands/StaffOverview.jsx"),
  "members-grid": () => import("./islands/MembersGrid.jsx"),
  "revenue-board": () => import("./islands/RevenueBoard.jsx"),
  "audit-log": () => import("./islands/AuditLog.jsx"),
  "progress-chart": () => import("./islands/ProgressChart.jsx"),
};

function readProps(el) {
  const id = el.dataset.props;
  const source = id ? document.getElementById(id) : null;
  return source ? JSON.parse(source.textContent) : {};
}

async function mount(el) {
  const load = registry[el.dataset.island];
  if (!load) return;
  const [{ default: Island }, { createRoot }, { Providers }] = await Promise.all([
    load(),
    import("react-dom/client"),
    import("./theme/Providers.jsx"),
  ]);
  el.replaceChildren();
  createRoot(el).render(
    <Providers>
      <Island {...readProps(el)} />
    </Providers>,
  );
}

document.querySelectorAll("[data-island]").forEach((el) => {
  mount(el).catch((err) => console.error(`island ${el.dataset.island} failed`, err));
});
