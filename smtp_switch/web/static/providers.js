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

const webhookGuides = {
  sendpulse: ['https://sendpulse.com/knowledge-base/app-directory/outgoing-webhooks#add-headers',
    'SendPulse → Account settings → Webhooks → Add webhook. Paste the public HTTPS URL. Under Additional headers → Add header, copy the name into Name and the secret into Value. SendPulse sets X-Signature automatically. Select events under SMTP, save, then use Edit → Test request.'],
  brevo: ['https://developers.brevo.com/docs/how-to-use-webhooks',
    'Brevo → Integrations → Webhooks. Add a transactional webhook, select individual events and copy the name and value into a custom header.'],
  onesignal: ['https://documentation.onesignal.com/docs/en/event-streams',
    'OneSignal → Data → Event Streams. Create a stream for email events. Add the custom header and include the message ID and event type in the JSON body.'],
  smtp2go: ['https://developers.smtp2go.com/docs/setup-a-webhook',
    'SMTP2GO → Settings → Webhooks. Choose JSON. For a full Authorization header use Copy header value. For a token-only field use Copy token.'],
  mailjet: ['https://dev.mailjet.com/docs/email-api/webhooks/webhooks-overview',
    'Mailjet → Account preferences → Event Tracking. Configure the HTTPS callback for each event. Use HTTP Basic with the username and password shown here.'],
  postmark: ['https://postmarkapp.com/developer/webhooks/webhooks-overview',
    'Postmark → Server → Message Stream → Webhooks. Enter the Basic credentials and test the saved SMTP-Switch endpoint. Expect HTTP 200.'],
  mailtrap: ['https://docs.mailtrap.io/general/webhooks#webhook-signature-verification',
    'Mailtrap → Webhooks → Email Live Sending. Choose JSON, the sending stream and domain. Copy the signing secret from the webhook details.'],
  mailersend: ['https://developers.mailersend.com/api/v1/account/webhooks#url-validation',
    'Save tracking here first. In MailerSend → Email → Domains → Manage → Webhooks, add the public HTTPS URL, select activity events and save. MailerSend tests the URL automatically. Reopen this editor, paste the individual Signing Secret from MailerSend and save again.'],
  ahasend: ['https://ahasend.com/docs/api-reference/webhooks/security',
    'AhaSend → Webhooks → Add Webhook. Subscribe to transactional events. Paste the complete secret including aha-whsec-. Forward webhook-id and webhook-timestamp with the signature.'],
  resend: ['https://resend.com/docs/webhooks/verify-webhooks-requests',
    'Resend → Webhooks → Add Webhook. Select email events. Paste the full Svix signing secret including whsec_. Forward svix-id and svix-timestamp with the signature.'],
  mailgun: ['https://documentation.mailgun.com/docs/mailgun/user-manual/webhooks/securing-webhooks',
    'Choose the correct US or EU region. Copy the Webhook Signing Key from Settings → API Security. Mailgun sends the signature in the JSON body.'],
  maileroo: ['https://maileroo.com/docs/api-reference/emails/webhooks',
    'Maileroo → Events. Add the public HTTPS URL, then paste the shared secret here. Maileroo signs each JSON body with HMAC-SHA256 in x-maileroo-signature.'],
};
let storedWebhookSecret = false;
function randomKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(24)),
    byte => byte.toString(16).padStart(2, '0')).join('');
}
function renderTracking() {
  const section = editor.querySelector('#tracking-fields');
  const adapter = adapterValue();
  const spec = apiSpecs[adapter] || {};
  const polling = spec.polling && fields.transport.value.includes('api');
  const supported = spec.webhook || polling;
  section.hidden = !editing && !adapter;
  editor.querySelector('#tracking-toggle').hidden = !supported;
  if (!supported) fields.track_delivery.checked = false;
  const active = spec.webhook && fields.track_delivery.checked;
  editor.querySelector('#webhook-settings').hidden = !active;
  const note = editor.querySelector('#tracking-note');
  const mode = spec.webhook ? (polling ? 'Webhook + API fallback' : 'Webhook only') : 'Polling only';
  note.textContent = supported ? mode + (adapter === 'elasticemail' ? ' · Requires ViewReports permission.' : '')
    : 'Provider tracking is unavailable for this connection. SMTP-Switch still records submissions.';
  const signedPending = active && spec.webhook && spec.webhook[0] === 'signature';
  fields.webhook_secret.required = active && !storedWebhookSecret && !signedPending;
  fields.webhook_secret.disabled = !active;
  if (!active) return;
  editor.querySelector('#mailersend-validation').hidden = adapter !== 'mailersend';
  const [method, header] = spec.webhook;
  const signed = method === 'signature';
  const basic = method === 'basic';
  const bearer = method === 'bearer';
  if (!fields.webhook_id.value) fields.webhook_id.value = randomKey();
  if (!signed && !storedWebhookSecret && !fields.webhook_secret.value) fields.webhook_secret.value = randomKey();
  fields.webhook_secret.placeholder = storedWebhookSecret ? 'Stored securely · leave blank to keep'
    : signed ? 'Save first, create the provider webhook, then paste the signing secret' : '';
  fields.hook_name.value = header;
  editor.querySelector('#hook-method').textContent = {
    custom: 'Custom HTTP header', bearer: 'Bearer token', basic: 'HTTP Basic', signature: 'Provider signature',
  }[method];
  editor.querySelector('#hook-name-label').textContent = signed
    ? (adapter === 'mailgun' ? 'Signature field in JSON' : 'Signature header (set automatically)') : 'Header name';
  editor.querySelector('#hook-value-label').textContent = signed ? 'Signing secret from provider'
    : basic ? 'Basic password' : bearer ? 'Token (without Bearer)' : 'Header value (webhook secret)';
  if (adapter === 'mailersend') {
    editor.querySelector('#hook-hint').textContent = storedWebhookSecret
      ? 'Leave blank to keep your stored MailerSend signing secret. URL tests use a separate key automatically.'
      : 'Save with the secret blank to register the URL. Paste the individual MailerSend signing secret after registration to receive live events.';
  } else editor.querySelector('#hook-hint').textContent = signed
    ? (storedWebhookSecret
      ? 'Paste the provider-issued secret here. The provider generates a new signature for each request.'
      : 'Save tracking to create the webhook URL. Until the signing secret is pasted, the endpoint answers success and records nothing.')
    : (basic ? 'Use username smtp-switch. Copy header value includes Basic and the encoded credentials.'
      : bearer ? 'Copy header value includes the Bearer prefix.' : 'Paste the value exactly as shown, without Bearer.')
      + ' Copy new credentials before saving. Stored values cannot be displayed again.';
  editor.querySelector('#copy-header').hidden = signed;
  editor.querySelector('#rotate-secret').hidden = signed;
  editor.querySelector('#copy-secret').hidden = signed;
  editor.querySelector('#copy-secret').textContent = 'Copy header value';
  editor.querySelector('#copy-raw').hidden = !basic && !bearer;
  editor.querySelector('#copy-raw').textContent = basic ? 'Copy password' : 'Copy token';
  editor.querySelector('#hook-user').hidden = !basic;
  const [url, steps] = webhookGuides[adapter];
  editor.querySelector('#hook-docs').href = url;
  editor.querySelector('#hook-steps').textContent = steps;
  fields.webhook_secret.oninput();
  const id = fields.webhook_id.value;
  fields.webhook_url.value = id && fields.slug.value
    ? `${location.origin}/webhooks/${fields.slug.value}/${id}` : 'Save the provider to create the webhook URL.';
  editor.querySelector('#copy-webhook').disabled = !fields.slug.value;
}

function renderTransport() {
  let method = fields.transport.value;
  const adapter = adapterValue();
  const one = adapter === 'onesignal';
  const spec = apiSpecs[adapter] || {};
  const webhookOnly = !!spec.webhook_only;
  for (const option of fields.transport.options) {
    option.disabled = option.value.includes('api') && (!adapter || webhookOnly);
  }
  if ((method.includes('api') && !adapter) || webhookOnly) method = fields.transport.value = 'smtp';
  for (const [id, enabled] of [['api-fields',method.includes('api')],['smtp-fields',method.includes('smtp')],['onesignal-fields',one]]) {
    const section = editor.querySelector('#' + id);
    section.disabled = section.hidden = !enabled;
  }
  const discovered = adapter === 'discovered';
  const approved = discoveredApi?.state === 'approved';
  renderRegions(spec);
  editor.querySelector('#api-provider').hidden = !adapter || webhookOnly;
  editor.querySelector('#api-provider').textContent = adapter && !webhookOnly ? `Provider API: ${adapter.toUpperCase()}` : '';
  editor.querySelector('#api-url').textContent = adapter === 'demo'
    ? 'Simulator only. Enter a scenario as the key: accept, deny, throttle, quota, reject, partial, error or timeout.'
    : endpointPreview(spec) + (spec.token_endpoint ? ` · Token URL: ${spec.token_endpoint}` : '');
  const lifecycle = editor.querySelector('#api-lifecycle');
  lifecycle.hidden = !discovered;
  lifecycle.textContent = discovered
    ? `Discovered contract is ${discoveredApi?.state || 'draft'}. Save it disabled, send one real test email, approve the contract, then enable it.`
    : '';
  editor.querySelector('#probe').hidden = !method.includes('smtp');
  editor.querySelector('#probe-api').hidden = !method.includes('api') || discovered || webhookOnly;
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
fields.track_delivery.onchange = fields.slug.oninput = renderTracking;
fields.webhook_secret.oninput = () => {
  for (const id of ['copy-secret', 'copy-raw']) {
    editor.querySelector('#' + id).disabled = !fields.webhook_secret.value;
  }
};
editor.querySelector('#rotate-secret').onclick = () => {
  if (confirm('Replace the webhook secret on save? Update the provider with the new secret.')) {
    fields.webhook_secret.value = randomKey();
    renderTracking();
  }
};
function headerValue() {
  const [method] = apiSpecs[adapterValue()].webhook;
  const secret = fields.webhook_secret.value;
  if (method === 'basic') return 'Basic ' + btoa(`smtp-switch:${secret}`);
  return method === 'bearer' ? `Bearer ${secret}` : secret;
}
for (const [id, getValue] of Object.entries({
  'copy-webhook': () => fields.webhook_url.value, 'copy-header': () => fields.hook_name.value,
  'copy-secret': headerValue, 'copy-raw': () => fields.webhook_secret.value,
  'copy-user': () => fields.hook_user.value,
})) {
  editor.querySelector('#' + id).onclick = async () => {
    const value = getValue();
    try { await navigator.clipboard.writeText(value); result.textContent = 'Copied.'; }
    catch { prompt('Copy this value:', value); }
  };
}
fields.transport.onchange = () => {
  if (fields.adapter.value === 'onesignal' && fields.transport.value !== 'api') fields.adapter.value = '';
  renderTransport();
};
function adapterChanged() {
  storedWebhookSecret = fields.track_delivery.checked = false;
  fields.webhook_id.value = fields.webhook_secret.value = '';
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
  fields.transport.value = p.api_only ? 'api' : (p.adapter && apiSpecs[p.adapter]?.endpoint) ? 'api_smtp' : 'smtp';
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
  renderTracking();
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
  storedWebhookSecret = false;
  fields.webhook_id.value = fields.webhook_secret.value = '';
  editor.querySelector('#last-webhook').textContent = '';
  editor.querySelector('#last-received').textContent = '';
  editor.querySelector('#validation-status').textContent = 'Save provider to start validation';
  editor.querySelector('#last-validation').textContent = '';
  editor.querySelector('#hook-guide').open = false;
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
      fields.adapter.value = p.api?.adapter || p.tracking_adapter || '';
      fields.track_delivery.checked = p.tracking === 'auto';
      fields.webhook_id.value = p.webhook_id || '';
      storedWebhookSecret = p.tracking_ready;
      if (fields.adapter.value === 'mailersend' && p.webhook_id) {
        editor.querySelector('#validation-status').textContent = storedWebhookSecret
          ? 'Signing secret stored' : p.last_webhook_validation
            ? 'URL test received · awaiting signing secret' : 'Awaiting URL validation';
        editor.querySelector('#last-validation').textContent = 'Last URL validation: ' +
          (p.last_webhook_validation ? p.last_webhook_validation.replace('T', ' ') + ' UTC' : 'None recorded');
      }
      editor.querySelector('#last-received').textContent = 'Last webhook received: ' +
        (p.last_webhook_received ? p.last_webhook_received.replace('T', ' ') + ' UTC' : 'None recorded');
      editor.querySelector('#last-webhook').textContent = 'Last matched webhook: ' +
        (p.last_webhook ? p.last_webhook.replace('T', ' ') + ' UTC' : 'None recorded');
      if (p.smtp) {
        fields.mode.value = p.smtp.tls ? 'tls' : p.smtp.starttls ? 'starttls' : 'plain';
        if (fields.verify_cert) fields.verify_cert.checked = p.smtp.verify_cert;
        for (const key of ['host','port','timeout_seconds']) fields[key].value = p.smtp[key];
      }
      if (p.api) {
        fields.api_timeout.value = p.api.timeout_seconds;
        fields.api_domain.value = p.api.domain || '';
        fields.api_region.value = p.api.region || 'global';
        fields.api_account_id.value = p.api.account_id || '';
        fields.api_smtp_account.value = p.api.smtp_account || '';
        fields.api_stream.value = p.api.stream || '';
        fields.app_id.value = p.api.app_id || '';
        fields.consent.checked = p.api.allow_subscriptions;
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
    webhook_secret:fields.track_delivery.checked && fields.webhook_secret.value || null,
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
