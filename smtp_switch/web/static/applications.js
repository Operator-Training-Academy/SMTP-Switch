const accounts = JSON.parse(document.querySelector('#account-data').textContent);
const connection = JSON.parse(document.querySelector('#connection-data').textContent);
const appDialog = document.querySelector('#application-editor');
const appForm = appDialog.querySelector('form');
const inputs = appForm.elements;
const guide = document.querySelector('#setup-guide');
const paths = new Map(Object.entries({
  'Generic SMTP': 'Open the outgoing mail or SMTP settings in your application.',
  Moodle: 'Site administration → Server → Email → Outgoing mail configuration. Enter the host and port together in SMTP hosts.',
  WordPress: 'WP Mail SMTP → Settings → General → Other SMTP. Turn on Authentication.',
  Nextcloud: 'Administration settings → Basic settings → Email server. Select SMTP and enable authentication.',
  Grafana: 'In grafana.ini, configure [smtp] and set enabled = true. Restart Grafana.',
  GitLab: 'In gitlab.rb, configure gitlab_rails SMTP settings and run gitlab-ctl reconfigure.',
  Gitea: 'In app.ini, configure [mailer] and set ENABLED = true. Restart Gitea.',
  'Home Assistant': 'Configure a notify entry with platform: smtp in configuration.yaml. Set recipient separately.',
  Proxmox: 'Datacenter → Notifications → Notification Targets → Add → SMTP. Set the destination address separately.',
  'Uptime Kuma': 'Settings → Notifications → Setup Notification → Email (SMTP). Use STARTTLS only if shown below.',
  Vaultwarden: 'Configure these environment variables and restart Vaultwarden.',
  Laravel: 'Set MAIL_MAILER=smtp in .env, then set the fields below. Refresh cached configuration.'
}));
for (const kind of paths.keys()) inputs.kind.add(new Option(kind, kind));
const accountById = id => accounts.find(a => a.id === id);
const listFields = ['sender_domains', 'allowed_ips', 'providers'];
const limitFields = ['per_day', 'per_month', 'per_minute'];
let currentApp, rotating;

function address(options) {
  const where = options.location === 'auto' ? connection.default : options.location;
  const endpoint = where === 'custom' ? {host:options.custom_host, port:options.custom_port} : connection.endpoints[where];
  let warning = '';
  if (!endpoint.host) warning = 'Set the external hostname in Settings or choose a custom connection.';
  else if (connection.loopback && where !== 'host') warning = 'The listener is bound to loopback only.';
  else if (where === 'docker' && !connection.docker) warning = 'Verify that both containers share a network and hostname.';
  else if (where !== 'docker' && connection.docker && !connection.published) warning = 'Check host port publishing before connecting.';
  else if (['lan','remote'].includes(where) && connection.published === '127.0.0.1') warning = 'Published port is restricted to localhost.';
  if (!connection.tls && where !== 'host') warning += ' Credentials will travel in plaintext. Enable STARTTLS for network access.';
  return {...endpoint, warning};
}
function locationOptions() {
  const location = inputs.location.value;
  return {location, custom_host:location === 'custom' ? inputs.custom_host.value.trim() : '',
    custom_port:location === 'custom' ? Number(inputs.custom_port.value) : null};
}
function preview() {
  const custom = inputs.location.value === 'custom';
  document.querySelector('#custom-endpoint').hidden = !custom;
  inputs.custom_host.disabled = inputs.custom_port.disabled = !custom;
  const {host, port, warning} = address(locationOptions());
  document.querySelector('#endpoint-preview').textContent = `${host || 'Host required'} · ${port || 'Port required'} · ${connection.tls ? 'STARTTLS' : 'Plaintext'} · LOGIN`;
  document.querySelector('#endpoint-warning').textContent = warning;
}
inputs.location.onchange = inputs.custom_host.oninput = inputs.custom_port.oninput = preview;

async function copySetting(button, value) {
  try {
    await navigator.clipboard.writeText(value);
    const label = button.textContent;
    button.textContent = 'Copied';
    setTimeout(() => { button.textContent = label; }, 1400);
  } catch { alert('Clipboard unavailable. Select and copy the displayed value manually.'); }
}
function generatePassword() {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  inputs.password.value = btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_');
}
document.querySelector('#generate').onclick = generatePassword;
const reveal = document.querySelector('#reveal');
reveal.onclick = () => {
  const hidden = inputs.password.type === 'password';
  inputs.password.type = hidden ? 'text' : 'password';
  reveal.textContent = hidden ? 'Hide' : 'Show';
};
inputs.username.oninput = () => { inputs.username.dataset.edited = 'yes'; };
inputs.display.oninput = () => {
  if (currentApp || inputs.username.dataset.edited) return;
  const name = inputs.display.value.toLowerCase();
  inputs.username.value = name.replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  const kind = [...paths.keys()].find(k => name.startsWith(k.toLowerCase()));
  if (kind) inputs.kind.value = kind;
};
function editApp(id, rotate = false) {
  appForm.reset();
  currentApp = accountById(id);
  rotating = rotate;
  const title = rotate ? 'Reset password' : id ? 'Edit application' : 'Add application';
  appDialog.querySelector('h2').textContent = rotate ? `${title} · ${currentApp.username}` : title;
  appForm.querySelector('[type=submit]').textContent = rotate ? title : id ? 'Save changes' : 'Create application';
  appForm.querySelector('[role=alert]').textContent = '';
  for (const section of appForm.querySelectorAll('fieldset')) {
    section.hidden = section.disabled = section.id === 'app-secret' ? !!id && !rotate : rotate;
  }
  inputs.username.readOnly = !!id;
  delete inputs.username.dataset.edited;
  inputs.password.type = 'password';
  reveal.textContent = 'Show';
  if (!id || rotate) generatePassword();
  if (id) {
    const a = currentApp;
    inputs.username.value = a.username;
    inputs.display.value = a.options.name || a.username;
    inputs.kind.value = paths.has(a.options.kind) ? a.options.kind : 'Generic SMTP';
    inputs.description.value = a.description || '';
    inputs.sender.value = a.options.sender;
    inputs.location.value = a.options.location;
    inputs.custom_host.value = a.options.custom_host;
    inputs.custom_port.value = a.options.custom_port || '';
    inputs.enabled.checked = a.enabled;
    inputs.priority.value = a.priority;
    for (const k of listFields) inputs[k].value = a.options[k].join(', ');
    for (const k of limitFields) inputs[k].value = a.options[k] ?? '';
  }
  preview();
  appDialog.showModal();
  appDialog.scrollTop = 0;
}
appDialog.onclose = () => { inputs.password.value = ''; };
appForm.onsubmit = async ev => {
  ev.preventDefault();
  const edit = currentApp && !rotating;
  const password = inputs.password.value;
  const options = {...locationOptions(), name: inputs.display.value.trim(), kind: inputs.kind.value, sender: inputs.sender.value};
  for (const k of listFields) options[k] = inputs[k].value.split(',').map(s => s.trim()).filter(Boolean);
  for (const k of limitFields) options[k] = Number(inputs[k].value) || null;
  const data = {options, enabled: inputs.enabled.checked, description: inputs.description.value, priority: Number(inputs.priority.value)};
  if (!currentApp) Object.assign(data, {username: inputs.username.value.trim(), password});
  const path = currentApp ? `/accounts/${currentApp.id}${rotating ? '/password' : ''}` : '/accounts';
  const submit = appForm.querySelector('[type=submit]');
  submit.disabled = true;
  try {
    await api(path, {method: edit ? 'PUT' : 'POST', body: JSON.stringify(rotating ? {password} : data)});
    appDialog.close();
    if (edit) location.reload();
    else showGuide(currentApp || data, password);
  } catch (e) { appForm.querySelector('[role=alert]').textContent = e.message; }
  finally { submit.disabled = false; }
};

function guideFields(a, password) {
  const {host, port, warning} = address(a.options);
  guide.querySelector('#guide-warning').textContent = warning;
  const tls = connection.tls;
  const endpoint = `${host.includes(':') ? '[' + host + ']' : host}:${port}`;
  const security = tls ? 'STARTTLS' : 'None';
  const {kind, sender} = a.options;
  const login = a.username;
  const pw = password || 'Your saved SMTP password';
  const from = sender || 'Your verified sender address';
  switch (kind) {
    case 'Moodle': return {'SMTP hosts':endpoint, 'SMTP security':tls ? 'TLS' : 'None',
      'SMTP Auth Type':'LOGIN','SMTP username':login,'SMTP password':pw,'No-reply address':from};
    case 'Grafana': return {host:endpoint, user:login, password:pw, from_address:from,
      startTLS_policy:tls ? 'MandatoryStartTLS' : 'NoStartTLS'};
    case 'Laravel': return {MAIL_HOST:host, MAIL_PORT:port, MAIL_USERNAME:login, MAIL_PASSWORD:pw,
      MAIL_ENCRYPTION:tls ? 'tls' : 'null', MAIL_FROM_ADDRESS:from};
    case 'Vaultwarden': return {SMTP_HOST:host, SMTP_PORT:port, SMTP_USERNAME:login, SMTP_PASSWORD:pw,
      SMTP_SECURITY:tls ? 'starttls' : 'off', SMTP_FROM:from};
    case 'Gitea': return {SMTP_ADDR:host, SMTP_PORT:port, USER:login, PASSWD:pw, FROM:from,
      PROTOCOL:tls ? 'smtp+starttls' : 'smtp'};
    case 'GitLab': return {smtp_enable:true,smtp_address:host,smtp_port:port,smtp_user_name:login,
      smtp_password:pw,smtp_authentication:'login',smtp_enable_starttls_auto:tls,gitlab_email_from:from};
    case 'Home Assistant': return {server:host,port,username:login,password:pw,sender:from,
      encryption:tls ? 'starttls' : 'none'};
    default: return {'SMTP host':host, 'SMTP port':port, Encryption:security, Authentication:'LOGIN',
      Username:login, Password:pw, 'From address':from};
  }
}
function showGuide(a, password) {
  const kind = a.options.kind;
  const values = guideFields(a, password);
  guide.querySelector('h2').textContent = `Set up ${a.options.name || a.username}`;
  guide.querySelector('#guide-path').textContent = paths.get(kind) || paths.get('Generic SMTP');
  const rows = guide.querySelector('#guide-values');
  rows.replaceChildren();
  const lines = [];
  for (const [label, raw] of Object.entries(values)) {
    const value = String(raw);
    const secret = /password|passwd/i.test(label);
    const row = document.createElement('div');
    const key = document.createElement('span');
    key.textContent = label;
    const text = document.createElement('code');
    text.textContent = secret && password ? '••••••••' : value;
    row.append(key, text);
    const actions = document.createElement('div');
    if (secret && password) {
      const show = document.createElement('button');
      show.className = 'link';
      show.textContent = 'Show';
      show.onclick = () => {
        const hidden = show.textContent === 'Show';
        text.textContent = hidden ? value : '••••••••';
        show.textContent = hidden ? 'Hide' : 'Show';
      };
      actions.append(show);
    }
    if ((!secret || password) && value && !value.startsWith(':') && value !== 'Your verified sender address') {
      const copy = document.createElement('button');
      copy.className = 'link';
      copy.textContent = 'Copy';
      copy.onclick = () => copySetting(copy, value);
      actions.append(copy);
      lines.push(`${label}${['Laravel','Vaultwarden'].includes(kind) ? '=' : ': '}${value}`);
    }
    row.append(actions);
    rows.append(row);
  }
  guide.querySelector('#password-note').textContent = password ?
    'Save the password now. Copy all includes the password. It cannot be shown again after you close this guide.' :
    'Use the password you saved when creating this application. If you lost it, choose Reset password on the application card.';
  const all = guide.querySelector('#copy-guide');
  all.onclick = () => copySetting(all, lines.join('\n'));
  guide.onclose = () => {
    rows.replaceChildren();
    all.onclick = guide.onclose = null;
    if (password) location.reload();
  };
  guide.showModal();
}
