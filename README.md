# SystemJ · Mallick Jewellers QR Review Assistant

**Developed by:** pixoraa.ai  
**Client:** Mallick Jewellers · Amta, Howrah<br>
**Category:** Gold, Silver & Diamond Jewellery  
**Location:** Amta, Howrah, West Bengal, India<br>
**Languages:** English and Bengali (বাংলা)

Two clean, independent interfaces powered by Python Flask, SQLite (local), and Upstash Redis REST API (production on Vercel):

1. **Customer Review Preview (`/`, `/r`)** — immediate, single-screen luxury mobile preview with one neutral editable visit starter, `বাংলা / English` toggle, primary **Copy & Continue** CTA, and equal **Open Google directly** option. Zero questionnaires, mandatory typing, logins, ratings, or multi-step screens.
2. **Admin Dashboard (`/admin`)** — password-protected SaaS dashboard with session expiration & logout, live **ON/OFF** toggle, permanent QR preview & **PNG / SVG** download, **Copy Customer URL**, real usage analytics, language split, anonymized recent activity, and **dynamic neutral starter inventory management**.

---

## Architecture & Persistence

| Environment | Storage Backend | Concurrency Guarantee |
| --- | --- | --- |
| Local development / tests | **SQLite** (`local.sqlite3`) | `WAL` mode + `BEGIN IMMEDIATE` transactions + unique primary keys |
| Production (**Vercel**) | **Upstash Redis REST API** | Atomic single-slot hash-tagged **Lua `EVAL`** scripts (`mj:{CAMPAIGN_ID}:state`) |

- **No writable local JSON state on Vercel.**
- **Fail-closed on Redis outage:** If `VERCEL` or Redis credentials are set and Redis is unreachable, endpoints return HTTP `503` (never silently falling back to ephemeral storage).
- **Exact permanent QR URL:** Always `{PUBLIC_URL}/r`. Turning OFF pauses new previews and `/go` redirects while preserving all history; turning ON reactivates the exact same QR code.
- **Honest metrics:** Clipboard copy events and Google redirect events reflect app interactions only—never confirmed Google reviews or star ratings.

---

## Project Structure

```text
app.py                  # Main Flask app factory & WSGI entrypoint
brand.json              # Business metadata, review_url (#lrd intact), profile_url
reviews.json            # 144 bilingual visit starters and 170 promotional texts
systemj/
  config.py             # Env parsing, URL validation, secrets
  inventory.py          # Neutral starter validator, normalizer, SHA-256 hashing
  store.py              # Dual backend: SQLiteStore & UpstashRedisStore (Lua EVAL)
  auth.py               # Signed expiring HttpOnly session cookies, CSRF & logout
  qr.py                 # High-contrast emerald PNG & SVG QR generator
scripts/
  build_reviews.py      # Rebuilds starters and retains tagged promotional copy
templates/
  scan.html             # Single-screen luxury customer review preview
  admin_login.html      # Owner sign-in screen
  admin.html            # SaaS owner dashboard
  error.html            # Branded paused / error page
static/
  css/tokens.css        # Emerald, champagne gold, warm ivory tokens + Bengali type
  css/scan.css          # Mobile-first preview (320px–1920px)
  css/admin.css         # Responsive dashboard styles
  js/scan.js            # Auto preview, sessionStorage cache, clipboard + fallback
  js/admin.js           # Live dashboard, QR download, inventory CRUD, activity feed
  mark.svg              # Mallick Jewellers crest mark
tests/                  # Automated unit, concurrency, Redis-mock, QR & Playwright tests
requirements.txt        # Pinned lightweight runtime dependencies
.env.example            # Documented environment variables
```

---

## Local Windows Setup (PowerShell)

1. Install Python 3.11+ and dependencies:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python -m pip install -r requirements.txt
   ```
2. Set environment variables (copy `.env.example` to `.env` or export in PowerShell):
   ```powershell
   $env:ADMIN_PASSWORD = .\.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(24))"
   $env:ADMIN_PASSWORD   # Save this password to log in locally
   .\.venv\Scripts\python app.py
   ```
3. Open:
   - **Customer URL:** `http://127.0.0.1:5000/r`
   - **Admin URL:** `http://127.0.0.1:5000/admin`

Log in with `ADMIN_PASSWORD`, turn the system **ON**, and open `/r`. Note: `PUBLIC_URL` stays empty locally, so printable QR generation is intentionally disabled until you configure a permanent public HTTPS origin (localhost QR codes are never generated for printing).

---

## Required Environment Variables

| Variable | Required | Description |
| --- | --- | --- |
| `ADMIN_PASSWORD` | **Yes** | Owner login password (**min 12 chars**; use 24+ random chars in production). Never committed. |
| `PUBLIC_URL` | Optional on the default Amta production domain | Permanent HTTPS origin **with no path/query/fragment**, e.g. `https://systemj-mallick-jewellers-amta.vercel.app`. QR always points to `{PUBLIC_URL}/r`. |
| `UPSTASH_REDIS_REST_URL` | **Yes (Prod)** | Upstash Redis REST endpoint (`https://...`). Vercel Marketplace KV alias `KV_REST_API_URL` is also supported. |
| `UPSTASH_REDIS_REST_TOKEN` | **Yes (Prod)** | Writable Upstash Redis REST token. Alias `KV_REST_API_TOKEN` is also supported. |
| `CAMPAIGN_ID` | Optional | Namespace key for Redis/SQLite state (default: `amta-v1`). Changing it isolates a new campaign without wiping old history. |
| `SESSION_SECRET` | Optional | Explicit HMAC signing secret for admin cookies (deterministically derived from `ADMIN_PASSWORD` across serverless invocations if omitted). |
| `SESSION_TTL_SECONDS` | Optional | Admin session lifetime in seconds (default: `43200` = 12 hours). |
| `RATE_LIMIT_PREVIEW_MAX` | Optional | Max `/api/preview` requests per window per IP (default: `30`). |
| `RATE_LIMIT_PREVIEW_WINDOW` | Optional | Rate limit window in seconds (default: `60`). |
| `RATE_LIMIT_EVENT_MAX` | Optional | Max `/api/event` requests per window per IP (default: `60`). |
| `RATE_LIMIT_LOGIN_MAX` | Optional | Max `/admin/login` attempts per window per IP (default: `10`). |
| `RATE_LIMIT_LOGIN_WINDOW` | Optional | Login rate limit window in seconds (default: `900`). |
| `LOCAL_DB` | Optional | SQLite file path for local dev only (default: `local.sqlite3`). Ignored on Vercel. |

---

## Upstash Redis & Vercel Deployment Guide

1. **Create Upstash Redis Database:**
   - Open your Vercel project → **Marketplace / Storage** → add **Upstash Redis** (or create a dedicated DB at [upstash.com](https://upstash.com)).
   - Choose a **persistent** database **without eviction** so issued ID history is never evicted.
   - Copy `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` (use a **writable** token, not read-only).
   - Keep **Production** isolated from Preview deployments.

2. **Deploy to Vercel:**
   - Create a separate Vercel Flask project from this standalone repository. The Flask entry point is `app.py`. Use `main` as the production branch.
   - Use a new owner password and the Amta project's actual domain. The campaign defaults to `amta-v1`. Overrides on Vercel must start with `amta-`. Use a dedicated Upstash database exclusively for Amta. Do not reuse any credentials from other stores.
   - Under **Settings → Environment Variables** (Production), add:
     - `ADMIN_PASSWORD`
     - `PUBLIC_URL` (your permanent assigned HTTPS domain, e.g. `https://your-project.vercel.app`)
     - `UPSTASH_REDIS_REST_URL`
     - `UPSTASH_REDIS_REST_TOKEN`
     - `CAMPAIGN_ID` (`amta-v1`)
   - Redeploy so the variables take effect.

3. **Activate & Print QR:**
   - Visit `https://<your-domain>/admin`, sign in with `ADMIN_PASSWORD`, and click **Turn ON System**.
   - Download the **PNG** or **SVG** QR code.
   - Scan the printed proof on both **Android Chrome** and **iPhone Safari** before placing it in-store.
   - **Never submit test reviews to Google.**

4. **Check Health:**
   - `GET https://<your-domain>/health` should return:
     ```json
     {"active": true, "backend": "upstash-redis", "status": "ok", "storage_ok": true}
     ```

---

## Running Tests

```powershell
python -m pip install pytest playwright opencv-python-headless
pytest -v
```

To install Chromium for Playwright browser tests if needed:
```powershell
python -m playwright install chromium
```

---

## Policy & Honest Scope Note

Google asks merchants to avoid influencing review ratings or wording ([Contribution Policy](https://support.google.com/contributionpolicy/answer/7400114?hl=en)). SystemJ provides **strictly neutral, editable visit statements** with zero unverified purchases, prices, purity claims, sentiment, or star ratings, plus an equally accessible **Open Google directly** button. This tool is **not** represented as Google-approved.
