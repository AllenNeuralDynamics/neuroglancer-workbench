# Deployment

The workbench app has a browser page and a Python process. Only some of it can be hosted as static files, so where
it runs decides what works.

| Part | Needs Python? | Why |
|---|---|---|
| Atlas map | No | A page plus `atlas.json` and thumbnails (published to S3 by the `hcr-neuroglancer-views` capsule) |
| Projects cards and sources | No | JSON baked from the packs |
| Opening, copying and downloading links | No | Any Neuroglancer viewer opens a link |
| Live viewer (the page and the assistant edit one view) | Yes | The `neuroglancer` Python server holds the shared state |
| Assistant (chat) | Yes, today | The Anthropic client, the MCP tools and the turn loop run in `app/chat.py` |
| Recipes and region review | Yes | The pack engine reads OME-Zarr metadata, tables (DuckDB) and catalogs |

## What is deployed

**GitHub Pages (static, no chat).** It is private to AllenNeuralDynamics members, at
https://ideal-adventure-kkpl54n.pages.github.io/ (also the repo's homepage).
- **Build:** `.github/workflows/pages.yml` checks out neuroglancer-workbench-packs (with a token from the org's release-bot GitHub App) and
  runs `ngw app --export _site --packs _packs/projects` on pushes to `dev` or `main`, on a `packs-updated` dispatch
  from the packs repo, or by hand, then deploys it. The `github-pages` environment allows both branches.
- **Atlas:** read at runtime from `https://aind-scratch-data.s3.amazonaws.com/neuroglancer-workbench/atlas/`, so
  a new atlas (a capsule run) shows without redeploying.
- **Viewer:** links open in the public viewer (`neuroglancer-demo.appspot.com`) inside the Viewer tab.
- **Chat:** prompts on project cards are copied for use in the local app.
- Details: [app.md, Static site](app.md#static-site-github-pages).

**Local app (everything).** `uv run ngw app --env-file ../.env --key-env ANTHROPIC_API_KEY_NGWB_DEV --open`
serves one user on `127.0.0.1:8771`.

## Options for chat beyond the local app

### 1. Chat in the browser (static site, bring your own key)

The page calls the Anthropic API directly (`anthropic-dangerous-direct-browser-access: true`) with a key the user
pastes. The key is kept in the browser and the page is private to the org.
- **Tools ported to JavaScript:**
  - atlas search, similar datasets and open, over the `atlas.json` the page already loads;
  - DocDB asset lookups, if the API allows browser (CORS) requests, still to be checked;
  - view edits (contrast, colour, zoom, position, layers, annotations, segments), made on the view's JSON and
    reloaded in the viewer.
- **Viewer edits:** to keep edits made by hand in the viewer in sync, host Neuroglancer on the same site (a
  same-origin build), so the page can read and write `viewer.state`. The public demo is cross-origin.
- **Not available:** recipes and review stay in the local app or need a server. Running the pack engine in the
  browser with Pyodide is possible but heavy (DuckDB, numcodecs and zarr reads, slow first load).
- **Cost:** each user pays for their own key; no infrastructure.

### 2. Hosted page talking to a local app

The Pages site calls `http://127.0.0.1:8771` when an `ngw app` runs on the user's machine (the server would need
CORS for the Pages origin). Every tool works, but each user still installs the workbench, so it mainly saves
opening a second page.

### 3. Hosted Python app on the org VM (recommended for a team)

The org has a VM that serves apps to the whole org (now a Windows VM; Rocky Linux notes kept below). One deployment of `ngw app` there, for up to about 20
users each bringing their own key, gives everyone every tool with nothing to install.

#### Multiple users

Today the app is single-user:
- **One session:** one `Workbench` (one live viewer and current view) and one `ChatAgent` (conversation, key,
  budget) per process.
- **One turn:** a second send while a reply runs gets 409.

Two ways to serve 20 people without them clashing:

| | **A. Sessions in one process** (recommended) | **B. One process per user** |
|---|---|---|
| **How** | A browser cookie names a session; the app keeps a `Workbench` + `ChatAgent` per session. Neuroglancer's Python server already hosts many viewers in one process (each at `/v/<token>/`), so one server port serves everyone | A small launcher (JupyterHub-style) starts an `ngw app` per user on its own port, and the proxy routes each user to theirs |
| **Isolation** | Per session in memory: view, conversation, key, budget. A crash affects everyone | Full process isolation |
| **Resources** | One process; about 50–150 MB per active session (the view state, the conversation, cached tables) | About 300–500 MB per user (Python, neuroglancer, DuckDB) |
| **Work** | Moderate: a session map in `AppServer`, a session id on every route, idle sessions closed after (say) 2 h | Launcher, per-user ports, proxying each user's viewer and app |

With A, the browser keeps users apart: the session cookie is per browser, so two people never share a view or a
conversation, and the same person in two browsers gets two sessions.

#### What stays shared

- **Shared cache:** a single cache folder, `NGW_CACHE_DIR` (DocDB and S3 metadata). Downloads are already atomic
  (`.partial`, then rename), so concurrent users are safe.
- **Atlas:** read from scratch (or a local copy refreshed by a timer).
- **Packs:** a clone of neuroglancer-workbench-packs at a pinned commit (`NGW_PACKS_DIR`), updated by redeploying.

#### API keys

- Each user pastes their key in the settings panel.
- The key is kept in their session's memory only, never written to disk or logs, and dropped when the session ends.
- "Remember in this browser" keeps it in the user's own browser (localStorage) and re-sends it on load.
- Each session has its own budget.
- Optionally, a team key from a server-side environment variable, used only when a user has none, with a per-session
  budget cap.

#### On a Windows VM (Cloudbase-Init)

[`deploy/windows/cloud-init.yaml`](../deploy/windows/cloud-init.yaml) sets the VM up on first boot and holds no
secrets:

- **Installs** git, NSSM and the AWS CLI (Chocolatey, which works as SYSTEM; winget doesn't), and uv in `C:\ngw\bin`.
- **Service `NgwApp`** (NSSM, auto-start, restarts on exit; log in `C:\ngw\logs\app.log`) runs
  `C:\ngw\svc_app.ps1`. On each start it:
  - reads `C:\secrets\ngw.env` (Administrators and SYSTEM only);
  - clones or updates neuroglancer-workbench (`dev`) and neuroglancer-workbench-packs (`main`) with a read-only
    deploy key per repo (`C:\secrets\ssh\<repo>`, GitHub's host key pinned), or else `GITHUB_TOKEN`, passed as a
    header so it never lands in `.git/config`;
  - runs `uv sync --no-dev --extra app --extra s3`;
  - syncs the atlas from scratch into `C:\ngw\cache\ngw-atlas` (incremental);
  - runs `ngw app --bind 0.0.0.0 --port 8771 --viewer-port 8772`.
- **Firewall:** 8771 (app) and 8772 (live viewer), domain and private networks only.
- **Nightly update:** a scheduled task restarts the service at 4 am, which pulls the code, packs and atlas.

After the first boot, give the VM read access to the two internal repos. Deploy keys are recommended: the org blocks
fine-grained tokens, and a classic token reaches every repo you can. Run `C:\ngw\new_deploy_keys.ps1` as
Administrator and add each printed public key under that repo's Settings ? Deploy keys, with write access off.
Optionally put `ANTHROPIC_API_KEY` in `C:\secrets\ngw.env`, then run `Restart-Service NgwApp`. Users open `http://<vm>:8771`.

Limits of this first deployment: the app is still **single-session** (everyone shares one viewer, one chat and the
key in `ngw.env`), and there is no TLS or sign-in, so keep it on the org network. Sessions (option A) and a proxy
with sign-in come next.

#### On a Linux VM (Rocky Linux)

- **Install:** uv and Python 3.12; `uv sync --extra app --extra atlas` in a checkout pinned to a commit.
- **Service:** a systemd unit runs `ngw app --bind 127.0.0.1 --port 8771` as a service account, restarting on
  failure.
- **Reverse proxy:** nginx or Caddy terminates TLS and proxies the app and the Neuroglancer server, including its
  event streams (no buffering, long timeouts).
  - SELinux: `setsebool -P httpd_can_network_connect 1` so nginx may proxy.
  - Firewall: `firewall-cmd --add-service=https --permanent`.
- **Access:** org network only, or oauth2-proxy limited to the AllenNeuralDynamics GitHub org, so the page and
  people's keys sit behind sign-in.
- **Live viewer behind the proxy:** the viewer URL the app hands the page must be the proxied, public one, not
  `127.0.0.1:<port>`. Neuroglancer's server needs a fixed port and the public base URL. Check this first, with one
  user, before adding sessions.
- **Updates:** pull and restart. Sessions are in memory, so a restart drops conversations; keys remembered in
  browsers come back.
- **Load:** 20 users is light. Chat turns wait mostly on the API; atlas and DocDB reads are cached. A VM with 4 CPUs
  and 8–16 GB is plenty.

#### Steps

1. Confirm the VM: OS version, Python, the existing proxy, how other apps are exposed (URL, sign-in), and the
   service account.
2. Run the current single-user app there behind the proxy, and fix the viewer's public URL.
3. Add sessions (option A) with tests: two sessions never see each other's view, conversation or key; idle
   sessions close.
4. Add sign-in if the VM's network isn't already restricted to the org.
5. Link the VM app from the Pages site and the README.

## Data products

| Product | Where | Built by |
|---|---|---|
| Link atlas page, `atlas.json`, thumbnails | `s3://aind-scratch-data/neuroglancer-workbench/atlas/` | `hcr-neuroglancer-views` capsule, `--mode atlas` (incremental from `atlas/data/`) |
| Atlas tables (Parquet) | `…/atlas/data/` | same run |
| Curated views (short links) | `…/views/<mouse>/<view>.json`, index at `…/views/index.html` | same capsule, `--mode views` |
| Static app | GitHub Pages | `.github/workflows/pages.yml` |

`aind-scratch-data` is publicly readable with `Access-Control-Allow-Origin: *`, so pages anywhere can read it.
