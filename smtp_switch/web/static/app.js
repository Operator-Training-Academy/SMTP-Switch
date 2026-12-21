async function api(path, opts) {
  const res = await fetch("/api" + path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

async function doLogin(ev) {
  ev.preventDefault();
  const f = ev.target;
  const err = document.getElementById("err");
  err.hidden = true;
  try {
    await api(f.token ? "/setup" : "/login", {
      method: "POST",
      body: JSON.stringify(Object.fromEntries(new FormData(f))),
    });
    location.href = f.token ? "/settings" : "/";
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  }
  return false;
}

async function logout() {
  try { await api("/logout", { method: "POST" }); } catch (e) {}
  location.href = "/login";
}

function reloadSoon() { setTimeout(() => location.reload(), 250); }

async function msgAction(id, action) {
  try { await api(`/messages/${id}/${action}`, { method: "POST" }); reloadSoon(); }
  catch (e) { alert(e.message); }
}
async function msgDelete(id) {
  if (!confirm("Delete message " + id + "? This removes it and its spooled body.")) return;
  try { await api(`/messages/${id}`, { method: "DELETE" }); location.href = "/messages"; }
  catch (e) { alert(e.message); }
}
async function providerAction(name, action) {
  try { await api(`/providers/${name}/${action}`, { method: "POST" }); reloadSoon(); }
  catch (e) { alert(e.message); }
}
async function acctToggle(id) {
  try { await api(`/accounts/${id}/toggle`, { method: "POST" }); reloadSoon(); }
  catch (e) { alert(e.message); }
}
document.querySelector('#add-admin')?.addEventListener('submit', async ev => {
  ev.preventDefault();
  try {
    await api('/administrators', {
      method:'POST', body:JSON.stringify(Object.fromEntries(new FormData(ev.target)))
    });
    location.reload();
  } catch (e) { alert(e.message); }
});
async function toggleAdmin(id) {
  try { await api(`/administrators/${id}/toggle`, {method:'POST'}); location.reload(); }
  catch (e) { alert(e.message); }
}
async function acctDelete(id) {
  if (!confirm("Delete this account? Its services will no longer authenticate.")) return;
  try { await api(`/accounts/${id}`, { method: "DELETE" }); reloadSoon(); }
  catch (e) { alert(e.message); }
}

document.querySelector('#settings-form')?.addEventListener('submit', async ev => {
  ev.preventDefault();
  const body = {retry:{}, breaker:{}};
  const status = ev.target.querySelector('[role=status]');
  for (const [key, val] of new FormData(ev.target)) {
    const [section, field] = key.split('.');
    if (field) body[section][field] = Number(val);
    else if (key === 'allowed_ips') body[key] = val.split(',').map(ip => ip.trim());
    else if (['public_host', 'guide_docker_host'].includes(key)) body[key] = val.trim();
    else if (key === 'guide_port') body[key] = val ? Number(val) : null;
    else body[key] = Number(val);
  }
  try {
    await api('/settings', {method:'PUT',body:JSON.stringify(body)});
    status.textContent = 'Settings saved and applied.';
  } catch (e) { status.textContent = e.message; }
});

async function reloadCertificate() {
  try { await api('/certificate/reload', {method:'POST'}); location.reload(); }
  catch (e) { alert(e.message); }
}
