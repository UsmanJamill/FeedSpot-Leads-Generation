# WordPress Blog Finder — API + n8n Workflow

This package has everything needed to move your local test script onto
Railway and connect it to n8n Cloud.

## Files

- `app.py` — Flask API wrapping your original scraping/detection logic
  (unchanged core functions: `extract_links`, `check_wordpress`,
  `extract_post_dates`). Adds two routes: `/health` and `/check-sites`.
- `requirements.txt` — Python dependencies.
- `Procfile` / `railway.json` — tells Railway how to start the app.
- `n8n_workflow.json` — importable n8n workflow (Schedule Trigger →
  Google Sheets → Railway API → Google Sheets → Error alert).
- `.gitignore`

---

## Step 1 — Push this to GitHub

```bash
cd wp-finder-api
git init
git add .
git commit -m "Initial WordPress finder API"
```

Create a new repo on GitHub (private is fine) and push:

```bash
git remote add origin https://github.com/<you>/wp-finder-api.git
git branch -M main
git push -u origin main
```

## Step 2 — Deploy to Railway

1. Go to [railway.app](https://railway.app) → **New Project** → **Deploy
   from GitHub repo** → select `wp-finder-api`.
2. Railway auto-detects Python + the `Procfile` and starts building.
3. Once deployed, go to **Settings → Networking → Generate Domain**.
   You'll get a permanent URL like
   `https://wp-finder-api-production.up.railway.app`.
4. Go to **Variables** tab and add:
   | Key | Value |
   |---|---|
   | `API_KEY` | any long random string you choose, e.g. `k8f3-9xJ2-random-secret` |
   | `MAX_WORKERS` | `5` (optional, default is 5) |
   | `MIN_DELAY` | `0.5` (optional) |
   | `MAX_DELAY` | `1.5` (optional) |

   **Save the `API_KEY` value** — you'll paste it into the n8n HTTP
   Request node's header.

5. Test it's alive:
   ```bash
   curl https://YOUR-APP.up.railway.app/health
   ```
   Should return `{"status": "ok", ...}`.

6. Test the real endpoint:
   ```bash
   curl -X POST https://YOUR-APP.up.railway.app/check-sites \
     -H "X-API-Key: YOUR_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"retry_websites": ["https://wordpress.org"]}'
   ```

## Step 3 — Import the n8n workflow

1. In n8n Cloud: **Workflows → Import from File** → select
   `n8n_workflow.json`.
2. Open each **Google Sheets** node and select your own Google Sheets
   credential (n8n will prompt you to re-select since credential IDs
   don't transfer between accounts).
3. In every Google Sheets node, replace `PUT_YOUR_GOOGLE_SHEET_ID_HERE`
   with your actual Sheet ID (from the sheet's URL).
4. Open **Call Railway API /check-sites** (HTTP Request node):
   - Replace the URL with your real Railway URL.
   - Replace `PUT_YOUR_API_KEY_HERE` with the same `API_KEY` value you
     set in Railway.
5. Open the **Slack: Alert on Failure** node (optional) — select your
   Slack credential and channel, or delete this node and swap in an
   Email node if you prefer email alerts instead.
6. Create your Google Sheet named **"WordPress Blog Finder"** with 3
   tabs and these exact header rows (row 1):

   **Sources**
   `Source URL | Category | Status | Last Run Date | Links Found`

   **Failed**
   `Website | Reason | First Failed Date | Last Checked Date | Retry Count`

   **WordPress**
   `Website | Reason | Last Post Dates | First Detected Date | Last Checked Date`

7. Add a test row in `Sources` with `Status = Pending` and a real
   source URL.
8. Run the workflow manually once (bottom "Execute Workflow" button)
   to confirm the full chain works end to end before turning on the
   schedule.

## Notes / things worth knowing

- **Only one Pending source is processed per run** (see the "Build API
  Payload" code node) — this keeps each run's size predictable. If a
  source page has many links, all of them are still checked in that
  one run; you just won't start two source pages in the same run.
  Remove the `[0]` in that node if you'd rather queue every pending
  row's links into a single big batch.
- **Timeouts:** checking a large batch of sites can take a while.
  Gunicorn and the HTTP Request node are both set to a 600-second
  (10 min) timeout. If a single Source page routinely produces 100+
  links, consider lowering it or splitting Sources into smaller
  batches.
- **Removing succeeded sites from the Failed tab** is done by reading
  the whole tab, filtering out matches, clearing the sheet, and
  rewriting the rest — n8n's Google Sheets node has no direct
  "delete row by matching column" action, so this is the standard
  workaround.
- **Railway billing:** the $5 trial credit lasts 30 days or until used
  up, whichever comes first. After that you're on the Hobby plan
  (~$5/month) to keep the app running continuously. Check Railway's
  usage dashboard occasionally.
- **Security:** the `/check-sites` route requires the `X-API-Key`
  header to match your Railway `API_KEY` variable, so random internet
  traffic can't trigger your scraper. `/health` is left open
  (Railway/you can ping it anytime) since it does nothing sensitive.
