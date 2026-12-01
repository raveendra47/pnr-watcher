# PNR Watcher (GitHub Actions)

Minimal standalone PNR status watcher that runs every 3 hours on GitHub Actions and sends Telegram (and/or Email) alerts when your ticket status transitions.

## 1. Create a Private GitHub Repository
Create a **private** repository on GitHub (for example `pnr-watcher`).

## 2. Add Repository Secrets
In your GitHub repo go to **Settings → Secrets and variables → Actions → New repository secret** and add:

* `PNR_NUMBER` — Your 10-digit PNR number
* `TELEGRAM_BOT_TOKEN` — From `@BotFather` *(if you pasted an old token anywhere, run `/revoke` in `@BotFather` and use the new one)*
* `TELEGRAM_CHAT_ID` — Your numeric Telegram chat ID

Optional (if you also want Email alerts):
* `SMTP_USER` — Gmail address
* `SMTP_PASS` — Google 16-char App Password
* `ALERT_EMAIL_TO` — Recipient email address

Optional **Repository Variables** (**Variables** tab next to Secrets):
* `PNR_TRIGGER` — `to_cnf` *(default)*, `rac_to_cnf`, or `any_change`
* `PNR_NOTIFY` — `console,telegram` *(default)*, `console,email`, or `all`

## 3. Push `pnr_watcher` to GitHub
From inside the `pnr_watcher` directory:
```powershell
cd d:\Codes\Python\Railways\pnr_watcher
git init
git add .
git commit -m "Add 3-hour PNR watcher"
git branch -M main
git remote add origin https://github.com/<your-username>/<your-private-repo>.git
git push -u origin main
```

## 4. Test from GitHub Actions
1. Open the **Actions** tab in your GitHub repo.
2. Select **PNR Status Watch** → **Run workflow**.
3. Check **Send a test alert immediately** (`test_alert: true`) → **Run workflow**.
4. Confirm you receive the Telegram card from GitHub Actions, then run once with `test_alert: false` to initialize the cached state.

> **Note:** GitHub Actions scheduled crons (`0 */3 * * *`) run automatically every 3 hours UTC, though exact start times may vary by a few minutes during peak load. If RailYatri blocks a datacenter IP on a run, the step exits non-zero so GitHub Actions surfaces the error.
