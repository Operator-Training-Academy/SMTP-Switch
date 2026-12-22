# Connecting applications

Use the PostgreSQL base (`docker-compose.yml`) or SQLite base (`compose.sqlite.yml`)
and append the overrides you need to `COMPOSE_FILE` in `.env`. Examples use Linux
path separators. All clients share the same SMTP listener and TLS policy.

| Scenario | COMPOSE_FILE | Client endpoint |
|---|---|---|
| Applications and proxy share a Docker network | `docker-compose.yml:compose.proxy.yml` | `smtp-switch:2525` |
| Separate application network | `docker-compose.yml:compose.proxy.yml:compose.smtp-network.yml` | `smtp-switch:2525` on `SMTP_NETWORK` |
| Same host, published ports | `compose.sqlite.yml:compose.ports.yml` | `127.0.0.1:2525`, dashboard `http://127.0.0.1:8080` |
| Mixed Docker and LAN | `docker-compose.yml:compose.proxy.yml:compose.ports.yml:compose.tls.yml` | Docker alias and external hostname with their respective ports |

Set `PROXY_NETWORK` and/or `SMTP_NETWORK` to existing user-defined networks. Attach
the clients to the desired network in their Compose projects. Set `SMTP_ALLOWED_IPS`
to a quoted JSON array of client CIDRs, for example `'["172.23.0.0/16"]'`. Determine
the actual subnet with `docker network inspect NETWORK --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}'`.
The default allows only loopback. Previously saved dashboard allowlists take precedence;
review **Settings → Network & connectivity** after an upgrade. Network membership alone
does not isolate ports. All attached containers may reach the web and SMTP listeners.

For Nginx Proxy Manager, create a proxy host forwarding to `http://smtp-switch:8080`,
preserve the Host header, enable HTTPS and Force SSL, and set `WEB_PUBLIC_ORIGIN` to
the exact browser origin, e.g. `https://smtp-admin.example.com`. SMTP clients connect
directly to the gateway. Restrict access to the dashboard and metrics at the proxy.

For a separate dashboard and SMTP network, append both `compose.proxy.yml` and
`compose.smtp-network.yml`. The proxy override attaches only the `smtp-switch` service
to `PROXY_NETWORK`; it does not advertise `SMTP_HOSTNAME` there. The SMTP-network
override attaches the service to `SMTP_NETWORK` and advertises `SMTP_HOSTNAME` only on
that network. This lets NPM reach `smtp-switch:8080` while application containers use
the SMTP hostname only inside the SMTP network. Set `SMTP_ALLOWED_IPS` to the actual
SMTP-network subnet, not the proxy-network subnet.

`SMTP_PORT` is the listener port. The ports override maps `SMTP_BIND_ADDRESS` and
`SMTP_EXTERNAL_PORT` to that listener. Set `SMTP_EXTERNAL_HOST` to a reachable DNS name.
For example bind to a private LAN address, publish port 587 and keep `WEB_BIND_ADDRESS`
on loopback. `WEB_EXTERNAL_PORT` defaults to 8080. Restrict remote access by firewall.
In **Applications**, choose Docker, host, LAN, remote or custom. Guide settings only
describe the connection; they never publish ports or create DNS records.

## STARTTLS

Append `compose.tls.yml` and set `SMTP_CERT_PATH` to a directory containing only
the selected full chain and unencrypted private key, readable by UID 10001. For
NPM export the individual certificate and key, dereferencing Let's Encrypt symlinks.
Keep the key restricted. Renew it externally. Set `SMTP_HOSTNAME` to a certificate SAN
such as `smtp.example.com`; the network overrides add this as an alias. Use a matching
name for external clients too. Require TLS with `SMTP_TLS_REQUIRED=true` (default).
The server validates the key, dates and listener hostname, and clients must trust
the issuing CA. TLS 1.2 or newer is supported. New connections pick up valid replacement
files after `SMTP_TLS_CHECK_INTERVAL` seconds or **Settings → Validate & reload**.
Invalid replacements leave the previous certificate loaded. Expiry warnings appear
in Overview and Settings. No implicit TLS listener is provided.

For native installs use `smtp-switch -c config.yaml` with the [example](examples/config.example.yaml).
Configure `ingress.host`, `port`, `hostname`, `public_host`, `allowed_ips`, and `tls`
directly. Export the session and master keys in the process environment. Set `ingress.hostname`
or `public_host` to the certificate DNS name. Docker overrides do not apply.
