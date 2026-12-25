# EdgeMason

EdgeMason optimizes and benchmarks ONNX image classification models on real edge hardware. You upload an `.onnx` model and a small labelled dataset; the server builds int8-quantized candidate models, ranks layers by quantization sensitivity, checks accuracy, and sends the candidates to your hardware (tested on Raspberry Pi 5), which measures real latency and peak memory. You get the best candidate that fits your latency, memory, and accuracy-drop limits.

## Demo

- [Watch the end-to-end demo video on Google Drive](https://drive.google.com/file/d/1yT_kOlUsDH6Zn9aPdH3nJyrhvjcKUk5i/view?usp=sharing)

## How It Fits Together

```text
  Browser ──► Web (Next.js :3000) ──► Server (FastAPI :8000) ◄──► Postgres (:5433)
                                                ▲
                                                │ (direct API calls, bypasses :3000)
                                          Pi Agent (edgemason-agent)
```

> The Pi agent talks directly to the FastAPI server on port `8000`, not through the Next.js proxy on port `3000`, so each device keeps its own client IP for per-IP rate limits.

## Repo Layout

- `server/` — FastAPI API, hourly file cleanup, Alembic migrations, and pytest suite
- `agent/` — Go agent for the Raspberry Pi (`doctor`, `pair`, `report`, `setup`, `work`)
- `web/` — Next.js web UI with Clerk authentication and API proxy rewrites
- `contracts/` — JSON Schema (`capability-report.v1.schema.json`) and verdict test cases (`verdict_cases.json`) shared between agent and server
- `docker-compose.yml` — local PostgreSQL 16 service on host port `5433`
- `mise.toml` — pinned toolchain (`go`, `python`, `uv`) and project tasks
- `.github/workflows/ci.yml` — CI workflow for server tests, ARM64 agent tests, and ARM64/ARMv6 cross-builds

## Prerequisites

- **git**
- **Docker** with Compose
- **mise** (installs Go `1.27.4`, Python `3.13`, and `uv` `0.13.6` from `mise.toml`):
  ```bash
  curl https://mise.run | sh
  ```
  Follow the printed shell activation instructions, then restart your shell.
- **Node.js 22** and **npm** (for `web/`)
- A free **Clerk** account for authentication keys

## Setup (Laptop)

1. Clone the repo and install the pinned toolchain:
   ```bash
   git clone <repo-url>
   cd edgemason-web
   mise trust
   mise install
   ```

2. Create the server `.env` file:
   ```bash
   cp .env.example .env
   ```
   Open your Clerk Dashboard → **API Keys** and fill in:
   - `CLERK_SECRET_KEY`: your Clerk Secret Key (`sk_test_...`)
   - `CLERK_PUBLISHABLE_KEY`: your Clerk Publishable Key (`pk_test_...`)
   - `CLERK_FRONTEND_API`: your Clerk Frontend API URL (e.g. `https://<your-instance>.clerk.accounts.dev`)
   - `CLERK_AUTHORIZED_PARTIES`: optional comma-separated allowed origins for JWT `azp` verification (e.g. `http://localhost:3000`); leave blank to disable `azp` checking locally.

3. Create the web `.env.local` file:
   ```bash
   cp web/.env.example web/.env.local
   ```
   Fill in `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY` from the same Clerk Dashboard **API Keys** page.

4. Start Postgres (listens on port `5433`):
   ```bash
   mise run db:up
   ```

5. Run database migrations:
   ```bash
   cd server && uv sync --locked && cd ..
   mise run db:migrate
   ```

6. Start the FastAPI server (listens on `0.0.0.0:8000`):
   ```bash
   mise run server:dev
   ```
   Verify it is healthy:
   ```bash
   curl http://localhost:8000/healthz
   ```

7. In a second terminal, start the Next.js web app:
   ```bash
   cd web && npm install && npm run dev
   ```
   Open `http://localhost:3000` in your browser and sign up.

## Connect a Raspberry Pi (Same Wi-Fi)

1. Find your laptop's LAN IP:
   - **Linux:** `hostname -I`
   - **macOS:** `ipconfig getifaddr en0`

2. Allow incoming TCP traffic on port `8000` on your laptop (`mise run server:dev` already binds `0.0.0.0:8000`):
   - **Fedora (`firewalld`):**
     ```bash
     sudo firewall-cmd --add-port=8000/tcp
     ```
     (Add `--permanent` and run `sudo firewall-cmd --reload` to persist across reboots.)
   - **Ubuntu (`ufw`):**
     ```bash
     sudo ufw allow 8000/tcp
     ```

3. Cross-build the agent on your laptop (outputs to `agent/dist/`):
   - Raspberry Pi 3 / 4 / 5 (64-bit OS):
     ```bash
     mise run build-arm64
     ```
   - Raspberry Pi Zero / 1 (32-bit ARMv6):
     ```bash
     mise run build-armv6
     ```

4. Copy the binary to the Pi (`edgemason-agent-arm64` for Pi 3/4/5 64-bit, or `edgemason-agent-armv6` for Pi Zero/1):
   ```bash
   scp agent/dist/edgemason-agent-arm64 <user>@<pi-ip>:~/
   # Or for Pi Zero / 1:
   # scp agent/dist/edgemason-agent-armv6 <user>@<pi-ip>:~/
   ```

5. SSH into the Pi and install the binary (`edgemason-agent-arm64` or `edgemason-agent-armv6`):
   ```bash
   ssh <user>@<pi-ip>
   sudo install -m 0755 ~/edgemason-agent-arm64 /usr/local/bin/edgemason-agent
   # Or for Pi Zero / 1:
   # sudo install -m 0755 ~/edgemason-agent-armv6 /usr/local/bin/edgemason-agent
   ```

6. (Optional) Check the Pi environment:
   ```bash
   edgemason-agent doctor
   ```

7. Pair the Pi with your account:
   ```bash
   edgemason-agent pair --server http://<laptop-ip>:8000
   ```
   The agent prints a verification URL (`<WEB_BASE_URL>/pair`) and a user code. Open that URL on your laptop, sign in, and enter the code. The Pi completes pairing automatically and saves its configuration to `~/.config/edgemason/config.json`.

8. Send the Pi's hardware capability report:
   ```bash
   edgemason-agent report
   ```

9. Install and start the background worker service:
   ```bash
   edgemason-agent setup
   ```
   `setup` prepares the Python benchmark environment and prompts for `sudo` to write `/etc/systemd/system/edgemason-agent.service` (running `edgemason-agent work` as your user) and run `systemctl enable --now edgemason-agent.service`.

   Check service status and logs:
   ```bash
   systemctl status edgemason-agent
   journalctl -u edgemason-agent -f
   ```

> **Warning — Pair before setup:** `edgemason-agent work` requires the saved configuration in `~/.config/edgemason/config.json`. Always run `edgemason-agent pair` before `edgemason-agent setup`.

## Run a Job

1. Refresh the web app (`http://localhost:3000`); your paired Pi appears under **Devices**.
2. Click **Start a job**, select your Pi, upload your `.onnx` model and `.zip` dataset, set your latency (`ms`), memory (`MB`), and accuracy-drop limits, and submit.
3. The server validates the dataset, runs baseline evaluation + sensitivity scan, quantizes candidates, and dispatches them to the Pi. Once the Pi finishes measuring, the job page shows the winning candidate (or `no_fit` if none met your limits).

### Dataset ZIP Format

- Top-level folders must be `calibration/` and `eval/`, each containing matching class subfolders (e.g. `calibration/cat/`, `eval/cat/`).
- `calibration/` must contain at least **100 images**.
- No image may appear in both `calibration/` and `eval/` (checked by SHA-256).
- Supported preprocessing modes (`preprocess_mode`): `zero_to_one`, `imagenet_meanstd`, `symmetric`, `caffe`, `raw_0_255`.

## What the Server Keeps

- **Kept for good:** every test's details and results, and every model the Pi measured. They stay downloadable from the job page. Storage only grows, by about twice the original model's size per finished test, so watch the disk. `ARTIFACT_DIR` needs a persistent disk.
- **Test images** (`inputs.npy`): deleted when the test ends, however it ends.
- **Models that were never measured** (cancelled, failed or skipped): deleted 1 day after the test ends.
- **Unfinished tests:** closed as `failed` after `EDGEMASON_UNFINISHED_JOB_DAYS` days, which frees the active-job slot.

A cleanup task does this when the server starts and then every hour. Its first run also tidies tests that finished before this existed: it removes their old image copies and unmeasured models, and keeps their results and downloadable models. A folder whose job is not in the database is left alone and logged as `cleanup_failed`.

## Configuration Reference

> **Migration notes:**
> - `CLERK_JWKS_URL` is unused by the server and can be deleted from local `.env` files.
> - `PUBLIC_BASE_URL` has been renamed to `WEB_BASE_URL` (the server still accepts `PUBLIC_BASE_URL` as a deprecated fallback with a warning).

### Server (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason` | PostgreSQL async connection string |
| `CAPABILITY_SCHEMA_PATH` | *(blank → built-in)* | Path to capability report JSON schema |
| `ARTIFACT_DIR` | `./artifacts` | Directory for uploads and job artifacts |
| `WEB_BASE_URL` | `http://localhost:3000` | Web app URL printed as `<WEB_BASE_URL>/pair` by `pair` |
| `CLERK_SECRET_KEY` | *(empty)* | Clerk backend secret key |
| `CLERK_PUBLISHABLE_KEY` | *(empty)* | Clerk publishable key |
| `CLERK_FRONTEND_API` | *(empty)* | Clerk Frontend API URL |
| `CLERK_AUTHORIZED_PARTIES` | *(blank)* | Comma-separated JWT `azp` allowed origins |
| `EDGEMASON_SCAN_WORKERS` | *(blank → CPU cores - 1)* | Sensitivity-scan worker processes (`1` = sequential) |
| `EDGEMASON_RATE_LIMIT_ENABLED` | `true` | Master switch for rate limits and quotas |
| `EDGEMASON_TRUSTED_PROXIES` | *(blank)* | Comma-separated trusted proxy CIDRs for `X-Forwarded-For` |
| `EDGEMASON_RL_MAX_KEYS` | `100000` | Max distinct rate-limit keys in memory |
| `EDGEMASON_RL_DEVICE_CODE_PER_HOUR` | `10` | Pairing code requests per IP per hour |
| `EDGEMASON_RL_DEVICE_TOKEN_PER_MIN` | `60` | Device token poll requests per IP per minute |
| `EDGEMASON_RL_PAIR_FAILED_PER_MIN` | `5` | Failed pairing attempts per user per minute |
| `EDGEMASON_RL_PAIR_FAILED_GLOBAL_PER_MIN` | `100` | Failed pairing attempts globally per minute |
| `EDGEMASON_RL_WORK_PER_MIN` | `6` | Work-poll requests per device per minute |
| `EDGEMASON_RL_UPLOADS_PER_DAY` | `15` | Uploads per user per day per kind |
| `EDGEMASON_RL_HEALTHZ_PER_MIN` | `60` | `/healthz` requests per IP per minute |
| `EDGEMASON_QUOTA_UNUSED_UPLOADS` | `2` | Max stored unused uploads per user per kind |
| `EDGEMASON_QUOTA_ACTIVE_JOBS` | `2` | Max concurrent pending/running jobs per user |
| `EDGEMASON_QUOTA_JOBS_PER_DAY` | `15` | Max jobs created per user per 24 h |
| `EDGEMASON_MAX_MODEL_UPLOAD_MB` | `500` | Max `.onnx` model upload size in MiB |
| `EDGEMASON_MAX_INPUTS_UPLOAD_MB` | `500` | Max size in MiB of the prepared test images a computer uploads |
| `EDGEMASON_MAX_DATASET_UPLOAD_MB` | `2048` | Max `.zip` dataset upload size in MiB |
| `EDGEMASON_MULTIPART_OVERHEAD_MB` | `1` | Multipart form overhead allowance in MiB |
| `EDGEMASON_UNUSED_UPLOAD_TTL_HOURS` | `24` | Unused upload retention and stale tmp sweep age (hours) |
| `EDGEMASON_PAIR_CODE_TTL_S` | `600` | Pairing code lifetime in seconds |
| `EDGEMASON_PAIR_POLL_INTERVAL_S` | `5` | Recommended Pi poll interval in seconds (minimum `3`) |
| `EDGEMASON_MAX_REPORT_KB` | `64` | Max device capability report size in KiB |
| `EDGEMASON_BENCHMARK_SILENT_AFTER_MIN` | `20` | Minutes mid-benchmark before showing silent-device alert |
| `EDGEMASON_DEVICE_OFFLINE_AFTER_MIN` | `3` | Minutes since last poll before showing offline alert |
| `EDGEMASON_SCAN_SILENT_AFTER_MIN` | `5` | Minutes without a check-in from your computer before the job page says so |
| `EDGEMASON_UNFINISHED_JOB_DAYS` | `7` | Days after which a test that never finished is closed as `failed` (finished tests are never touched) |
| `EDGEMASON_LOG_FORMAT` | `json` | Log format (`json` or `text`) |
| `EDGEMASON_LOG_LEVEL` | `INFO` | Minimum log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `EDGEMASON_HEALTHZ_DB_TIMEOUT_S` | `2.0` | `/healthz` database `SELECT 1` timeout in seconds |

### Web (`web/.env.local`)

| Variable | Default | Meaning |
|---|---|---|
| `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` | *(empty)* | Clerk publishable key for browser SDK |
| `CLERK_SECRET_KEY` | *(empty)* | Clerk secret key for Next.js middleware |
| `NEXT_PUBLIC_CLERK_SIGN_IN_URL` | `/sign-in` | Custom Clerk sign-in route |
| `NEXT_PUBLIC_CLERK_SIGN_UP_URL` | `/sign-up` | Custom Clerk sign-up route |
| `NEXT_PUBLIC_API_ORIGIN` | `http://localhost:8000` | Public API address shown in the install commands; users' computers must be able to reach it |
| `BACKEND_ORIGIN` | `http://localhost:8000` | FastAPI server origin for Next.js API rewrites |
| `PROXY_MAX_BODY_SIZE` | `2gb` | Max proxied upload body size (must be `>= EDGEMASON_MAX_DATASET_UPLOAD_MB`) |

## Running Tests

- **Server (full suite — requires `mise run db:up` and Go via `mise` for the `fixture_report` fixture):**
  ```bash
  mise run server:test
  ```
- **Server optimizer tests:**
  ```bash
  mise run optimizer:test
  ```
- **Agent (Go tests & vet):**
  ```bash
  mise run test
  mise run vet
  ```
- **Web (lint & production build):**
  ```bash
  cd web && npm run lint && npm run build
  ```

GitHub Actions CI runs the server tests and the agent vet, tests, and `arm64`/`armv6` builds on every push and pull request; `web` lint and build must be run locally.

## Health Checks

- `GET /livez` — checks that the API process and the background cleanup task are alive (no DB query). The cleanup task is reported as `worker`.
- `GET /healthz` — checks the worker **and** runs `SELECT 1` against Postgres (rate-limited to `EDGEMASON_RL_HEALTHZ_PER_MIN` per IP).

When deploying, point auto-restart checks at `/livez` and uptime alerts at `/healthz`. Never auto-restart on `/healthz`, or a database outage will cause a restart loop that kills running jobs.

## Troubleshooting

| Symptom | Cause / Fix |
|---|---|
| Pi prints a `http://localhost:...` pairing link | Set `WEB_BASE_URL` in `.env` to your laptop/web URL (e.g. `http://<laptop-ip>:3000`). |
| Pi cannot connect to the server | Open port `8000` in your laptop firewall, check `<laptop-ip>`, and ensure the Pi targets `:8000` (not `:3000`). |
| Pairing code expired | Re-run `edgemason-agent pair --server http://<laptop-ip>:8000`; codes expire after `EDGEMASON_PAIR_CODE_TTL_S` seconds. |
| `edgemason-agent` service keeps restarting | Did you run `pair` before `setup`? Check `journalctl -u edgemason-agent -f`. |
| Upload rejected as too large (`413`) | Raise `EDGEMASON_MAX_MODEL_UPLOAD_MB` / `EDGEMASON_MAX_DATASET_UPLOAD_MB` in `.env` **and** `PROXY_MAX_BODY_SIZE` in `web/.env.local`. |
| `429` Too Many Requests | Rate limit or quota hit; see the `EDGEMASON_RL_*` and `EDGEMASON_QUOTA_*` settings in Configuration Reference. |

## Deploying

Coming soon: Oracle Cloud VM.
