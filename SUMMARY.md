# EdgeMason — project summary & handoff

**Status:** v1 feature-complete on real hardware · end-to-end verified on Pi 5 · public
launch pending Phase 4.

Living record. Read this before any new work. Everything here is **locked** unless
a later entry explicitly supersedes it.

Related documents (in `docs/`, gitignored — share out-of-band):
- `HANDOFF.md` — the original BYOH product context
- `specs/P1a-doctor.md`, `specs/P1b-pairing.md`, `specs/P2-optimizer.md`, `specs/P3-device-measurement.md`
- `adr/0001-agent-in-go-server-in-python.md`

Repository: `https://github.com/edgemason/edgemason-web` (private)

---

## 1. Product, in one paragraph

EdgeMason is a BYOH (Bring Your Own Hardware) model-optimization service. The user
pairs their own Raspberry Pi with the website, uploads an ONNX model and an
ImageFolder dataset, states a budget (max latency, max memory, max accuracy drop),
and receives the best quantized `.onnx` that fits — **measured on their specific
device, never predicted.** The output is a plain `.onnx` file they download and run
independently; EdgeMason is not in the inference path.

---

## 2. Locked foundational decisions

These are architectural guardrails. Every phase respects them.

| # | Decision | Rationale |
|---|---|---|
| F1 | **Agent is Go, server is Python (FastAPI).** | ADR-0001. Go gives us one static arm64 binary on the Pi; Python gives us the ML ecosystem on the server. |
| F2 | **The Pi only calls out.** Never inbound. | Home routers drop inbound. All Pi↔server comms are polls or POSTs initiated by the agent. |
| F3 | **Polling (not WebSocket) in v1.** | Simple, firewall-safe, cheap at v1 scale. 30s for work-fetch; 5s during pair; 2s HTMX for browser. WebSocket deferred post-v1. |
| F4 | **Measure on the device, never predict.** | The whole product thesis. Latency and memory numbers come from the user's own Pi; accuracy is deterministic and therefore server-side is fine (see 5.3 below). |
| F5 | **Owner isolation on every query.** Cross-user reads return 404, not 403. | 403 confirms existence to probers; 404 preserves ambiguity. |
| F6 | **Device tokens are hashed at rest** (SHA-256). | Token leak → bearer re-authentication, no plaintext recovery. |
| F7 | **The `docs/` folder is gitignored.** Specs live on disk; executors read a copied `P<N>-SPEC.md` inside their worktree. | Keeps the product spec private; executor branches never carry design docs. |
| F8 | **Executors work in worktrees.** Never touch the main folder, never commit docs/, never push, never merge. | Clean separation; the `main` branch is always the integrator's responsibility. |
| F9 | **One spec per phase, written by interview.** The user is interviewed, decisions are locked, a spec doc is produced, an executor implements, the integrator reviews, and the branch is merged. | Worked for P1a through P3; keep. |

---

## 3. What is shipped — phases 1a, 1b, 2, 3

Every phase below is **merged into `main`, pushed to GitHub, and end-to-end
verified on real Pi 5 hardware on 2026-12-11.**

### P1a — On-device doctor
- Cross-platform Go CLI (`edgemason-agent doctor`), static builds for arm64 and armv6.
- Parses `/proc/meminfo`, `/proc/cpuinfo`, `/etc/os-release`, thermal throttle data.
- Emits JSON matching `contracts/capability-report.v1.schema.json`.
- 13 verdict codes (`BLOCK_LOW_RAM`, `WARN_LEGACY_OS`, etc.) with a Go contract test.
- 32-bit ARM `utsString` reflection panic fix applied mid-review (`switch v.Kind()` for `Int8` vs `Uint8`).

### P1b — Device pairing + report upload + dashboard
- **RFC 8628 device-code flow.** User code is `AAAA-1111` (humans type it); device
  code is a 256-bit `secrets.token_urlsafe(32)` (machines poll with it).
- Pairing table states: `pending → approved → redeemed`, or `expired`. 10-minute TTL.
- Device token minted on redeem. Prefix `tk_` for leak scanning. Stored hashed.
- Dev-user stub: `X-Dev-User: mayank` header. Server auto-creates user row on first sight.
- Postgres 16 in Docker (`docker-compose.yml`, port 5433). Alembic migrations.
- Jinja templates + HTMX for the UI. Device card page with expand-in-place details.
- HMAC-SHA256 device fingerprinting with per-user `account_salt` (uncorrelatable across users).

### P2 — Server-side optimizer
- Fixed candidate menu: `fp32, int8_full, int8_k1, int8_k2, int8_k4`.
- Sensitivity scan via per-layer MSE after single-layer quantization; produces a ranking.
- `int8_kN` candidates: top-k sensitive layers excluded, rest quantized via `quantize_static(QuantFormat.QDQ, QuantType.QInt8)`.
- Server-side accuracy evaluation using the eval split; deterministic for int8 ONNX ops.
- Three terminal states: `succeeded` (winner found), `no_fit` (nothing met all limits), `failed` (every candidate errored). Plus `cancelled`.
- Gating with `skip_reason` preserved per candidate.
- Dataset validation in layers: ZIP integrity → structure (classes match between `calibration/` and `eval/`, min 100 cal images) → per-image decode check.
- `async def run_job` background task. Postgres row owns the state; browser polls via HTMX.

### P3 — On-device measurement loop + winner selection
- New agent subcommand: `edgemason-agent work` (long-running, systemd-managed).
- Pi polls `GET /api/v1/devices/{id}/work` every 30 s (±5 s jitter).
- Server mints a work item: `{job_id, candidate_id, recipe, artifact_url, inputs_url, timeout_s: 600}`.
- Pi downloads `inputs.npy` (once per job; cached under `~/.cache/edgemason/jobs/{job_id}/`) and the candidate `.onnx`.
- Runs `bench.py` inside `~/.local/share/edgemason/venv/`: 10 warmup + 100 timed runs, reports `p50_ms`, `p95_ms`, `peak_memory_mb`.
- Agent POSTs the measurement; server updates the row.
- Winner selection on last-measurement arrival. **Preference order: `fp32 → int8_k1 → int8_k2 → int8_k4 → int8_full`** — least aggressive quantization that meets all limits wins.
- Attribution columns `agent_version`, `bench_version`, `benchmark_started_at` on `job_candidates` — tamper-evident trail of which Pi binary produced each number.
- Systemd unit installed by `edgemason-agent pair` (or `setup` for idempotent re-run); venv built via `uv sync`.

### Mid-demo hot-fix (not yet committed)
- `agent/cmd/edgemason-agent/pair.go` — retry transient errors (EOF, connection reset) in the token-poll loop instead of exiting fatally. This was discovered on the real-Pi demo when uvicorn's keep-alive timeout dropped a long-idle connection.
- `.gitignore` — `*capture*.json` entry to ignore local Pi capture files.

Both sit uncommitted on `main` as of this writing; commit before Phase 4a work starts.

---

## 4. End-to-end proof (verified on 2026-12-11)

- Paired a real Pi 5 against the laptop server at `http://10.42.0.1:8000`.
- Submitted a job with the toy fixture (`server/tests/fixtures/toy_cifar.onnx` + `toy_dataset.zip`).
- Server produced 5 candidates, server-measured accuracy for each, shipped each to the Pi.
- Pi benchmarked all 5, uploaded measurements. Server flipped job to `succeeded`, selected `fp32` as winner (toy model is small enough that every candidate met all limits; preference order picked fp32).
- Dashboard rendered ranked table with downloadable `.onnx` artifacts per candidate.

Hard evidence that quantization is actually happening (inspected post-demo):

| recipe | total nodes | QuantizeLinear/DequantizeLinear count | behavior |
|---|---|---|---|
| fp32       |  7 |  0 | untouched |
| int8_full  | 23 | 18 | fully quantized |
| int8_k1    | 20 | 14 | top-1 sensitive layer kept at fp32 |
| int8_k2    | 17 | 10 | top-2 sensitive layers kept at fp32 |
| int8_k4    | 13 |  6 | top-4 sensitive layers kept at fp32 |

Monotonic decrease in Q/DQ count with k is the signature of real mixed-precision
quantization. Toy data hid this at the UX level (all latencies pinned at 0.1 ms,
all accuracies at 1.000) — a real-model smoke test is scheduled for Phase 4d to
surface the full effect.

---

## 5. Locked design decisions (phase-level, for future reference)

### 5.1 User identity (P1b and prior)
- Dev-user header `X-Dev-User` for v1 pre-auth. **Removed in Phase 4a.**
- Per-user `account_salt` is a random 256-bit string, generated at user creation,
  never leaves the server. Used to HMAC device fingerprints so the same physical Pi
  gives different hash values per user — prevents cross-account correlation and
  defeats rainbow tables. **Keep in Phase 4a; one new column per user table swap.**

### 5.2 Candidate menu is fixed in v1
- No user-configurable quantization recipes. The fixed list (`fp32, int8_full,
  int8_k1, int8_k2, int8_k4`) covers the practical spread between "no quant" and
  "full quant" with two mixed-precision intermediates. This is deliberate scope control.
- TFLite and fp16 candidates are explicitly deferred to post-v1.

### 5.3 Server-side accuracy is correct for v1
- CNN classification + deterministic int8 ONNX ops → accuracy on the server and
  the Pi are mathematically identical. Latency and memory are hardware-dependent;
  accuracy is not.
- **Assumption to revisit** if TFLite candidates land post-v1: accuracy for TFLite
  recipes must be measured on-device, since TFLite kernels may round differently.

### 5.4 Winner selection rule
- Preference order wins among candidates that meet **all three** limits.
- `fp32` first (no accuracy sacrificed if the Pi can run it).
- Then `int8_k1, int8_k2, int8_k4, int8_full` in that order.
- If no candidate meets all limits → `no_fit`. Dashboard names the tightest-breached limit.
- UI allows the user to override and download any other candidate (with a label).

### 5.5 Error discipline
- **Transient** errors (network blip, 5xx, EOF, connection reset): retry with
  backoff. Mid-demo fix enforced this in `pair.go`.
- **Persistent** errors (ENOSPC, OOM, bench crash, revoked token): record
  `failure_reason`, move on. Never retry a persistent failure.
- A dead candidate does not kill the whole job. The job terminates on `no_fit`
  (any candidate `completed`), `failed` (all candidates `failed`/`skipped`), or
  `succeeded` (a winner was found).

### 5.6 Dataset handling
- Required structure: `calibration/{class_a,class_b,…}/*.{jpg,png}` and
  `eval/{class_a,class_b,…}/*.{jpg,png}`. Classes must match between the two splits.
- Calibration validation is strict (≥ 100 images, class overlap enforced).
- Eval validation is lenient (unreadable images are dropped, accuracy is averaged
  over what's left).
- Dataset is deleted from server disk on terminal job states (`succeeded`,
  `no_fit`, `failed`, `cancelled`). Pre-processed `inputs.npy` kept only while job
  runs.

### 5.7 Pi-side storage (survives reboots)
- `~/.config/edgemason/config.json` — `device_token`, `device_id`, `server_url`.
- `~/.local/share/edgemason/venv/` — Python env with `onnxruntime`, `numpy`, `pillow`.
- `~/.local/share/edgemason/bench/bench.py` — benchmark script.
- `~/.local/bin/edgemason-agent` — Go binary.
- `/etc/systemd/system/edgemason-agent.service` — systemd unit (enabled at boot).
- `~/.cache/edgemason/jobs/{job_id}/` — ephemeral job cache.

### 5.8 Agent idempotence
- `pair` creates persistent state; running it when already paired should refuse,
  not overwrite, unless `--force` (not yet implemented; add in Phase 4c).
- `setup` is fully idempotent — rerun safely if the venv or systemd install fails.

---

## 6. Known constraints and gotchas (discovered during the demo)

- **Laptop-hotspot NAT** (NetworkManager `nm-shared` zone) blocks TCP forwarding
  from the Pi by default. Fix: `sudo firewall-cmd --zone=nm-shared --add-masquerade`
  + `sudo sysctl -w net.ipv4.ip_forward=1`.
- **Port 8000 must be opened** in the `nm-shared` zone:
  `sudo firewall-cmd --zone=nm-shared --add-port=8000/tcp`.
- **pypi.org can be ISP-blocked** in some regions. Workaround:
  `export UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple/` before `setup`.
  The `install.sh` for Phase 4c must bake in a mirror fallback.
- **Server URL (`http://10.42.0.1:8000`) is laptop-specific** — if the laptop
  changes network or someone else runs the server, the Pi's stored config becomes
  stale and the agent must be re-paired. Phase 4b (public deploy) eliminates this
  because the agent will point at `https://edgemason.com` (or similar) forever.
- **uvicorn `--reload`** can drop idle connections during long polls. Use
  `uvicorn app.main:app --host 0.0.0.0 --port 8000` (no `--reload`) for Pi-involved
  flows.

---

## 7. Current repository state (as of handoff)

- Branch: `main` at `8011603` (merge: spec/P3-device-measurement + fix/P3-progress-notes).
- Clean worktree, one local branch (`main`), one remote (`origin/main`).
- Uncommitted: `.gitignore`, `agent/cmd/edgemason-agent/pair.go` — commit before Phase 4a.
- Repo on GitHub: `https://github.com/edgemason/edgemason-web` (private, owner `edgemason`).

---

## 8. Phase 4 plan — pre-launch

Phase 4 is split into five sequential sub-phases. **Only Phase 4a is in active
design;** 4b–4e are scoped but not yet speced. Each will go through the standard
interview → spec → executor → integrator cycle.

### 4a — Authentication (in design)

Make the system multi-user. Replace `X-Dev-User` with real third-party sign-in.

**Open decision pending user:** **Clerk** vs **Google OAuth via Authlib**.

- Both land third-party sign-in with no password handling on our server.
- Clerk: ~10 LOC in our repo, external dependency, prebuilt sign-in UI, free to 10k MAU.
  Primary value is React components; with Jinja, uses only its Account Portal
  (hosted sign-in page). Still a clean fit.
- Authlib: ~150 LOC in our repo, no external dependency, write our own sign-in
  page as a Jinja template. Google first; GitHub as a second provider adds ~1 hour.
- **Recommendation**: Clerk, given the user wants to avoid credential risk entirely
  and the dependency is reversible.

**Locked regardless of which path:**
- Session cookies (HTTP-only, Secure, SameSite=Lax, signed).
- Session TTL 30 days, rolling (extended on each hit).
- Logout deletes the session server-side, not just the cookie.

**Database change** — migrate the `users` table:
```sql
ALTER TABLE users
  DROP COLUMN handle,
  ADD COLUMN external_sub TEXT UNIQUE NOT NULL,  -- google_sub or clerk_user_id
  ADD COLUMN email TEXT NOT NULL,
  ADD COLUMN display_name TEXT,
  ADD COLUMN avatar_url TEXT,
  ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
```
`account_salt` stays unchanged. Every other table's `owner_id` foreign key is
unaffected because `users.id` remains the primary key.

**What stays identical:** every endpoint, every test (except the handful using
`X-Dev-User`), the Pi protocol, isolation logic.

### 4b — Deployable (planned)

Make a redeploy survivable. Make the public URL real.

- **Object storage**: swap filesystem writes in `app/storage.py` and `app/optimizer/*`
  to an S3-compatible client (Cloudflare R2 or Backblaze B2). Cheap, no egress fees on R2.
- **Managed Postgres**: provision via Fly Postgres or Neon. Delete the docker-compose DB from prod.
- **Deploy target**: Fly.io for the backend. Custom domain + HTTPS via Fly's built-in certs.
- **Health check endpoint**: `GET /healthz` returning 200 when DB and R2 are reachable.
- **Session cookie flags**: Secure (requires HTTPS), HttpOnly, SameSite=Lax.
- **Secrets**: Fly secrets for `DATABASE_URL`, `R2_ACCESS_KEY`, `R2_SECRET_KEY`,
  `CLERK_SECRET_KEY` (or `GOOGLE_CLIENT_SECRET`), `SESSION_SECRET`.
- **Logging**: structured JSON to stdout (Fly collects automatically).

### 4c — Agent distribution (planned)

Make the Pi onboarding one command.

- **GitHub Actions release pipeline**: on `git tag v*`, build `linux/arm64`,
  `linux/armv7`, `linux/amd64` with `CGO_ENABLED=0`, attach to the GitHub release.
- **install.sh** served at `https://edgemason.com/install`:
  - Detect arch, download matching binary.
  - Install to `~/.local/bin/edgemason-agent`.
  - Install uv (if missing), build the venv, install `onnxruntime`, `numpy`,
    `pillow` with a mirror fallback (Tsinghua as fallback when pypi.org times out).
  - Install systemd unit (prompt for sudo).
  - End with instructions to run `edgemason-agent pair` (or auto-run it if a
    `--pair` flag was passed).
- **Agent version compatibility**: server rejects agents on a known-broken version
  with a clear error, not a 500. Store supported range in a constant.

### 4d — Real-model validation (planned, **non-negotiable**)

Run a real model (MobileNetV2 or a small ResNet) + a real small dataset through
the full loop on real Pi 5. Confirm:
- int8 artifacts are visibly smaller (~4× for MobileNet vs toy).
- Latency improves meaningfully (fp32 → int8 should show ~2–4× speedup).
- Accuracy drop values are non-zero and sensible (toy = 1.000; real should show
  spread across candidates).
- Sensitivity scan picks defensible layers (spot-check against ORT's own
  recommendations).

**This is the first time we'll know if the product does what it claims on
non-trivial inputs.** No launch without it.

### 4e — Safe for strangers (planned)

- **Rate limits** on pair endpoints (per IP), token endpoint (per IP), upload
  endpoints (per device_token + per user).
- **CSRF** on HTML forms (starlette-csrf or equivalent).
- **Per-user quotas**: max concurrent jobs (3), max stored dataset size (1 GB),
  max model size (64 MB — already enforced in P2).
- **Terms + Privacy pages**: template-based (termly.io), link in footer.
- **Account deletion**: endpoint cascades `users → devices → jobs → reports →
  candidates → artifacts`. Verified complete, not just soft-deleted.
- **Error reporting**: Sentry free tier.
- **Account page**: list paired devices, revoke device tokens individually.

### Post-v1 (explicitly out of scope)

- Payments / usage metering (Stripe).
- WebSocket replacing polling.
- TFLite candidates.
- fp16 candidates.
- Non-CNN models (transformers, regression models).
- Public "share this job result" link.
- Multi-device concurrent benchmarking on one job.
- Enterprise features (SSO, audit logs).
- Mobile app.

---

## 9. Workflow (how we build phases)

1. **Interview the integrator** (Mayank) on open decisions; use `AskUserQuestion`
   where multiple paths are defensible.
2. **Write the spec** to `docs/specs/P<N>-<name>.md`. Mark `draft — pending
   Mayank approval` in the status line.
3. **On approval**, status line → `approved by Mayank <date>`.
4. **Create worktree + branch**:
   ```bash
   git worktree add ../edgemason-web-P<N> -b spec/P<N>-<name> main
   cp docs/specs/P<N>-<name>.md ../edgemason-web-P<N>/P<N>-SPEC.md
   ```
5. **Hand off to the executor** (Hydrogen) with:
   > Read `./P<N>-SPEC.md` and implement it. Follow §6 strictly: worktree only,
   > never touch `../edgemason-web`, never commit `docs/` or `P<N>-SPEC.md`,
   > never push, never merge. Commit on branch `spec/P<N>-<name>`. Hand back
   > when §7 acceptance is green.
6. **On return, the integrator reviews** against §7, runs the test suite in the
   worktree, and merges with `--no-ff`:
   ```bash
   git merge --no-ff spec/P<N>-<name> -m "merge: spec/P<N>-<name> (<one-line summary>)"
   git push origin main
   git worktree remove ../edgemason-web-P<N>
   git branch -d spec/P<N>-<name>
   ```
7. **Follow-up fixes** go on `fix/P<N>-<name>-<slug>` branches, merged the same way.

---

## 10. Key file locations

### Server (Python / FastAPI)
- `server/app/main.py` — FastAPI factory, lifespan.
- `server/app/routes/*.py` — pairing, uploads, jobs, work, pages.
- `server/app/optimizer/*.py` — sensitivity, quantize, dataset, inputs, evaluate, gate, rank, runner.
- `server/app/models.py` — SQLAlchemy ORM.
- `server/app/security.py` — token hashing, HMAC fingerprinting.
- `server/alembic/versions/*.py` — migrations.
- `server/tests/*.py` — pytest suites.
- `server/templates/` — Jinja HTML (removed in future frontend swap).

### Agent (Go)
- `agent/cmd/edgemason-agent/main.go` — CLI entrypoint.
- `agent/cmd/edgemason-agent/{doctor,pair,report,setup,work}.go` — subcommands.
- `agent/internal/doctor/` — capability collection, verdict codes.
- `agent/internal/pysetup/` — venv install helpers.
- `agent/assets/bench.py` — on-device benchmark script.

### Contracts
- `contracts/capability-report.v1.schema.json` — the JSON schema for doctor reports.
- `contracts/verdict_cases.json` — 13 fixture cases pinning the doctor's codes.

### Ops / infra
- `docker-compose.yml` — local Postgres (dev only).
- `mise.toml` — tool versions + task aliases.
- `.env.example` — required env vars.
- `.gitignore` — excludes `docs/`, `*capture*.json`, local caches, built binaries.

---

## 11. Quick commands reference

**Local dev up:**
```bash
docker compose up -d db
cd server && uv run alembic upgrade head
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**Local dev down:**
```bash
docker compose down     # data preserved in volume
```

**Run server tests:**
```bash
cd server && uv run pytest -q
```

**Run agent tests:**
```bash
cd agent && go test ./... && CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build ./...
```

**Build Pi binary:**
```bash
cd agent && CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -o /tmp/edgemason-agent ./cmd/edgemason-agent
```

**Query job candidates DB (proof-of-work):**
```bash
docker exec -it edgemason-web-db-1 psql -U edgemason -d edgemason -c "SELECT recipe, latency_p50_ms, memory_peak_mb, agent_version, bench_version FROM job_candidates WHERE job_id=1 ORDER BY id;"
```

---

## 12. Decisions still open (as of handoff)

1. **Auth provider**: Clerk vs Google OAuth via Authlib. **Recommendation: Clerk.**
   Lock during Phase 4a interview.
2. **Frontend stack post-v1**: keep Jinja+HTMX, or swap to Next.js + Tailwind +
   shadcn/ui. User-leaning toward swap but deferred. Lock before Phase 5.
3. **Object storage provider**: R2 vs B2. **Recommendation: R2** (zero egress fees).
   Lock during Phase 4b interview.
4. **Deploy target**: Fly.io vs Railway vs Hetzner. **Recommendation: Fly.io**
   (managed Postgres, HTTPS, simpler for solo). Lock during Phase 4b interview.
5. **Agent auto-update**: how aggressive, when to refuse old versions. Lock during
   Phase 4c interview.
6. **Real-model smoke test**: which model + which dataset for Phase 4d.
   **Recommendation**: MobileNetV2 (ONNX Model Zoo) + a 2-class ImageFolder subset of
   ImageNet or a domain-specific set the integrator provides.

---

