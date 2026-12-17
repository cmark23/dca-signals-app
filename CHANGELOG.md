# Changelog

## 2.7.0 – 2026-12-17
- New **Company & financials** block on every asset page (below Score history): what the company does, next earnings date and an automatic quick read (strengths and watch points such as dilution, cash burn, high short interest or a high valuation vs. peers).
- Key figures with an **industry peer comparison** (median of the 10 largest companies in the industry): growth, margins, return on equity, free cash flow, net cash/debt, valuation, dividend yield, share-count change.
- Revenue/profit trend chart (4 years or recent quarters, tap a period for details), analysts (ratings, price targets, earnings surprises), ownership & insider trades, full business description.
- ETFs show fund facts, top 10 holdings and sector split. Data refreshes weekly and with every Run now.

## 2.6.1 – 2026-12-08
- Funds without a market price (e.g. an insurer's own fund) can be valued at their statement price (`"statement_price": true` on the booking) without a recurring "no price" to-do.
- rentablo import skips brokers whose bookings come from another source (`"import_source"` in the broker settings).

## 2.6.0 – 2026-12-08
- New **Discover** tab: a hidden-gem screen of ~650 US and European small/mid caps. Scores growth, quality, valuation, analyst EPS revisions, insider buying, momentum and how few analysts follow a stock; shows the top 15 with strengths, risks and a one-line business summary. Cyclicals (shipping, miners, energy) are flagged and not rated as cheap on peak earnings; at most 2 ideas per industry.
- Refreshes with every "Run now" / "Run & summary push" (and the Refresh button in the tab), otherwise weekly. "Add to watchlist" adds an idea as a watch-only asset.

## 2.5.2 – 2026-12-04
- Fix: after a test notification, later runs ("Run now", "Add & run", even the nightly run) were skipped, so newly added assets never appeared. Test requests now only affect the run they start.
- Assets you just added show right away as "waiting for run"; after a run the app checks that every tracked asset is in the results and tells you if one is still missing.

## 2.5.1 – 2026-12-04
- A removed asset no longer lingers in the Signals list until the next engine run, and removing it again no longer shows “not found”.

## 2.5.0 – 2026-12-03
- Setup wizard in the app: creates your private repository and access key with pre-filled GitHub forms, installs the workflow files and settings for you and starts the first run – about 5 minutes, no file copying.
- Built-in notifications: enable them per device under Connect → Notifications (phone and PC, iPhone via the Home Screen app). The engine sends them directly; ntfy keeps working and is now optional. Includes a test button and a device list.
- Connect another device: QR code or link that opens the app already connected.
- New repositories without data show "Waiting for the first run" with the run status instead of an error. App icons as PNG for better installation on Android and iPhone.

## 2.4.2 – 2026-12-03
- Price chart: 20Y range (monthly closes); the engine now loads 20 years of history.

## 2.4.1 – 2026-12-03
- Backup morning run (05:15 Berlin) in case GitHub skips the evening schedule; runs can also be started by committing data/run_request.json.
- 5Y/10Y show a note when the long history isn't available yet instead of silently showing 1Y.

## 2.4.0 – 2026-12-03
- Price chart: 5Y and 10Y ranges (weekly), plus tools: Fibonacci retracement, My buys (your trades as dots and your average cost line) and log scale.
- Remove an asset from its page or from Triggers, with a confirmation dialog. Transactions and holdings are kept.
- Backtest chart: tap legend entries to show or hide lines (including the invested amount).

## 2.3.1 – 2026-12-03
- Every release now also refreshes the share kit (INVITE.md, guides, starter files, dca-signals-share-kit.zip) in the public repo.

## 2.3.0 – 2026-12-03
- Backtest (Portfolio tab): replays the market regime, price-based asset scores, hysteresis and trims over 5 or 10 years and compares plain DCA, signal DCA with and without trims, and the Nasdaq-100. Runs monthly and on demand.
- Per-asset "never trim" switch for intentional overweights.

## 2.2.0 – 2026-12-02
- Shareable: anyone can set up their own copy with a private data repo; the app and engine are served from cmark23/dca-signals-app (always latest). See SETUP.md or AGENT_SETUP.md.
- Starter package (two workflow files); the engine creates default settings on the first run.
- App: welcome screen when not connected, `?repo=owner/name` link pre-fills Connect, "+ Add broker".
- Notifications link to the shared app by default.

## 2.1.3 – 2026-12-02
- Charts: press and slide to move the crosshair; it stays after you release and clears on the next tap (mouse: hover, click to pin). Horizontal slides no longer scroll the page.

## 2.1.2 – 2026-12-02
- Symbol search can also be started by committing data/search_request.json (several queries, optional price check per listing).

## 2.1.1 – 2026-12-02
- Dashboard updates show up immediately (the offline cache no longer serves a stale page after a release).

## 2.1.0 – 2026-12-02
- Add asset: search by name, symbol or ISIN. Instant results from your holdings, your assets and ~130 popular assets; "Search all markets" queries Yahoo (all listings). Picking a result fills symbol, name, type and broker.
- Holdings not yet tracked are suggested when the dialog opens.
- Plan to-do says "start" when no savings plan exists yet.

## 2.0.3 – 2026-12-02
- Holdings whose ISIN has no Yahoo listing stay in the portfolio at their last trade price (with a to-do to add a symbol); lookups retry weekly.
- rentablo import merges with buys already confirmed in To do instead of double-counting them.

## 2.0.2 – 2026-12-02
- ISIN lookup only accepts listings with recent prices (prefers Xetra/Frankfurt) and retries other listings when one has no data.

## 2.0.1 – 2026-12-02
- Split rows are stored for reference; they adjust share counts only when marked `apply: true` (broker exports are usually already split-adjusted).
- Extra brokers (E*Trade, Prosperity, Sutor) for imported history.

## 2.0.0 – 2026-12-02
- Engine moved to its own private repo; data repos call it via `cmark23/dca-signal-engine@v2` (updates arrive automatically).
- Any Yahoo-listed asset: stocks, ETFs, indices (watch-only), crypto, commodities, FX – with type-specific signals and EUR conversion.
- Per-asset broker (Scalable, Trade Republic, ING) and monthly amount.
- Portfolio tracking: positions, P/L, XIRR, per broker, value history; comparison vs Nasdaq-100 and plain DCA.
- To do inbox and action-only notifications: plan-rate changes before the broker cutoff, trims, buy confirmations, price alerts, data problems, token expiry.
- Failed runs send a push with a link to the log.
- Credit-spread signal: FRED retries plus HYG/IEF fallback.

## 1.0.0 – 2026-12-02
- First version: market regime (VIX term structure, breadth, credit), stock score, trim ladder, hysteresis, ntfy pushes, PWA dashboard.
