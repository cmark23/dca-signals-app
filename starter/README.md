# My DCA signals (private data)

This private repository holds **your** data for the DCA Signals app:

| File | What |
|---|---|
| `data/settings.json` | your assets, brokers and trigger settings (edit in the app → Triggers) |
| `data/transactions.json` | your buys/sells (import a CSV in the app → Portfolio, or confirm buys in To do) |
| `data/push.json` | devices that receive notifications (managed in the app → Connect → Notifications) |
| `data/todo.json`, `signals.json`, `portfolio.json`, `state.json`, `universe.json` | written by the engine |

The engine runs every weekday at 22:30 (Berlin) via `.github/workflows/signals.yml` and always uses the latest version from `cmark23/dca-signals-app`.

App: https://cmark23.github.io/dca-signals-app/  ·  Setup guide: https://github.com/cmark23/dca-signals-app/blob/main/SETUP.md
