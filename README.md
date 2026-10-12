# Whale Rider

Design and implementation for a locally hosted stock and options flow alerting webapp, with Telegram delivery, screenshot-assisted position updates, and exposure-aware AI trade suggestions.

**Status:** local MVP implementation in progress. Examples and prototype data are synthetic unless a command explicitly says it uses the configured live provider keys. Prepared September 14, 2026 for a user who already has a Webull OpenAPI key.

## Start here

1. [Product and MVP](docs/01-product-and-mvp.md) - scope, priorities, acceptance, and release gates.
2. [Integrations and feasibility](docs/02-integrations-and-feasibility.md) - verified Webull capabilities, polling budget, Telegram, and unresolved checks.
3. [Architecture and data](docs/03-architecture-and-data.md) - local hosting, processing, storage, contracts, and internal API.
4. [Alert catalog](docs/04-alert-catalog.md) - stock/options rules, starter thresholds, explanations, and messages.
5. [Positions and AI OCR](docs/05-positions-and-ocr.md) - screenshot upload, review, reconciliation, and versioning.
6. [AI suggestions and exposure](docs/06-ai-and-risk.md) - candidate generation, risk calculations, examples, and abstention.
7. [Webapp layout and flows](docs/07-ux-and-flows.md) - screens, wireframes, interactions, and failure states.
8. [Testing strategy](docs/08-testing-strategy.md) - replay, integration, OCR/AI evaluation, performance, and release acceptance.
9. [Operations and delivery](docs/09-operations-and-roadmap.md) - secrets, recovery, milestones, and implementation backlog.
10. [Sources and decisions](docs/10-sources-and-decisions.md) - dated primary sources and capability verification checklist.
11. [MVP implementation plan](docs/11-mvp-implementation-plan.md) - ordered tasks, estimates, dependencies, and acceptance gates.
12. [Live market-data testing](docs/live-market-data-testing.md) - how to verify Nasdaq Basic and OPRA real-time access from the app and CLI.

## Development mode

Run `powershell -ExecutionPolicy Bypass -File scripts/dev.ps1` for a Vite development server at `http://127.0.0.1:5173` with UI hot updates and a reloading API at port 8787. Use `-ApiPort` and `-UiPort` to change the ports. Press `Ctrl+C` to stop both processes.

For `-ApiPort 9000 -UiPort 5174`, open `http://127.0.0.1:5174` for the development UI; port 9000 is its API. The launcher runs from a host-local mirror at `%LOCALAPPDATA%\WhaleRider\development` and synchronizes workspace source edits every two seconds to avoid mapped-drive import and native-module stalls. Edit the workspace files, not the mirror. Watchlist and monitoring state currently reset when the API restarts.

### PowerShell command note

On Windows hosts with a restrictive PowerShell execution policy, `npm` may be blocked because PowerShell selects `npm.ps1`. Invoke `npm.cmd` instead (for example, `npm.cmd run build` from `frontend/`), or use a process-scoped execution-policy bypass for the development script above. Set `PYTHON_EXECUTABLE` in `.env` to choose the Python interpreter used by the PowerShell scripts; if unset, their existing host or project-venv fallback is used. Run backend tests with the checked-in virtual environment: `.\\.venv\\Scripts\\python.exe -m pytest -q`.

To make the app reachable from another device on your LAN, set `APP_HOST=0.0.0.0` and start with `scripts\\start.ps1`; browse to the host's LAN address on port 8787. Opening it through `lsymms.duckdns.org:8787` additionally requires DuckDNS pointing at your public IP, router TCP port forwarding, and a firewall rule. Do not expose the service directly to the internet without authentication and HTTPS.

For independent development, run `scripts\\start-backend.ps1` and `scripts\\start-frontend.ps1` in separate terminals. Frontend edits only require the browser/Vite refresh. Restart the backend after changing Python files, migrations, `.env`, `requirements.txt`, or backend routes; a migration must run before the backend can use new tables.

### Public HTTPS frontend

The public frontend is configured for `https://whaleriding.duckdns.org:5173/`. Install the Caddy build containing the DuckDNS DNS provider, add the token shown at the top of [duckdns.org](https://www.duckdns.org/) as `DUCKDNS_API_TOKEN` in the ignored `.env` file, keep the backend running with `scripts\\start-backend.ps1`, and start the HTTPS frontend with:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install-caddy-duckdns.ps1
powershell -ExecutionPolicy Bypass -File scripts/start-https-frontend.ps1
```

The launcher runs Vite on loopback port 5174 and Caddy on public port 5173. Caddy uses DNS-01 validation to create and remove a temporary `_acme-challenge` TXT record through DuckDNS, stores the resulting certificate in the host's Caddy data directory, and renews it automatically while Caddy is running. ACME authority and propagation checks use OpenDNS on alternate port 5353 so local DNS interception on port 53 does not return a false `NXDOMAIN`. Only public TCP port `5173` needs to be forwarded to this host and allowed through Windows Firewall. DuckDNS must continue resolving `whaleriding.duckdns.org` to this host's public IP. Override `PUBLIC_HTTPS_HOST`, `PUBLIC_HTTPS_PORT`, `FRONTEND_INTERNAL_PORT`, or `CADDY_EXECUTABLE` in `.env` when needed.

## Explore the design

Open [prototype/index.html](prototype/index.html) in a browser. The self-contained design preview demonstrates the dashboard, rule creation, OCR review, and trade suggestion flow. It uses synthetic data, makes no network requests, and does not accept credentials. See [prototype notes](prototype/README.md).

## Core decisions

- One user, one local service, one Telegram destination initially.
- Your existing OpenAPI key is the starting point; the matching secret and applicable account/data access are verified during implementation.
- Stock streaming plus a small, explicit options polling universe. Options streaming and market-wide options scanning are unverified.
- Show trade facts, inferred direction, coverage, freshness, and exposure together.
- Review OCR before changing positions; compute sizing and risk in deterministic code; use AI to explain validated candidates.
- Manual execution in Webull. Automated order placement is outside this design's MVP.
- This repository can remain on the mapped drive. The attached disk can hold runtime state through its native local host path.

## Files and verification

`docs/` is the specification; `examples/` contains synthetic JSON contracts; `prototype/` is the interactive preview. Run `node scripts/verify-design.cjs` to check local documentation links, JSON syntax, and preview JavaScript syntax.

## Webull access token helper

After setting `WEBULL_ENV`, `WEBULL_APP_KEY`, and `WEBULL_APP_SECRET` in the ignored `.env`, use `node scripts/webull-auth.cjs --dry-run` to see whether a token would be requested. Run `node scripts/webull-auth.cjs` to reuse an accepted token or create and save a replacement only when the value is blank or Webull returns `INVALID_TOKEN` from its read-only account-list API. The helper never prints a token and does not place or preview orders.

To exercise the live, read-only account, stock, and option snapshot checks after enabling market-data subscriptions, run `powershell -ExecutionPolicy Bypass -File scripts/probe-webull.ps1 -OptionSymbol NVDA280121C00340000` with a currently listed option contract. The command prints only the redacted capability report; it never calls an order endpoint. Omitting `-OptionSymbol` uses the default test option `NVDA280121C00340000`.

A production token starts as pending: complete the prompt in **Webull app > Menu > Messages > OpenAPI Notifications > Check Now**, then enter the SMS code within five minutes. Webull documents this lifecycle and the requirement to reuse active tokens in its [token guide](https://developer.webull.com/apis/docs/authentication/token/).

The stock-streaming SDK uses `WEBULL_SDK_STREAMING_TOKEN` from the ignored `.env`. Copy the first line from `%LOCALAPPDATA%\WhaleRider\sdk-tokens\token.txt` to that setting once after Webull approves it. Whale Rider supplies that approved token directly to every new stream client, rather than asking the SDK to create a replacement token on each ingestion start. Never commit or send the token in a message.

## Telegram message helper

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in the ignored `.env`. If the destination is a Telegram forum topic, also set its numeric `TELEGRAM_MESSAGE_THREAD_ID`. Then send an explicit message with:

```powershell
.\.venv\Scripts\python.exe scripts\send_telegram.py "Whale Rider status: deployment complete"
```

The helper reads `.env` without printing its values, sends only the supplied text, and prints the Telegram message ID on success. It sends immediately and does not use `TELEGRAM_LIVE_DELIVERY_ENABLED`; use it only for intentional manual messages.

No production credentials, screenshots, account data, backend, or live API connection are committed. This is a local Git repository with a private GitHub remote.

Validation results and limits: [design verification record](VERIFICATION.md).

## Automatic backend monitoring

Save stocks, individual option contracts, or entire option chains in Settings. The backend resumes the saved scope on startup and collects without an open browser. SQLite retains the largest 10,000 ticks per instrument with provider metadata. Startup history is bounded by Webull's verified recent-tick limits. See [Backend monitoring](docs/backend-monitoring.md) for storage, polling, history limits, and verification details.
