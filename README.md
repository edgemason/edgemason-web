# EdgeMason

EdgeMason optimizes and benchmarks ONNX image classification models on real edge hardware. You choose an `.onnx` model and a small labelled dataset on your own computer; it builds int8-quantized candidate models, ranks layers by quantization sensitivity and checks accuracy. The server passes the candidates to your hardware (tested on Raspberry Pi 5), which measures real latency and peak memory. Your dataset never leaves your computer. You get the best candidate that fits your latency, memory, and accuracy-drop limits.

## Demo

- [Watch the end-to-end demo video on Google Drive](https://drive.google.com/file/d/1yT_kOlUsDH6Zn9aPdH3nJyrhvjcKUk5i/view?usp=sharing)

## How It Fits Together

```text
  Browser ──► Web (Next.js :3000) ──► Server (FastAPI :8000) ◄──► Postgres (:5433)
     │                                          ▲
     │ edgemason-agent:// link                  │ (direct API calls, bypass :3000)
     ▼                                          │
  Your computer (edgemason-agent scan) ─────────┤
                                  Raspberry Pi (edgemason-agent work)
```

- **Your computer** prepares the models and uploads them, with up to 100 prepared test images.
- **The server** stores results and hands models to the Pi. It runs no model code and needs no ONNX Runtime.
- **The Pi** measures each model.

> Both agents talk directly to the FastAPI server on port `8000`, not through the Next.js proxy on port `3000`. The proxy limits request bodies to 10 MB, so model uploads would fail there, and each device keeps its own client IP for per-IP rate limits.

## Repo Layout

- `server/` — FastAPI API, hourly file cleanup, Alembic migrations, and pytest suite
- `agent/` — Go agent for the Raspberry Pi (`doctor`, `pair`, `report`, `setup`, `work`) and for your computer (`setup-scan`, `scan`), with the install scripts
- `agent/assets/pipeline/` — the Python scan pipeline, embedded in the agent; its tests and benchmarks
- `web/` — Next.js web UI with Clerk authentication and API proxy rewrites
- `contracts/` — JSON Schema (`capability-report.v1.schema.json`) and verdict test cases (`verdict_cases.json`) shared between agent and server
- `docker-compose.yml` — local PostgreSQL 16 service on host port `5433`
- `mise.toml` — pinned toolchain (`go`, `python`, `uv`) and project tasks
- `.github/workflows/ci.yml` — CI workflow for server, pipeline and agent tests, builds for every platform, and the install test; `agent-release.yml` drafts a release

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

## Prepare Your Computer (once)

The computer that prepares your models needs `edgemason-agent`. Supported: Windows x64, macOS 14 or newer on Apple Silicon, and Linux x64 or arm64 with glibc 2.28 or newer. Intel Macs are not supported. No administrator rights are needed.

The **Start a job** page shows the command with the server address filled in (`NEXT_PUBLIC_API_ORIGIN`):

- **Windows (PowerShell):**
  ```powershell
  & ([scriptblock]::Create((irm https://github.com/edgemason/edgemason-web/releases/download/agent-v0.1.0/install.ps1))) -Server "<server address>"
  ```
- **macOS or Linux:**
  ```bash
  curl -fsSL https://github.com/edgemason/edgemason-web/releases/download/agent-v0.1.0/install.sh | sh -s -- "<server address>"
  ```

The script checks the download's SHA-256, installs the agent (`~/.local/bin`, or `%LOCALAPPDATA%\EdgeMason` on Windows) and runs `edgemason-agent setup-scan`. That saves the server address, prepares a Python environment (installing `uv` if needed; this downloads ONNX Runtime and can take a few minutes) and registers `edgemason-agent://` links. Run the same command again to upgrade or to change the server.

The agent on your computer also updates itself. When you start a test and the server expects a newer agent, it downloads that release from GitHub, verifies the [signature](#publishing-a-release) and checksums, prepares its Python and then runs the test. It never goes back to an older version, and if anything fails the old version keeps working and says so. A test that already has results finishes on the version it started with. Only an agent put there by the install command updates itself; a build run from elsewhere is left alone, and so is the Pi's agent. Each version has its own copy of the agent and its Python environment in `versions/` in the data folder (`~/.local/share/edgemason`, or `%LOCALAPPDATA%\edgemason`).

The first installation relies on HTTPS and that checksum only: the script doesn't check the [release signature](#publishing-a-release), so it trusts what GitHub serves.

On Linux, file windows need `zenity`, `matedialog`, `qarma` or `kdialog`.

These commands work only once a release exists ([Publishing a release](#publishing-a-release)). Without a release, build and set up by hand:

```bash
bash agent/scripts/build.sh agent/dist linux-amd64    # or windows-amd64, darwin-arm64, linux-arm64
agent/dist/edgemason-agent-linux-amd64 setup-scan --server http://localhost:8000
```

The link then starts the binary from that path, so don't move it afterwards.

## Run a Job

1. Refresh the web app (`http://localhost:3000`); your paired Pi appears under **Devices**.
2. Click **Start a job**, select your Pi, choose how the images were prepared, set your latency (`ms`), memory (`MB`) and accuracy-drop limits, and press **Start testing**.
3. Allow the browser to open EdgeMason. The first time, confirm that the account shown is yours. Then choose your `.onnx` model and your `.zip` dataset.
4. Your computer checks the files, measures the original model, scans the layers and builds the smaller models. Keep it on and awake. The job page shows the steps.
5. The Pi measures each model as it arrives. The job page then shows the winner, or `no_fit` if none met your limits.

If nothing opens, press **Open EdgeMason** on the job page. If your computer was shut down or lost its connection for good, press **Start again** there: it continues from the last finished step. A link works for 24 hours and only for its own test. One test is prepared at a time; a second one waits.

To skip the windows, pass the files and the link yourself:

```bash
edgemason-agent scan --model model.onnx --dataset images.zip --approve-account you@example.com "edgemason-agent://scan?job=...&token=..."
```

The layer scan uses all CPU cores but one, or fewer when there is not enough free memory for that many. For a run you start by hand, the `EDGEMASON_SCAN_WORKERS` environment variable changes that. Images are read from the dataset ZIP as they are needed, so a dataset of any size fits in memory; leave the file in place and unchanged until the test ends.

### Dataset ZIP Format

- Top-level folders must be `calibration/` and `eval/`, each containing matching class subfolders (e.g. `calibration/cat/`, `eval/cat/`).
- `calibration/` must contain at least **100 images**.
- No image may appear in both `calibration/` and `eval/` (checked by SHA-256).
- Supported preprocessing modes (`preprocess_mode`): `zero_to_one`, `imagenet_meanstd`, `symmetric`, `caffe`, `raw_0_255`.

## Publishing a Release

Every release carries `SHA256SUMS` and `SHA256SUMS.sig`, an Ed25519 signature of it. The public key is built into the agent; the private key stays on your computer and never goes to GitHub, not even as an Actions secret, so taking over the GitHub account is not enough to sign a release. Run these commands on Linux, in the repository, with the `gh` CLI signed in.

### Make the signing key (once)

```bash
mise exec -- bash agent/scripts/release-key.sh ~/edgemason-release.key
```

It writes the private key to that file (readable only by you, not encrypted) and the public key to `agent/internal/signing/key.go`. Commit and merge `key.go`. Until then, building a release fails.

- **Keep it** outside the repository, as above. **Back it up** somewhere offline that isn't GitHub: a password manager or an encrypted USB stick.
- **If it is lost:** installed agents can't accept a new release any more. Make a new key with `release-key.sh -replace <new file>`, commit, publish a release, and every user runs the install command again.
- **If it leaks:** the same steps, without delay. Until a user has installed again, their agent still trusts the leaked key, and someone who also controls the GitHub account could sign a release it accepts.

### Publish

1. Raise `AgentVersion` (`agent/internal/doctor/facts.go`) and the copies of it in `agent/install.sh`, `agent/install.ps1`, `web/src/lib/agent.ts` and this README (a test checks they agree). Merge.
2. Tag and push: `git tag agent-v<version> && git push origin agent-v<version>`. The release workflow leaves a **draft** with the binaries, the install scripts, `VERSION` and `SHA256SUMS`.
3. With the tag checked out, sign the draft:
   ```bash
   mise exec -- bash agent/scripts/sign-release.sh agent-v<version> ~/edgemason-release.key
   ```
   It builds the release again from your checkout and signs only if the draft is byte for byte the same. It then adds `SHA256SUMS.sig`, downloads the draft again and verifies it.
4. Only if it ends with "The signature verifies", publish: `gh release edit agent-v<version> --draft=false`.
5. Only then deploy the server with that version in `server/app/agent_version.py`. Agents can't update to a release that isn't published.

If the draft differs, don't publish it: either your checkout or Go version is not the tag's, or the files on GitHub were changed.

## Job File Storage

Models and test images are kept in one of two places, chosen by `STORAGE_BACKEND`:

| | `local` (default) | `s3` |
|---|---|---|
| Files are | under `ARTIFACT_DIR` on the server's disk | in a bucket of an S3-compatible service, such as Neon Object Storage |
| Downloads by the Pi and the browser | come from the server | are redirected to a signed link, valid for 1 hour, and come straight from the bucket |
| Needs | a disk that survives restarts | the five `EDGEMASON_S3_*` settings below, and a bucket that already exists |

Use `local` on your laptop. Use `s3` on a host that wipes its disk on restart. `ARTIFACT_DIR` is needed with both: an upload is received into it, checked, and then stored.

Changing `STORAGE_BACKEND` moves nothing: files already saved are not copied, so their downloads stop working until you change it back.

> **Never point a copy of your database at the production bucket.** A restore or a database branch keeps job IDs and creation times, so its server sees the same files as its own, and its cleanup deletes them.

### Using a bucket

1. Create a bucket, and an access key that may read, write, list and delete in it.
2. Fill in the settings in `server/.env` (or the repository's `.env`):
   ```bash
   STORAGE_BACKEND=s3
   EDGEMASON_S3_ENDPOINT_URL=https://<your-storage-endpoint>
   EDGEMASON_S3_BUCKET=<bucket name>
   EDGEMASON_S3_REGION=<region>
   EDGEMASON_S3_ACCESS_KEY_ID=<key id>
   EDGEMASON_S3_SECRET_ACCESS_KEY=<secret key>
   ```
   The server refuses to start if one is missing, and names it.
3. Check the connection, from the repository folder:
   ```bash
   cd server && uv run python -m app.check_storage
   ```
   It uploads, downloads by a signed link, lists and deletes one object under `check/`, large enough (8 MiB) to be uploaded in parts as a model is. It needs no database and no running server, prints no keys or links, and tries the bucket even while `STORAGE_BACKEND` is still `local`. Success is four `ok` lines. Otherwise it names the step that failed and the reason, and exits with status 1.

### Neon Free limits

- 5 GB of storage and 5 GB of network transfer per project per month ([plans](https://neon.com/docs/introduction/plans)). The transfer is shared with Postgres, and every download by a Pi or a browser counts against it.
- Bucket lifecycle rules are not enforced ([compatibility](https://neon.com/docs/storage/s3-compatibility)). EdgeMason does not rely on them: the server's own cleanup deletes files. One thing it cannot delete: an upload killed midway (the server stopped, for example) can leave an incomplete multipart upload, which the service does not expire.
- If Neon is also your database, point frequent health checks at [`/livez`](#health-checks).

## What the Server Keeps

- **Never uploaded:** your dataset.
- **Uploaded:** your original model, up to 4 int8 versions of it, and up to 100 prepared test images (no names or labels, but the pictures are recognisable).
- **Kept for good:** every test's details and results, and every model the Pi measured. They stay downloadable from the job page.
- **Test images** (`inputs.npy`): deleted when the test ends, however it ends.
- **Models that were never measured** (cancelled, failed or skipped): deleted 1 day after the test ends.
- **Unfinished tests:** closed as `failed` after `EDGEMASON_UNFINISHED_JOB_DAYS` days, which frees the active-job slot. Their measured models are kept.
- **On the Pi:** each model is deleted after its benchmark; the images when the next job starts.
- **On your computer:** working copies are deleted once the server has confirmed every result, or the test was cancelled or failed. Copies left by an abandoned test are removed at a later launch, once they are 7 days old. Your own files are never deleted.

A cleanup task does the server part when the server starts and then every hour.

### Files from earlier versions

Stored files are named by job ID and the time the job was created: `<job id>-<created>/<file>`. Cleanup touches nothing else, so job folders from earlier versions (`artifacts/<job id>/`) are left as they are, and with `local` storage their models stay downloadable. Delete what you no longer need by hand.

Cleanup does delete temporary uploads older than `EDGEMASON_UNUSED_UPLOAD_TTL_HOURS`, which includes unused uploads from the old upload form. The migration marks every test that was still `pending` or `running` as `failed`, because it has to be started again.

The creation time keeps separate databases that share an `ARTIFACT_DIR` or a bucket from deleting or replacing each other's files. It does **not** protect against a copy of the same database: a restore or a database branch keeps the IDs and times, so never point a copy at the production bucket. Files of a job that is not in the server's database are left alone and logged as `cleanup_failed`.

Finish or cancel running tests before you upgrade: their test images are stored under the old path, which the new version does not read.

### Upgrading a development database

If your database has run the unmerged `feat/crash-recovery` branch, first run `uv run alembic downgrade 0009` in `server/` **while still on `feat/crash-recovery`**, then switch branches and run `mise run db:migrate`.

## Known Limits

- "Your computer hasn't responded" can mean off, asleep or offline; the server can't tell which. The message is on the job page only, so if you closed the page you see it when you return.
- A sleeping computer pauses the scan.
- Accuracy numbers come from your own computer and are not rechecked. They only affect your own test.
- The installers and binaries have no Windows or macOS code signature. Some antivirus programs may warn.
- The first installation is not checked against the release signature; it relies on HTTPS and the SHA-256 checksum.
- On Linux with xdg-utils 1.1 (Ubuntu 24.04) and no full desktop environment, **Open EdgeMason** does nothing if your home folder has a space in its path.
- A path with spaces or other special characters is quoted in the Windows (`"<path>" scan "%1"`) and macOS (`quoted form of`) link registrations. The install test installs into paths without spaces; the self-update test also opens a link to an agent under a home folder with a space (with `gio` on Linux).
- Storage only grows, by about 2× the model size per finished test (roughly 200 MB for a 100 MB model). Watch the space on the disk or in the bucket.
- With `local` storage, a host that wipes its disk on restart loses every saved model. Use a persistent disk or [`s3` storage](#job-file-storage).
- Windows and macOS support is tested only by CI (build, install, link registration and agent tests), not yet on a real machine; the file windows there have never been opened by hand.

## Configuration Reference

> **Migration notes:**
> - `CLERK_JWKS_URL` is unused by the server and can be deleted from local `.env` files.
> - `PUBLIC_BASE_URL` has been renamed to `WEB_BASE_URL` (the server still accepts `PUBLIC_BASE_URL` as a deprecated fallback with a warning).

### Server (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://edgemason:edgemason@localhost:5433/edgemason` | PostgreSQL async connection string |
| `CAPABILITY_SCHEMA_PATH` | *(blank → built-in)* | Path to capability report JSON schema |
| `ARTIFACT_DIR` | `./artifacts` | Directory for job files with `local` storage; with `s3`, only for uploads in progress |
| `STORAGE_BACKEND` | `local` | Where job files are kept: `local` or `s3` (see [Job File Storage](#job-file-storage)) |
| `EDGEMASON_S3_ENDPOINT_URL` | *(empty)* | Address of the S3-compatible service (path-style); needed with `s3` |
| `EDGEMASON_S3_BUCKET` | *(empty)* | Bucket name; needed with `s3` |
| `EDGEMASON_S3_REGION` | *(empty)* | Bucket region; needed with `s3` |
| `EDGEMASON_S3_ACCESS_KEY_ID` | *(empty)* | Access key ID; needed with `s3` |
| `EDGEMASON_S3_SECRET_ACCESS_KEY` | *(empty)* | Secret access key; needed with `s3` |
| `WEB_BASE_URL` | `http://localhost:3000` | Web app URL printed as `<WEB_BASE_URL>/pair` by `pair` |
| `CLERK_SECRET_KEY` | *(empty)* | Clerk backend secret key |
| `CLERK_PUBLISHABLE_KEY` | *(empty)* | Clerk publishable key |
| `CLERK_FRONTEND_API` | *(empty)* | Clerk Frontend API URL |
| `CLERK_AUTHORIZED_PARTIES` | *(blank)* | Comma-separated JWT `azp` allowed origins |
| `EDGEMASON_RATE_LIMIT_ENABLED` | `true` | Master switch for rate limits and quotas |
| `EDGEMASON_TRUSTED_PROXIES` | *(blank)* | Comma-separated trusted proxy CIDRs for `X-Forwarded-For` |
| `EDGEMASON_RL_MAX_KEYS` | `100000` | Max distinct rate-limit keys in memory |
| `EDGEMASON_RL_DEVICE_CODE_PER_HOUR` | `10` | Pairing code requests per IP per hour |
| `EDGEMASON_RL_DEVICE_TOKEN_PER_MIN` | `60` | Device token poll requests per IP per minute |
| `EDGEMASON_RL_PAIR_FAILED_PER_MIN` | `5` | Failed pairing attempts per user per minute |
| `EDGEMASON_RL_PAIR_FAILED_GLOBAL_PER_MIN` | `100` | Failed pairing attempts globally per minute |
| `EDGEMASON_RL_WORK_PER_MIN` | `6` | Work-poll requests per device per minute |
| `EDGEMASON_RL_HEALTHZ_PER_MIN` | `60` | `/healthz` requests per IP per minute |
| `EDGEMASON_QUOTA_ACTIVE_JOBS` | `2` | Max concurrent pending/running jobs per user |
| `EDGEMASON_QUOTA_JOBS_PER_DAY` | `15` | Max jobs created per user per 24 h |
| `EDGEMASON_MAX_MODEL_UPLOAD_MB` | `500` | Max size in MiB of each model a computer uploads |
| `EDGEMASON_MAX_INPUTS_UPLOAD_MB` | `500` | Max size in MiB of the prepared test images a computer uploads |
| `EDGEMASON_MULTIPART_OVERHEAD_MB` | `1` | Multipart form overhead allowance in MiB |
| `EDGEMASON_UNUSED_UPLOAD_TTL_HOURS` | `24` | Age in hours after which a leftover temporary upload is deleted |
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

## Running Tests

- **Server (full suite — requires `mise run db:up` and Go via `mise` for the `fixture_report` fixture):**
  ```bash
  mise run server:test
  ```
  The tests **empty** the database they are given, so they use `TEST_DATABASE_URL` only, never `DATABASE_URL`, and stop if it is not set. Set it in the environment or in `server/.env.test` (git-ignored). A remote one, such as a Neon branch made for tests, must not be on the server `DATABASE_URL` points to. Migrate it first:
  ```bash
  cd server && DATABASE_URL="<the test database>" uv run alembic upgrade head
  ```
  The tests always use local or fake storage, never your bucket.
- **Scan pipeline:**
  ```bash
  mise run pipeline:test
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

GitHub Actions CI runs the server, pipeline and agent tests (the agent ones on Linux, Windows and macOS), builds every platform and tests the install command on every push and pull request; `web` lint and build must be run locally.

## Health Checks

- `GET /livez` — checks that the API process and the background cleanup task are alive (no DB query). The cleanup task is reported as `worker`.
- `GET /healthz` — checks the worker **and** runs `SELECT 1` against Postgres (rate-limited to `EDGEMASON_RL_HEALTHZ_PER_MIN` per IP).

When deploying, point auto-restart checks and any other frequent check at `/livez`, and uptime alerts at `/healthz`. Never auto-restart on `/healthz`, or a database outage will cause a restart loop that kills running jobs. With Neon Postgres, check `/healthz` only rarely: its query keeps the database awake and uses the free compute hours.

## Troubleshooting

| Symptom | Cause / Fix |
|---|---|
| Pi prints a `http://localhost:...` pairing link | Set `WEB_BASE_URL` in `.env` to your laptop/web URL (e.g. `http://<laptop-ip>:3000`). |
| Pi cannot connect to the server | Open port `8000` in your laptop firewall, check `<laptop-ip>`, and ensure the Pi targets `:8000` (not `:3000`). |
| Pairing code expired | Re-run `edgemason-agent pair --server http://<laptop-ip>:8000`; codes expire after `EDGEMASON_PAIR_CODE_TTL_S` seconds. |
| `edgemason-agent` service keeps restarting | Did you run `pair` before `setup`? Check `journalctl -u edgemason-agent -f`. |
| A model upload is rejected as too large (`413`) | Raise `EDGEMASON_MAX_MODEL_UPLOAD_MB` (or `EDGEMASON_MAX_INPUTS_UPLOAD_MB` for the test images) in `.env`. |
| **Open EdgeMason** does nothing | Run the install command again on that computer, and allow the browser to open the link. |
| The agent says the link no longer works | Press **Start again** on the job page. |
| No file window appears on Linux | Install `zenity` (or `kdialog`). |
| The test failed: the computer probably ran out of memory | The system killed the preparation. Close other programs, then start the test again. Only Linux and macOS can say this: Windows has no such kill, so a lack of memory there shows as the preparation's own error. |
| `429` Too Many Requests | Rate limit or quota hit; see the `EDGEMASON_RL_*` and `EDGEMASON_QUOTA_*` settings in Configuration Reference. |

## Deploying

Coming soon: Oracle Cloud VM.
