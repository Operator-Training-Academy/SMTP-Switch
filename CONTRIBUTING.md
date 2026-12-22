# Contributing to SMTP-Switch

Thanks for taking a look. The project is alpha and feedback from people running
outbound email is especially valuable right now — bug reports and "this broke in
production" issues are as useful as code.

## Local development

Requires Python 3.11 or newer.

```bash
git clone https://github.com/Operator-Training-Academy/SMTP-Switch.git
cd SMTP-Switch

python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

Run the full check set before pushing:

```bash
pytest -q          # unit + end-to-end; uses in-process fake SMTP providers, no network
ruff check .
mypy smtp_switch
```

Set `TEST_POSTGRES_URL` to a disposable PostgreSQL admin URL (`postgresql://...`)
to run the suite against PostgreSQL. Tests create and drop uniquely named databases.
CI validates Compose and runs both database suites. Image builds and `/healthz` smoke tests
on AMD64 and ARM64 happen only in the separate GHCR release workflow, triggered by `v*`
tags. Final tags use `vMAJOR.MINOR.PATCH`; the workflow requires the tag to match
`pyproject.toml` and `smtp_switch.__version__`, and requires `README.md` and
`CHANGELOG.md` to reference that version (`-dev` and `unreleased` wording is allowed).
A `v0.3.0` tag produces `0.3.0`, `0.3`, `latest` and a short commit SHA tag.
For public installs, set the GHCR package visibility to public after the first push.

### Running it locally

```bash
python -m tests.local_demo
```

See the [local demo](README.md#run-from-source-instead) for setup and test messages.
To build the production runtime from source, copy `.env.example` to `.env.dev` and
configure a dedicated development database on a [shared network](docs/postgresql.md).

```bash
docker compose --env-file .env.dev -p smtp-switch-dev -f docker-compose.yml -f compose.dev.yml up -d --build
```

The separate project name keeps the development volume isolated. Set `SMTP_PORT`
and `WEB_PORT` to free host ports if running alongside another instance.

## Project layout

| Path | Responsibility |
|---|---|
| `smtp_switch/ingress/` | `aiosmtpd` server, source-IP allowlist, SMTP-AUTH account store |
| `smtp_switch/dispatch/` | dispatcher/queue (`worker.py`), `router.py`, `rate_limiter.py`, circuit breaker (`health.py`), outbound relay (`sender.py`) |
| `smtp_switch/providers/` | SMTP catalog, discovery, YAML and encrypted dashboard registry |
| `smtp_switch/db/` | SQLAlchemy 2.0 models and async session handling |
| `smtp_switch/web/` | FastAPI app: dashboard views, JSON API, `/metrics`, `/healthz` |
| `smtp_switch/config.py` | Pydantic settings models + YAML/env loader |
| `smtp_switch/main.py` | process entrypoint wiring the subsystems into one event loop |
| `smtp_switch/migrations/` | Alembic migrations (only used when `database.auto_create: false`) |
| `tests/` | `pytest`; `tests/fakeprovider.py` is the in-process SMTP sink |

## Pull requests

- Keep each PR focused on one change.
- Add or update tests for any behavior change. The end-to-end tests in
  `tests/test_integration_delivery.py` are the place for routing/queue behavior.
- Run `ruff check .` and `mypy smtp_switch` locally; both must be clean.
- In the PR description, say what the operational effect is — what an operator would
  see differently.
- If a change alters the database schema, include an Alembic revision
  (`alembic revision --autogenerate -m "..."`) and check the generated SQL.
- For anything large or structural, open an issue first so the approach can be
  discussed before you spend time on it.

## Reporting bugs

Use the issue templates. For a bug, the deployment method, a redacted copy of the
relevant config, and the log lines around the failure make it actionable. See
[SECURITY.md](SECURITY.md) for anything security-sensitive — do not open a public
issue for that.

## License

By contributing you agree that your contributions are licensed under the
[MIT License](LICENSE).
