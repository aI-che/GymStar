// Same-origin JSON GET for islands. Session cookie only; read endpoints need no CSRF token.
export async function getJSON(url, signal) {
  const res = await fetch(url, {
    signal,
    credentials: "same-origin",
    headers: { Accept: "application/json", "X-Requested-With": "fetch" },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}
