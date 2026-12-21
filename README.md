# reddit_scraper

Reddit comments -> local collector (Exorde). Runs only on a home machine (residential IPv4). Spec: `TZ_reddit_parser.md`.

## Setup
```
cp .env.example .env        # edit values, never commit .env
docker compose build
```
Code is baked into the image: after any change run `docker compose up -d --build`.
Config dir `./config` and `./data` are mounted as directories. `./data` must be writable by uid 1000.

## Step 0: collect HTML samples
```
mkdir -p data && sudo chown 1000:1000 data
docker compose run --rm parser python scripts/dump_samples.py
ls -la data/samples
```

## Run
```
cp .env.example .env     # set VPN_SUB_URL (secret, env only)
docker compose up -d --build
docker compose logs -f --tail=50
```
Metrics line every 30 s. Heartbeat: `data/heartbeat`. Spool (collector down): `data/spool/`, batches older than `SPOOL_MAX_AGE` (1800 s) are deleted (`spool_expired` counter).

## url-check VPN
`VPN_SUB_URL` -> vless subscription (re-downloaded every `VPN_SUB_REFRESH`=3600 s). All nodes run in one xray
(SOCKS 127.0.0.1:21000+N); every `VPN_TEST_INTERVAL`=600 s each node is probed against url-check, the lowest
median latency wins (switch only if >20% faster or current is dead). Fixed `URLCHECK_PROXY` disables the manager.
Check url-check answer format: `docker compose run --rm parser python scripts/check_urlcheck.py`
(with `URLCHECK_PROXY` set), or look for `vpn:` lines in the log.

## Checklist
- `docker compose logs parser | grep vpn` -> "vpn test: N/M alive", "vpn: using <node>"
- log line: `new/s` >= 10, `uc_known` low, `store_err=0`, `queue` stable
- stop collector 1 min -> `spooled` grows, process alive; start it -> spool drains

## Nodes mode (`SOURCE_MODE=nodes`)
Reddit is polled through the subscription nodes (one worker + one long-lived session per good node), home IP optionally
as one more worker (`NODE_INCLUDE_DIRECT`). Needs `VPN_SUB_URL`; `direct` stays the default.
```
# .env: SOURCE_MODE=nodes, VPN_SUB_URL=...
docker compose up -d --build
docker compose logs -f --tail=50 | grep -E "nodepool|new/s"
docker compose run --rm parser python scripts/scan_nodes.py     # per-node table (safari/chrome/codes/region)
```
- Start: all nodes are scanned (`NODE_SCAN_CONCURRENCY`), good = 200 with >=20 comments; log `nodepool: scan good=N/M`.
- A 403 never recreates the session (retry in the same one); 4 in a row -> quarantine `NODE_QUARANTINE`s, then session reset.
- Rescan every `NODE_RESCAN`s, on subscription change, or when good < `NODE_MIN_GOOD` (only nodes without a worker).
- `NODE_AUTOTUNE`: every `NODE_TUNE_WINDOW`s interval x0.9 (429<3%, empty<25%) / x1.25 (429>8% or empty>40%), rollback + 10 min
  freeze if new/s does not grow >3% in 2 windows; popular share auto 0.2-0.7. State: `data/nodepool.json`.
- Limiters (0 = off): `MAX_ITEMS_PER_SEC`, `MAX_PAGES_PER_SEC`, `MAX_GB_PER_DAY` (rolling 24h, `data/traffic.json`; 90% -> interval x2, 100% -> pause).
- `URLCHECK_CONCURRENCY` = parallel url-check batches (watch `uc_lat` and `queue`).
- Log fields: `nodes=good/total mb/s gb_day iv pop rep sat cold403 uc_lat queue rate_cap(in filtered)`.

### Nodes from a file
Put vless:// links (one per line, or base64) into `config/nodes.txt` (git-ignored) and set `VPN_NODES_FILE=/app/config/nodes.txt`
instead of `VPN_SUB_URL`. The file is re-read every `VPN_TEST_INTERVAL`s; node set changes restart xray automatically.

## Output rate (hot-reload, no restart)
`config/runtime.yaml`: `target_rate: 50` = unique (after url-check) comments/s sent to the collector, `0` = unlimited.
Edit the file and save: picked up within ~2 s (`docker compose logs | grep runtime`). Works because `./config` is mounted as a directory.
- Output is released in even 0.5 s slices; `buffer_seconds` of output are kept pre-fetched, so the flow does not stall during a request.
- Page requests are demand-driven (nodes and direct): fetch only while buffer + in-flight < `target_rate*buffer_seconds`.
- Check: `sent/s` ~= `target_rate`, `buf` ~= `target_rate*buffer_seconds`, `rate=` in the log line. Interval autotune does not probe faster while limited.

## Node state & escalating quarantine
- `data/nodes_state.json` remembers per node (by hash, no links): good/bad scan result, profile, quarantine level. After a restart
  known-good nodes start without a scan, known-bad ones (checked < `NODE_STATE_TTL`=6 h ago) are skipped, resting nodes finish their rest.
- Quarantine escalates per node: `NODE_QUARANTINE` x1, x3, x12 (600 s / 30 min / 2 h), resets after 1 h of healthy work.
- Periodic rescan only rechecks bad nodes older than the TTL (10 min if good < `NODE_MIN_GOOD`). Delete the file to force a full rescan.

## Longevity settings
- `NODE_MAX_PER_MIN=6`: hard per-node ceiling (any 60 s window), independent of demand/autotune. Capacity ~ nodes*cap/60 pages/s.
- TLS profile is fixed per node (the one that passed the scan); it is never rotated mid-session.
- `NODE_INTERVAL_MIN` = `NODE_INTERVAL` (5 s): autotune never polls faster than the base, it only backs off on 429/403 and returns to the base.

## Dashboard
Live web page with all metrics: `http://<pc-ip>:8080` from any LAN device (`DASH_HOST`, default 0.0.0.0, no auth, `DASH_PORT`; 0 = off). JSON: `/api`. Host network, no port mapping needed.

## Proxy mode (`SOURCE_MODE=proxy`)
Same worker pool as nodes mode (scan, quarantine, autotune, limits), but the workers are HTTP/SOCKS proxies from `config/proxys.txt`
(git-ignored; one per line: `user:pass@host:port`, `host:port:user:pass`, `host:port` or `scheme://...`; `#` comments).
```
# .env: SOURCE_MODE=proxy, PROXY_FILE=/app/config/proxys.txt
docker compose up -d --build
docker compose logs -f --tail=50 | grep -E "proxylist|nodepool|new/s"
```
The file is re-read every 60 s; a changed proxy set triggers a rescan. `NODE_INCLUDE_DIRECT=true` keeps the home IP as one more worker.
url-check is independent: still via `URLCHECK_PROXY` / VPN. Node tuning keys (`NODE_*`) apply to proxies too.

## hub (shared sing-box for all parsers; vless + hysteria2)
`hub/` is a standalone compose project: one sing-box with ALL subscription nodes (xhttp vless nodes are skipped: unsupported), usable by every parser on the host.
```
cd hub && cp .env.example .env     # VPN_SUB_URL lives only here
docker compose up -d --build
cat data/nodes.json                # key, name, port, alive, latency_ms
```
- Every node = SOCKS `127.0.0.1:<port>` (from `HUB_PORT_BASE`=21000, port is stable per node, persisted in `data/ports.json`).
- `127.0.0.1:10809` = always the fastest alive node (sing-box urltest): use as `URLCHECK_PROXY` in any parser.
- Every `HUB_TEST_MINUTES` (N, 10) each node is probed through its own port (`HUB_PROBE_URL`); `HUB_SUB_HOURS` (M, 6) re-downloads the subscription; xray restarts only if the node set changed.
- Reddit uses only alive nodes: in the parser `.env` set `VPN_MODE=external` (no `VPN_SUB_URL`, no own proxy core), `SOURCE_MODE=nodes` as before. Parser mounts `./hub/data` read-only as `/hub`.
- Start the hub before the parser. Other parsers: mount `hub/data` and read `nodes.json` (alive=true), or just use port 10809.

## Pipeline nodes (`VPN_MODE=pipeline`)
All alive SOCKS5 nodes come from the local pipeline API (`NODES_URL`, default `http://127.0.0.1:8099/nodes`, same host, `network_mode: host`).
List is re-polled every `NODES_POLL`=30 s; a changed alive set triggers a rescan (new nodes start, dead ones are dropped). API down -> last list is kept.
url-check goes through the 2 fastest nodes. `.env`: `VPN_MODE=pipeline`, `SOURCE_MODE=nodes`; no `VPN_SUB_URL`/`URLCHECK_PROXY`.

## Large subscription (~600 nodes, vless + hysteria2): rare polling per node
Defaults in `config/config.yaml`/`.env.example`: `NODE_INTERVAL=90` (autotune never faster, backs off up to 300), `NODE_MAX_PER_MIN=1`,
`NODE_INCLUDE_DIRECT=false`, hub tests every 30 min. Output is demand-driven (`config/runtime.yaml: target_rate`): the pool only fetches what the
buffer needs, spread across all good nodes, so each node is hit ~1 req/90 s or less. Raise `NODE_INTERVAL` further if nodes get 429/403.
```
cd hub && cp .env.example .env     # VPN_SUB_URL=... (secret, only here)
docker compose up -d --build && sleep 60 && docker compose logs --tail=5 | tail -5
cd .. && cp .env.example .env      # VPN_MODE=external, SOURCE_MODE=nodes, comment out VPN_SUB_URL
docker compose up -d --build && docker compose logs -f --tail=30 | grep -E "nodepool|new/s"
```

## Chunks + pagination (priority subs)
`config/subs_priority.txt` (hot-reload ~2 s): your priority subs, one per line. Non-empty = only these subs + popular; empty = old SUBS behaviour.
The list is split into balanced multireddit URLs `r/a+b+c/comments/?limit=100` (`chunk_size` subs each, 250 tested) and rotated.
`config/runtime.yaml` (hot-reload): `chunk_size`, `pages_per_chunk` (1 = first page only, 2 = first + `&after=<last t1>`), `popular_share` (0..1, `null` = autotune).
Extra pages go through the same node right after the first (2-4 s gap); any 403/429/empty page ends the chain. Log gauge `chunks=subs/chunks`.
Chunk choice is yield-driven: each chunk's learned fresh/s (passed url-check) x time since its last poll; productive chunks are polled more often, dead ones rarely (`top` gauge = active/total chunks and best rates). Rates are relearned after restart or when the list/`chunk_size` changes.

## Parent resolve (`PARENT_MODE=resolve`, required by Exorde)
`external_parent_id` = real parent: `t1_<id>` for replies, `t3_<post>` for top-level. Resolved AFTER url-check (only fresh comments), one light request
per comment: `/svc/shreddit/comment/t1_<id>?depth=0&subredditName=<sub>` with `Accept: text/vnd.reddit.partial+html` (~20 KB). Parent = `parent-permalink`
if present, else the post (`postId`). The Reddit JS interstitial (`js_challenge`) is solved in `reddit/challenge.py`. Comments without a derivable parent are never sent.
Throughput ~= slots / interval: home IP `RESOLVE_INTERVAL` (0.5 s = 2/s), plus `RESOLVE_NODES` nodes every `RESOLVE_NODE_INTERVAL` s each.
Log: `res=ok/gone/err/403`. Check: `docker compose run --rm parser python scripts/check_item.py <items>` (null parent = error).

## Accounts (auto, own node each)
Every `data/cookies/<account>.json` is picked up automatically (`ACCOUNTS=auto`, `off` = ignore). In nodes/proxy mode each account polls
only through its OWN node (sticky binding in `data/accounts_state.json`, first free alive node; accounts > nodes = extra accounts wait).
New cookie files are picked up within ~60 s without restart. An account is disabled on HTTP 403 x4 or when `/api/me.json` shows it logged out
(log `account X DISABLED`, gauge `accounts=active/total`); a fresh login (newer cookie file) enables it again. Direct mode: first active account.
Playwright lives in a host venv (not in the image):
```
python3 -m venv venv && venv/bin/pip install -r requirements-refresh.txt && venv/bin/playwright install chromium   # Fedora: no --with-deps (apt); see README
venv/bin/python scripts/login_account.py account_1 --register   # new account: credentials and form steps are automated
venv/bin/python scripts/login_account.py account_1 --register --search  # find reddit.com via search, then use Log In/Sign up
venv/bin/python scripts/login_account.py account_1 --register --direct # diagnostic: bypass VPN and use host IP
venv/bin/python scripts/login_account.py account_1 --register --new-creds # replace saved generated credentials
venv/bin/python scripts/batch_register.py --range 1 600 --concurrency 4 --direct
For the exact exit IP:
`venv/bin/python scripts/batch_register.py --range 1 600 --concurrency 4 --exit-ip 202.165.67.42`
To discover the first node that can open Reddit and use it for every account:
`venv/bin/python scripts/batch_register.py --range 1 600 --concurrency 4 --auto-node --probe-concurrency 500`
For fully manual registration, one visible browser at a time:
`venv/bin/python scripts/batch_register.py --range 1 600 --manual --sequential-nodes`
For sequential subscription nodes, without probing or choosing a single working node:
`venv/bin/python scripts/batch_register.py --range 1 600 --manual --sequential-nodes`
Logs: `data/batch_register/account_N.log`.
Start with `--dry-run` to verify the account list and commands. Visible browsers are default: do not use `--headless`
for interactive CAPTCHA or onboarding. Each account gets `--new-creds` and is skipped after 3 verification-code failures.
cp config/accounts_creds.example.yaml config/accounts_creds.yaml # existing account: username/password autofilled (git-ignored)
venv/bin/python scripts/login_account.py account_1              # you only do captcha/2FA
venv/bin/python scripts/refresh_session.py account_1 account_2   # cron every few hours; exit 1 = logged out
```
`login_account.py` binds the account to a free alive node from `hub/data/nodes.json` and opens the browser through it (same exit IP as the parser later);
`--proxy` overrides. Throughput per account = 1 request / `NODE_INTERVAL`s: lower `NODE_INTERVAL`/`NODE_INTERVAL_MIN` and raise `NODE_MAX_PER_MIN` if you have few accounts.
Cookies: `data/cookies/` (0600), session: `data/storage_state/`.
`login_account.py` waits until you are logged in and stay on the main page (`--stable` 10 s), scrolls the feed a few seconds, saves cookies,
then runs `scripts/check_session.py` in the parser image (r/popular/comments with those cookies via the bound node; needs docker compose in the repo dir; `--no-check` skips).
`--register` generates and securely stores credentials in `credentials/<account>.json`, opens mailgenerator.net in a
second tab, and automatically fills the Reddit email, username, password, birth date, and verification-code fields.
Solve captcha/other prompts by hand; the six-digit email code is read and submitted automatically.
If Reddit shows `Something went wrong sending verification code`, the hook waits for the React email field and
tries the send with a short delay. After 3 rejects it stops automatic retries and asks you to press Continue in
the browser. Registration does not save page HTML or screenshots.
Fedora: `sudo dnf install -y nss nspr atk at-spi2-atk cups-libs libdrm libxkbcommon libXcomposite libXdamage libXfixes libXrandr mesa-libgbm pango cairo alsa-lib`.
