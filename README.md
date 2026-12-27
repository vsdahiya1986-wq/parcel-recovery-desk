# Parcel Recovery Desk

Based on [ndr-rescue](https://github.com/vsdahiya1986-wq/ndr-rescue), with a new user interface (`app/pages/`). The agent, TMS client and evals come from that project.

Chats with customers after a failed COD delivery, in English, Hinglish, Hindi and Tamil. It fixes the problem and writes the result to the TMS, once.

```
TMS (webhook + poll) -> agent -> web chat -> customer says yes -> TMS write-back
                          |                                          |
                          +---------- ops console and timeline ------+
```

The AI only labels each message. Code checks the rules, asks to confirm, and writes. Read [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md), [docs/discovery.md](docs/discovery.md) and [docs/eval_report.md](docs/eval_report.md).

## Run on your computer
```
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     (Linux/Mac: .venv/bin/pip)
copy .env.example to .env and fill it in              (DATABASE_URL is not needed here)
.venv/Scripts/python evals/run_local.py               (starts its own Postgres, port 8000)
```
A TMS sandbox key: `curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants -H "Content-Type: application/json" -d '{"name":"me"}'`

## Test
```
pytest                                         all tests, with a fake TMS that breaks and loses replies
python evals/run_eval.py rules                 300 sample chats
python evals/live_check.py https://your-app    31 full chats through the eval hooks, checked in the real TMS
```

## Deploy
`render.yaml` creates the web service and Postgres on Render. No secret has to be typed: Render makes the console password (see Environment there) and the app makes its own TMS sandbox key. Add `AI_API_KEY` in Environment to switch the AI on; without it the keyword rules answer. Use one worker process only. After a push, press Manual Deploy.

## Eval hooks (on when EVAL_HOOKS=1)
- `POST /api/eval/conversations` `{"awb","tms_api_key"}`
- `POST /api/eval/conversations/{id}/messages` `{"text"}`

## Rules per brand
`brands.json`: `tone` (formal or friendly), `actions` the bot may do, `languages`.
