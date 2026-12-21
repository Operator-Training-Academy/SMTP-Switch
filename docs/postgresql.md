# PostgreSQL deployment and SQLite migration

## Existing PostgreSQL container (default)

Use a user-defined network shared by the two Compose projects on the same Docker
host. If PostgreSQL already has a suitable network, use its name and database
service alias. Otherwise, create a network and attach the existing container:

```bash
docker network create postgres_network
docker network connect --alias smtp-db postgres_network YOUR_POSTGRES_CONTAINER
```

To keep the attachment when PostgreSQL is recreated, merge these entries into the
**database project's** Compose file, retaining its existing networks:

```yaml
services:
  postgres:
    networks:
      default: {}
      postgres_network:
        aliases: [smtp-db]
networks:
  postgres_network:
    external: true
```

In `psql` as a database administrator, create a dedicated login and database:

```sql
CREATE ROLE smtp_switch LOGIN;
\password smtp_switch
CREATE DATABASE smtp_switch OWNER smtp_switch;
```

In SMTP-Switch's `.env`, set `POSTGRES_NETWORK=postgres_network`,
`POSTGRES_HOST=smtp-db`, `POSTGRES_PORT=5432`, `POSTGRES_DB=smtp_switch`,
`POSTGRES_USER=smtp_switch` and the matching `POSTGRES_PASSWORD`. Use the container's
internal port and a unique DNS alias; `localhost` refers to SMTP-Switch itself.
No database port needs to be published. Run `docker compose up -d --wait` for a new
installation. Existing SQLite users should follow the migration instructions below.

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_SSL_MODE` | `prefer` | Tries TLS but permits plaintext. Use `verify-full` with a trusted CA and a hostname matching the server certificate. Other modes: `disable`, `allow`, `require`, `verify-ca`. |
| `POSTGRES_POOL_SIZE` | `5` | Connections retained per process. |
| `POSTGRES_MAX_OVERFLOW` | `10` | Additional concurrent connections. |
| `POSTGRES_CONNECT_TIMEOUT` | `10` | Seconds per connection attempt. |
| `POSTGRES_CONNECT_RETRIES` | `10` | Extra startup attempts for temporary availability errors; zero disables retries. Delays increase from one to five seconds. |

Authentication, missing database and migration failures stop startup. The Compose
restart policy can restart the process after exit. For standalone Python, a full
`SMTP_SWITCH_DATABASE__URL` is supported when `SMTP_SWITCH_DATABASE__HOST` is unset.

## Optional bundled PostgreSQL 18

In `docker-compose.yml`, uncomment the `postgres` service, `depends_on` and
`postgres_data` volume. Remove `- postgres_network` from the application and the
top-level `networks` block. Use `POSTGRES_HOST=postgres` and `POSTGRES_PORT=5432`.
The role and password initialize a fresh volume only. Keep the same Compose project
and volume when upgrading an existing bundled deployment. Changing `.env` does not
rotate an existing password.

## Other deployment options
- **SQLite:** `docker compose -f compose.sqlite.yml up -d --wait` uses the existing
  `/data/smtp_switch.db`. Keep the old project name and any YAML/certificate mounts.
- **Schema:** PostgreSQL runs Alembic to head before starting workers. SQLite keeps
  its create-missing-tables behavior. With `SMTP_SWITCH_DATABASE__AUTO_CREATE=false`,
  run `alembic upgrade head` yourself against the configured database before startup.

## Existing SQLite installation

Changing database settings alone starts a separate empty database. First stop
incoming traffic, finish any in-flight sends, and stop the original gateway.
Preserve the Compose project name, existing `/data` volume, SMTP master key and
spool paths. Back up the entire stopped volume, including SQLite WAL files and
message bodies. Back up secrets separately. Enable any existing YAML mounts.

With the new Compose file, keys and PostgreSQL password in place, run:

```bash
# Bundled PostgreSQL only: docker compose up -d --wait postgres
docker compose run --rm --no-deps --entrypoint smtp-switch-admin smtp-switch \
  database migrate --from-sqlite /data/smtp_switch.db
# Only after the verified import succeeds:
docker compose up -d --wait
```

The offline importer opens SQLite read-only and requires
an empty target. It checks foreign keys, encrypted providers, spool files and row
contents, preserves IDs and resets sequences. Missing bodies or unresolved `sending`
messages stop the import. Resolve those on the original instance before retrying.
Check Settings → System information, sign in with the existing administrator,
and verify providers, applications and the queue before resuming submissions.

For rollback **before new writes**, stop the new gateway and start the previous
SQLite deployment with its saved volume and keys. After the new gateway accepts
or delivers mail, reconcile changes before reverting to avoid lost or duplicate
deliveries. Keep backups of both the PostgreSQL database (`pg_dump -Fc`) and the
matching spool with the gateway stopped. Do not remove volumes during updates.

## Local demo

The Docker demo uses a private Unix socket, isolated from TCP, and stores its
database in `demo_pg`. For an existing SQLite demo stop the dashboard and back up
`data/local` first, then run from the project root:

```bash
docker compose -f compose.demo.yml build dashboard
docker compose -f compose.demo.yml up -d --wait postgres
docker compose -f compose.demo.yml run --rm --no-deps dashboard --migrate
docker compose -f compose.demo.yml up -d --wait
```

The offline demo importer reads `data/local/switch.db` and `master.key`. The
original SQLite file remains a snapshot; the Python launcher uses that file,
not the Docker demo's PostgreSQL database.
