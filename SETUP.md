# DCA Signals – set up your own copy

DCA Signals watches your savings plans (stocks, ETFs, crypto …) and tells you when to **buy faster, slow down, pause or trim**. It also tracks your portfolio performance and keeps a short **To do** list. Pushes arrive on your phone only when you need to act.

- **App:** https://cmark23.github.io/dca-signals-app/ (phone and PC, always the latest version)
- **Your data:** stays in **your own private GitHub repository**. Nobody else can see it, including the author of the app.
- **Updates:** automatic. You never need to reinstall anything.
- **Cost:** free (GitHub free account). Notifications come straight from the app – no extra app needed.
- **Time:** about 5 minutes with the setup wizard.

## Fastest way: the setup wizard (recommended)
Open **https://cmark23.github.io/dca-signals-app/** (on iPhone/iPad: Share → *Add to Home Screen* first and open it from the icon) and follow the 5 steps:
1. **Private repository** – the GitHub form opens pre-filled; keep *Private* and press *Create repository*.
2. **Access key** – the GitHub form opens pre-filled (1 year, Contents/Actions/Workflows read and write); choose *Only select repositories → dca-signals*, generate, paste it into the app.
3. **Install** – the app adds the workflow files and settings to your repository and starts the first run.
4. **Notifications** – tap *Enable* on this device. Then use *Connect another device* to open the app on your phone with one QR scan and enable it there too.
5. **First assets** – search and add your savings plans.

The manual steps below do the same by hand.

> Prefer to be guided? Copy the prompt in [AGENT_SETUP.md](AGENT_SETUP.md) into an AI assistant (e.g. Claude) and it will walk you through every step.

This is a decision-support tool for your own savings plans, not investment advice.

---

## What you need
- A **GitHub account**. Create one free at https://github.com/signup.
- Optional: the **ntfy** app, only if you prefer it over the app's own notifications.

---

## Step 1: Create your private data repository
1. Open https://github.com/new
2. **Repository name:** `dca-signals`
3. Select **Private** (important).
4. Tick **Add a README file**.
5. Click **Create repository**.

## Step 2: Add the workflow files
These small files make GitHub run the engine for you every evening.

**File 1**
1. In your new repository click **Add file → Create new file**.
2. As the file name type exactly: `.github/workflows/signals.yml`. The slashes create the folders.
3. Open https://raw.githubusercontent.com/cmark23/dca-signals-app/main/starter/.github/workflows/signals.yml, select all, copy, and paste it into the editor.
4. Click **Commit changes…**, then **Commit changes**.

**File 2**: the same steps with
- file name `.github/workflows/search.yml`
- content from https://raw.githubusercontent.com/cmark23/dca-signals-app/main/starter/.github/workflows/search.yml

**File 3 (optional, for the backtest)**: the same steps with
- file name `.github/workflows/backtest.yml`
- content from https://raw.githubusercontent.com/cmark23/dca-signals-app/main/starter/.github/workflows/backtest.yml

## Step 3 (optional): ntfy notifications
You can skip this: the app has its own notifications (Step 6). Use ntfy only if you prefer it.
1. Make up a **long, random topic name**, e.g. `dca-anna-7Hq2xP9tLm4R`. Anyone who knows the name can read your notifications, so make it hard to guess.
2. In the ntfy app tap **+** and subscribe to that topic. On a PC you can also use https://ntfy.sh/app.
3. In your repository go to **Settings → Secrets and variables → Actions → New repository secret**:
   - **Name:** `NTFY_TOPIC`
   - **Secret:** your topic name
   - Click **Add secret**.

## Step 4: First run
1. Open the **Actions** tab of your repository. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **DCA signals** on the left, then **Run workflow → Run workflow**.
3. Wait 3–5 minutes until the run shows a green tick ✓. A `data` folder with your files now appears in the repository.
   - If the run is red, open it and look at the failed step. See *Troubleshooting* below.

## Step 5: Create the app's access token
The app needs a key to read and write **only this one repository**.
1. Open this pre-filled form: https://github.com/settings/personal-access-tokens/new?name=DCA+Signals+app&expires_in=366&contents=write&actions=write&workflows=write
   (or https://github.com/settings/personal-access-tokens/new and set name `DCA Signals app`, expiration 1 year)
2. **Repository access:** *Only select repositories* → choose `dca-signals`.
3. Check **Permissions → Repository permissions:** Contents, Actions and Workflows = Read and write.
4. Click **Generate token** and copy it (starts with `github_pat_`).

**Never send this token to anyone**, including chats or AI assistants. You only paste it into the app.

## Step 6: Connect the app
1. Open https://cmark23.github.io/dca-signals-app/ on your phone.
2. Go to the **Connect** tab and enter:
   - **Owner:** your GitHub username
   - **Repository:** `dca-signals`
   - **Branch:** `main`
   - **Token:** paste it
3. Tap **Save & reload**. You should see the market regime on the **Signals** tab.
4. Install it as an app:
   - **iPhone:** Share → *Add to Home Screen*
   - **Android / Chrome:** ⋮ → *Install app*
5. **Notifications:** Connect → **Notifications → Enable**. Tap **Send test notification**; it arrives within ~2 minutes. (iPhone/iPad: only works in the Home Screen app, iOS 16.4+.)
6. Other devices: Connect → **Connect another device** shows a QR code / link that opens the app already connected. Enable notifications there too. The token stays only in those browsers.

> Tip: the link `https://cmark23.github.io/dca-signals-app/?repo=YOURNAME/dca-signals` pre-fills owner and repository.

## Step 7: Add your assets
1. **Signals → + Add asset.** Search by name, symbol or ISIN (e.g. "Mirion", "MSCI World", "Bitcoin").
   - Not in the list? Tap **Search all markets**, which takes about a minute.
2. Pick the result, then choose:
   - **Broker:** where your savings plan runs
   - **Mode:** *buy* for savings-plan assets, *watch* for signals only
   - **Amount € / month:** your normal monthly amount
   - **Plan currently set €:** what your broker plan executes today (0 if none yet)
3. Tap **Add & run now**. Signals for the new asset appear after about 3 minutes.

## Step 8: Brokers and execution days
**Triggers → Brokers:** set the day your savings plan executes and how many days before it you want a reminder. Use **+ Add broker** if yours is missing. Save.

## Step 9 (optional): Import your history
**Portfolio → Import CSV.** Use a transaction export from rentablo or your broker; German and English column names are detected automatically. After the next run you'll see value, profit/loss, return per year, and a comparison with the Nasdaq-100 and with plain DCA.

---

## How it works day to day
- **Every weekday at 22:30 (Berlin time)** the engine scores the market (VIX term structure, market breadth, credit spreads) and each asset (trend, momentum, relative strength, earnings revisions and more).
- **You get a push only when you need to act:**
  - change a savings-plan rate shortly before your broker executes it
  - trim a position
  - confirm the month's buys
  - a price alert or a data problem
- **The To do tab** lists open actions. Tap **Done** once handled.
- **Triggers** lets you change every weight and threshold.

## Troubleshooting
| Problem | Fix |
|---|---|
| Run fails with *"Unable to resolve action cmark23/dca-signals-app"* | Check the `uses:` lines in your two workflow files match the starter files exactly. |
| Run fails at *Commit results* (permission denied) | In your repository: Settings → Actions → General → Workflow permissions → **Read and write permissions** → Save. Then run again. |
| App says *GitHub 401 / 404* | Token wrong or expired, or owner/repo misspelled. Check Connect, or create a new token (Step 5). |
| No push notifications | Connect → Notifications: is *This device* enabled? Allow notifications for the site in the browser/phone settings and tap *Send test notification*. On iPhone use the Home Screen app. With ntfy: the `NTFY_TOPIC` secret must match your topic exactly. |
| An asset shows *no data* | Use the Yahoo symbol of a listing with prices (e.g. `SAP.DE`, `EUNL.DE`, `BTC-USD`). Use *Search all markets* to find it. |

## Privacy
- Your settings, holdings and transactions live only in **your private repository**.
- The app page is public code that runs in your browser and talks directly to GitHub with your token. There is no server in between.
- The engine code is shared (`cmark23/dca-signals-app`) and contains no personal data.
