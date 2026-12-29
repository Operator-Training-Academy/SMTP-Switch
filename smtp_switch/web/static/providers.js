const providerSort = document.querySelector('#provider-sort');
function sortProviders() {
  const list = document.querySelector('#provider-list');
  if (!list || !providerSort) return;
  const key = providerSort.value;
  const cards = [...list.querySelectorAll('.provider-card')];
  const value = card => {
    if (key === 'name') return card.dataset.name || '';
    if (key === 'quota') return card.dataset.quota === '' ? Number.POSITIVE_INFINITY : Number(card.dataset.quota);
    return Number(card.dataset.priority);
  };
  cards.sort((a, b) => {
    const left = value(a);
    const right = value(b);
    if (typeof left === 'string') return left.localeCompare(right) || a.id.localeCompare(b.id);
    return left - right || (a.dataset.name || '').localeCompare(b.dataset.name || '');
  });
  for (const card of cards) list.append(card);
}
if (providerSort) providerSort.onchange = sortProviders;

const editor = document.querySelector('#provider-editor');
const form = editor.querySelector('form');
const fields = form.elements;
const hint = editor.querySelector('#provider-hint');
const result = editor.querySelector('#provider-result');
const presetList = editor.querySelector('#presets');
const discovery = editor.querySelector('#discovery-results');
const discoverButton = editor.querySelector('#discover');
const apiDiscovery = editor.querySelector('#api-discovery-results');
const discoverApiButton = editor.querySelector('#discover-api');
let lookupId = 0;
function clearLookup() {
  lookupId++;
  discovery.replaceChildren();
  discoverButton.disabled = false;
  apiDiscovery.replaceChildren();
  discoverApiButton.disabled = false;
}
let editing, catalog = [], discoveredApi = null;
const apiSpecs = JSON.parse(document.querySelector('#api-specs').textContent);

const regionLabels = {global:'Global', us:'US', eu:'EU', eea:'EEA', au:'AU'};

function endpointPreview(spec) {
  let endpoint = spec?.endpoint || '';
  endpoint = endpoint.replace('{domain}', fields.api_domain.value.trim() || '<sending-domain>');
  endpoint = endpoint.replace('{account_id}', fields.api_account_id.value.trim() || '<account-id>');
  if (fields.adapter.value === 'smtp2go') {
    const region = {us:'us-api.smtp2go.com', eu:'eu-api.smtp2go.com', eea:'eu2-api.smtp2go.com', au:'au-api.smtp2go.com'}[fields.api_region.value];
    if (region) endpoint = endpoint.replace('api.smtp2go.com', region);
  }
  if (fields.adapter.value === 'mailgun' && fields.api_region.value === 'eu') endpoint = endpoint.replace('api.mailgun.net', 'api.eu.mailgun.net');
  if (fields.adapter.value === 'mailtrap') {
    if (fields.api_region.value === 'eu') endpoint = endpoint.replace('send.api.mailtrap.io', 'send.api.eu.mailtrap.io');
    if (fields.api_stream.value === 'bulk') endpoint = endpoint.replace('send.api', 'bulk.api');
  }
  return endpoint;
}

function renderRegions(spec) {
  const regions = spec.regions || (spec.region ? ['global', 'us', 'eu'] : ['global']);
  const current = fields.api_region.value;
  fields.api_region.replaceChildren();
  for (const value of regions) {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = regionLabels[value] || value;
    fields.api_region.append(option);
  }
  fields.api_region.value = regions.includes(current) ? current : regions[0];
}

function rememberDiscovered(contract) {
  discoveredApi = contract;
  if (!contract) return;
  apiSpecs.discovered = {
    endpoint: contract.endpoint,
    key: contract.auth === 'bearer' ? 'Bearer token' : 'API key',
  };
  fields.discovered_endpoint.value = contract.endpoint;
  fields.discovered_auth.value = contract.auth;
  fields.discovered_auth_header.value = contract.auth_header;
  fields.discovered_mapping.value = JSON.stringify(contract.mapping);
  fields.discovered_response_id_path.value = contract.response_id_path;
}

function apiField(row, label, active, required = false, editable = active) {
  const element = editor.querySelector('#' + row);
  const input = element.querySelector('input, select');
  element.hidden = !active;
  input.disabled = !editable;
  input.required = active && required;
  if (label) element.querySelector('span')?.replaceChildren(label);
}

function adapterValue() {
  const adapter = fields.adapter;
  if (!adapter) return '';
  if (typeof adapter.value === 'string') return adapter.value;
  return adapter.selectedOptions?.[0]?.value || '';
}

const trackingNotes = {
  elasticemail: 'Polling only. Free plans do not include webhooks. The secret is unused.',
  mailgun: 'Paste Mailgun’s Webhook Signing Key over the generated value. US and EU are separate.',
  resend: 'Paste the Svix signing secret from Resend if it will not accept this generated secret.',
  postmark: 'Postmark does not sign webhooks. Use this secret as the basic-auth password. Its test must return 200.',
  brevo: 'Brevo does not sign webhooks. Send this secret in a custom header or as the basic-auth password.',
  mailjet: 'Mailjet does not sign webhooks. Put this secret in the webhook URL as the basic-auth password.',
  onesignal: 'OneSignal does not sign webhooks. Send this secret in the Authorization header. Free streams stop at 1,000 events a month.',
  smtp2go: 'SMTP2GO does not sign webhooks. Send this secret as a bearer or basic-auth header.',
};
function renderTracking() {
  const section = editor.querySelector('#tracking-fields');
  const adapter = adapterValue();
  const supported = adapter && adapter !== 'discovered' && adapter !== 'demo';
  section.hidden = !supported;
  const note = editor.querySelector('#tracking-note');
  note.textContent = trackingNotes[adapter] || (supported
    ? 'Paste this URL and secret into the provider. Signed providers must use this secret or their own signing secret.'
    : '');
  const id = fields.webhook_id.value;
  fields.webhook_url.value = id && fields.slug.value
    ? `${location.origin}/webhooks/${fields.slug.value}/${id}` : 'Save the provider to create the webhook URL.';
}
function ensureTrackingSecret() {
  if (!fields.track_delivery.checked) return;
  if (!fields.webhook_id.value) fields.webhook_id.value = crypto.randomUUID().replace(/-/g, '');
  if (!fields.webhook_secret.value) fields.webhook_secret.value = crypto.randomUUID().replace(/-/g, '');
  renderTracking();
}

function renderTransport() {
  let method = fields.transport.value;
  const adapter = adapterValue();
  const one = adapter === 'onesignal';
  for (const option of fields.transport.options) {
    option.disabled = option.value.includes('api') && !adapter;
  }
  if (method.includes('api') && !adapter) method = fields.transport.value = 'smtp';
  for (const [id, enabled] of [['api-fields',method.includes('api')],['smtp-fields',method.includes('smtp')],['onesignal-fields',one]]) {
    const section = editor.querySelector('#' + id);
    section.disabled = section.hidden = !enabled;
  }
  const spec = apiSpecs[adapter] || {};
  const discovered = adapter === 'discovered';
  const approved = discoveredApi?.state === 'approved';
  renderRegions(spec);
  editor.querySelector('#api-provider').hidden = !adapter;
  editor.querySelector('#api-provider').textContent = adapter ? `Provider API: ${adapter.toUpperCase()}` : '';
  editor.querySelector('#api-url').textContent = adapter === 'demo'
    ? 'Simulator only. Enter a scenario as the key: accept, deny, throttle, quota, reject, partial, error or timeout.'
    : endpointPreview(spec) + (spec.token_endpoint ? ` · Token URL: ${spec.token_endpoint}` : '');
  const lifecycle = editor.querySelector('#api-lifecycle');
  lifecycle.hidden = !discovered;
  lifecycle.textContent = discovered
    ? `Discovered contract is ${discoveredApi?.state || 'draft'}. Save it disabled, send one real test email, approve the contract, then enable it.`
    : '';
  editor.querySelector('#probe').hidden = !method.includes('smtp');
  editor.querySelector('#probe-api').hidden = !method.includes('api') || discovered;
  fields.enabled.disabled = discovered && !approved;
  if (discovered && !approved) fields.enabled.checked = false;
  const stream = editor.querySelector('#api-stream-row input');
  if (stream) stream.placeholder = spec.stream_hint || 'optional';
  const apiActive = fields.transport.value.includes('api');
  const credentialsActive = apiActive && !fields.keep_api.checked;
  apiField('api-key-row', spec.key, apiActive, credentialsActive, credentialsActive);
  apiField('api-secret-row', spec.secret, apiActive && !!spec.secret, credentialsActive,
    credentialsActive);
  apiField('api-domain-row', 'Sending domain', apiActive && !!spec.domain, apiActive && !!spec.domain);
  apiField('api-region-row', null, apiActive && !!spec.region);
  apiField('api-account-row', spec.account, apiActive && !!spec.account, apiActive && !!spec.account);
  apiField('api-smtp-account-row', spec.smtp_account, apiActive && !!spec.smtp_account,
    apiActive && !!spec.smtp_account);
  apiField('api-stream-row', spec.stream, apiActive && !!spec.stream, false);
  renderTracking();
  result.textContent = '';
}
fields.keep_api.onchange = renderTransport;
fields.track_delivery.onchange = ensureTrackingSecret;
editor.querySelector('#copy-webhook').onclick = async () => {
  ensureTrackingSecret();
  const text = `${fields.webhook_url.value}\n${fields.webhook_secret.value}`;
  try { await navigator.clipboard.writeText(text); }
  catch { fields.webhook_secret.select(); }
};
fields.transport.onchange = () => {
  if (fields.adapter.value === 'onesignal' && fields.transport.value !== 'api') fields.adapter.value = '';
  renderTransport();
};
function adapterChanged() {
  fields.keep_api.checked = fields.consent.checked = false;
  for (const key of ['api_key','api_secret','api_domain','api_account_id','api_smtp_account','api_stream','app_id']) {
    fields[key].value = '';
  }
  if (fields.adapter.value === 'onesignal') fields.transport.value = 'api';
  renderTransport();
}
for (const name of ['api_domain', 'api_account_id', 'api_stream']) fields[name].oninput = renderTransport;
fields.api_region.onchange = renderTransport;

function slug(label) {
  return label.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 64);
}
function domainOf(text) {
  try {
    const url = new URL(text.includes('://') ? text : `https://${text}`);
    return url.username || url.password ? '' : url.hostname.replace(/\.$/, '');
  } catch { return ''; }
}
function fill(p) {
  clearLookup();
  discoveredApi = null;
  fields.display_name.value = p.label;
  fields.slug.value = slug(p.label);
  fields.host.value = p.host || '';
  fields.port.value = p.port || 587;
  fields.mode.value = p.mode || 'starttls';
  fields.transport.value = p.api_only ? 'api' : p.adapter ? 'api_smtp' : 'smtp';
  fields.adapter.value = p.adapter || '';
  fields.api_region.value = p.api_region || 'global';
  adapterChanged();
  fields.username.value = p.username || '';
  fields.password.value = '';
  hint.textContent = `${p.label} · ${p.hint || 'Verify the discovered gateway before entering credentials.'}`;
  if (p.domain) hint.textContent = `${p.local ? 'Local preset' : 'Built-in preset'} · ${hint.textContent}`;
  result.textContent = '';
}
function filterCatalog() {
  const q = fields.search.value.trim().toLowerCase();
  const domain = domainOf(q);
  const matches = catalog.filter(p => q && (p.label.toLowerCase() === q ||
    domain === p.host || domain === p.domain || domain.endsWith('.' + p.domain)));
  const exact = matches.sort((a,b) => b.domain.length - a.domain.length)[0];
  presetList.replaceChildren();
  for (const p of catalog) {
    if (!matches.includes(p) && !`${p.label} ${p.domain} ${p.host || ''}`.toLowerCase().includes(q)) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.textContent = p.label + (p.api_only ? ' · API only' : p.local ? ' · local' : '');
    button.onclick = () => fill(p);
    presetList.append(button);
  }
  if (exact) fill(exact);
  else {
    fill({label:'', host:'', port:587, mode:'starttls'});
    hint.textContent = 'Choose a preset or enter your connection settings below.';
  }
}
fields.search.oninput = filterCatalog;
fields.display_name.oninput = () => {
  if (!editing) fields.slug.value = slug(fields.display_name.value);
};
fields.keep.onchange = () => {
  fields.username.disabled = fields.password.disabled = fields.keep.checked;
};
editor.querySelector('#custom').onclick = () => {
  const host = domainOf(fields.search.value);
  fill({label:host, host, port:587, mode:'starttls', hint:'Check the submission hostname.'});
  fields.host.focus();
};
discoverButton.onclick = async () => {
  const domain = domainOf(fields.search.value);
  if (!domain) { hint.textContent = 'Enter a domain to look up.'; return; }
  const id = ++lookupId;
  discoverButton.disabled = true;
  discovery.textContent = `Checking published settings for ${domain}…`;
  try {
    const p = await api('/discover?domain=' + encodeURIComponent(domain));
    if (lookupId !== id) return;
    discovery.replaceChildren();
    for (const check of p.checks) {
      const line = document.createElement('div');
      line.textContent = `${check.source} · ${check.domain} — ${check.status}`;
      discovery.append(line);
    }
    const summary = document.createElement('p');
    discovery.append(summary);
    if (p.host) {
      const auth = p.authentication?.length ? ` · Authentication: ${p.authentication.join(', ')}` : '';
      summary.textContent = `${p.host}:${p.port} · ${p.mode === 'tls' ? 'Implicit TLS' : 'STARTTLS'}${auth}`;
      const use = document.createElement('button');
      use.type = 'button';
      use.className = 'btn';
      use.textContent = 'Use settings';
      use.onclick = () => fill({...p, hint:`${p.source} · Verify this gateway before entering credentials.`});
      discovery.append(use);
    } else summary.textContent = 'No secure SMTP settings found. Enter your gateway manually.';
  } catch (e) {
    if (lookupId === id) discovery.textContent = e.message;
  } finally {
    if (lookupId === id) discoverButton.disabled = false;
  }
};
discoverApiButton.onclick = async () => {
  const url = fields.search.value.trim();
  if (!url) { hint.textContent = 'Enter a provider website or OpenAPI URL to inspect.'; return; }
  discoverApiButton.disabled = true;
  apiDiscovery.textContent = 'Looking for a public OpenAPI document…';
  try {
    const discovered = await api('/discover-api?url=' + encodeURIComponent(url));
    apiDiscovery.replaceChildren();
    for (const check of discovered.checks) {
      const line = document.createElement('div');
      line.textContent = `${check.source} · ${check.status}`;
      apiDiscovery.append(line);
    }
    for (const operation of discovered.operations || []) {
      const use = document.createElement('button');
      use.type = 'button';
      use.className = 'btn';
      use.textContent = `Use API draft: ${operation.label}`;
      use.onclick = () => {
        fields.adapter.value = 'discovered';
        fields.transport.value = 'api';
        fields.display_name.value ||= 'Discovered API';
        fields.slug.value ||= slug(fields.display_name.value);
        rememberDiscovered({...operation, state:'draft'});
        adapterChanged();
        hint.textContent = `Draft from ${discovered.source}. Save it disabled. Testing sends one real email.`;
      };
      apiDiscovery.append(use);
    }
  } catch (e) {
    apiDiscovery.textContent = e.message;
  } finally {
    discoverApiButton.disabled = false;
  }
};
async function openProvider(name) {
  editing = name;
  discoveredApi = null;
  form.reset();
  hint.textContent = result.textContent = '';
  editor.querySelector('#editor-title').textContent = name ? 'Edit provider' : 'Add provider';
  fields.slug.readOnly = editor.querySelector('#choose-provider').hidden = !!name;
  editor.querySelector('#keep-row').hidden = true;
  editor.querySelector('#keep-api-row').hidden = true;
  try {
    if (name) {
      const p = await api(`/providers/${name}`);
      fields.slug.value = name;
      fields.display_name.value = p.display_name || name;
      fields.priority.value = p.priority;
      fields.enabled.checked = p.enabled;
      fields.unit.value = p.quota_unit;
      fields.transport.value = p.transport;
      if (p.smtp) {
        fields.mode.value = p.smtp.tls ? 'tls' : p.smtp.starttls ? 'starttls' : 'plain';
        if (fields.verify_cert) fields.verify_cert.checked = p.smtp.verify_cert;
        for (const key of ['host','port','timeout_seconds']) fields[key].value = p.smtp[key];
      }
      if (p.api) {
        fields.adapter.value = p.api.adapter;
        fields.api_timeout.value = p.api.timeout_seconds;
        fields.api_domain.value = p.api.domain || '';
        fields.api_region.value = p.api.region || 'global';
        fields.api_account_id.value = p.api.account_id || '';
        fields.api_smtp_account.value = p.api.smtp_account || '';
        fields.api_stream.value = p.api.stream || '';
        fields.app_id.value = p.api.app_id || '';
        fields.consent.checked = p.api.allow_subscriptions;
        fields.track_delivery.checked = p.tracking === 'auto';
        fields.webhook_id.value = p.webhook_id || '';
        if (p.api.discovered) rememberDiscovered(p.api.discovered);
        fields.keep_api.checked = true;
        editor.querySelector('#keep-api-row').hidden = false;
      }
      for (const [k,v] of Object.entries(p.limits)) fields[k].value = v ?? '';
      fields.keep.checked = p.authenticated;
      editor.querySelector('#keep-row').hidden = !p.authenticated;
    } else {
      catalog = await api('/catalog');
      filterCatalog();
    }
    fields.keep.onchange();
    renderTransport();
    editor.showModal();
    editor.scrollTop = 0;
  } catch (e) { alert(e.message); }
}
editor.onclose = () => { clearLookup(); form.reset(); };

function payload() {
  const transport = fields.transport.value;
  const smtp = transport.includes('smtp');
  const useApi = transport.includes('api');
  const one = fields.adapter.value === 'onesignal';
  const limits = {};
  const reset = fields.month_reset_day.value;
  limits.month_reset_day = reset === 'last' ? reset : Number(reset);
  for (const k of ['per_day','per_month','per_hour','per_minute','per_second','max_concurrent']) {
    limits[k] = Number(fields[k].value) || null;
  }
  return JSON.stringify({
    name:fields.slug.value, display_name:fields.display_name.value.trim(),
    priority:Number(fields.priority.value),
    enabled:fields.adapter.value === 'discovered' && discoveredApi?.state !== 'approved'
      ? false : fields.enabled.checked,
    transport, quota_unit:fields.unit.value, limits, preset_domain:smtp && fields.preset.value.trim() || null,
    keep_credentials:smtp && fields.keep.checked, keep_api_key:useApi && fields.keep_api.checked,
    api:useApi ? {adapter:fields.adapter.value, key:fields.keep_api.checked ? 'stored' : fields.api_key.value,
      secret:fields.keep_api.checked ? 'stored' : fields.api_secret.value || null,
      domain:fields.api_domain.value.trim() || null, region:fields.api_region.value,
      account_id:fields.api_account_id.value.trim() || null,
      smtp_account:fields.api_smtp_account.value.trim() || null,
      stream:fields.api_stream.value.trim() || null,
      discovered:fields.adapter.value === 'discovered' ? discoveredApi : null,
      app_id:one ? fields.app_id.value : null, allow_subscriptions:one && fields.consent.checked,
      timeout_seconds:Number(fields.api_timeout.value)} : null,
    tracking:fields.track_delivery.checked ? 'auto' : 'off',
    tracking_adapter:fields.adapter.value || null,
    webhook_id:fields.webhook_id.value || null,
    webhook_secret:fields.webhook_secret.value || (fields.track_delivery.checked ? 'stored' : null),
    smtp:smtp ? {host:fields.host.value.trim(),port:Number(fields.port.value),
      tls:fields.mode.value === 'tls',starttls:fields.mode.value === 'starttls',
      timeout_seconds:Number(fields.timeout_seconds.value),verify_cert:fields.verify_cert?.checked ?? true,
      username:fields.username.value || null,password:fields.password.value || null} : null
  });
}
function tested(res) {
  if (res.api) return 'API probe succeeded. Send permissions were not tested.';
  return (res.authenticated ? 'Connected and authenticated.' : 'Connected without authentication.') + ' No email sent.';
}
async function submitProvider(test) {
  if (!form.reportValidity()) return;
  result.className = '';
  result.textContent = test ? 'Connecting…' : 'Saving…';
  const path = test ? `/provider-test?method=${test}` : editing ? `/providers/${editing}` : '/providers';
  try {
    const res = await api(path,{method: editing && !test ? 'PUT' : 'POST',body:payload()});
    if (test) result.textContent = tested(res);
    else location.reload();
  } catch (e) { result.textContent = e.message; result.className = 'error'; }
}
form.onsubmit = ev => { ev.preventDefault(); submitProvider(false); };
editor.querySelector('#probe').onclick = () => submitProvider('smtp');
editor.querySelector('#probe-api').onclick = () => submitProvider('api');
async function manageProvider(name, action, method='smtp') {
  try {
    if (action === 'delete') {
      if (!confirm(`Remove ${name}? Delivery history and quota usage will be retained.`)) return;
      await api(`/providers/${name}`,{method:'DELETE'});
    } else {
      if (action === 'import' && !confirm('Use an encrypted dashboard copy instead of YAML for this provider?')) return;
      const res = await api(`/providers/${name}/${action}?method=${method}`,{method:'POST'});
      if (action === 'test') return alert(tested(res));
    }
    location.reload();
  } catch (e) { alert(e.message); }
}

async function testDiscovered(name) {
  const recipient = prompt('Recipient address. This sends one real email now; it is not a connection probe.');
  if (!recipient) return;
  try {
    await api(`/providers/${name}/test-discovered`, {method:'POST', body:JSON.stringify({test_recipient:recipient})});
    location.reload();
  } catch (e) { alert(e.message); }
}

async function approveDiscovered(name) {
  if (!confirm('Approve this tested API contract? Editing it requires a new test.')) return;
  try {
    await api(`/providers/${name}/approve-discovered`, {method:'POST'});
    location.reload();
  } catch (e) { alert(e.message); }
}
