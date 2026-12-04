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

The org runs Rocky Linux VMs that serve apps over the VPN (e.g. neuroglancer-chat at `http://10.128.141.81:8080`). One deployment of `ngw app` there, for up to about 20
users each bringing their own key, gives everyone every tool with nothing to install.

#### Multiple users

`ngw app --login` implements option A below. Each visitor types a name (no password; it separates colleagues, it
doesn't authenticate them) and gets their own `Workbench` (live viewer and view) and `ChatAgent` (conversation, key,
budget), kept in an `HttpOnly` cookie for 30 days. Packs, the atlas and the data cache are shared. Logging in with
the same name from another browser rejoins the same session. Without `--login` the app has one session, as before.
Sessions live until the process restarts (the nightly update).

The two options considered:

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

#### On the org VM (Rocky Linux 9, cloud-init)

[`deploy/rocky/cloud-init.yaml`](../deploy/rocky/cloud-init.yaml) follows the neuroglancer-chat VM (Rocky 9, systemd,
`/etc/<app>.env`) and holds no secrets. **Only ports 22 and 8080 reach these VMs over the VPN** (checked 2026-12-02
against the neuroglancer-chat VM: every other port is dropped), so everything is served on 8080:

```
browser -> nginx :8080 -> app 127.0.0.1:8771          (page, API, chat, atlas)
                       -> live viewer 127.0.0.1:8772  (/v/, /neuroglancer/, /socket/, /action/,
                                                       /volume_response/, /events/, /state/, /credentials/)
```

Neuroglancer's page builds its request URLs from `window.location.origin`, so the viewer works behind the proxy once
the app hands out the public address: `ngw app --viewer-public-url` (or `NGW_VIEWER_PUBLIC_URL`, written to
`/etc/ngw/public.env` at boot as `http://<VM IP>:8080`). Checked locally with nginx in front of a live viewer: the
app, its status and a screenshot round trip (events and actions) all worked through one port.

- **Service `ngw-app`** (user `ngw`, `/opt/ngw`): `ExecStartPre=/opt/ngw/update.sh` clones or updates
  neuroglancer-workbench (`dev`) and neuroglancer-workbench-packs (`main`), runs `uv sync --no-dev --extra app
  --extra s3`, and syncs the atlas from scratch (`uvx --from awscli aws s3 sync`, incremental). It keeps the copy on
  disk if GitHub or S3 is unreachable. A timer restarts it nightly at 4 am.
- **Repo access:** read-only deploy keys (`sudo /opt/ngw/new_deploy_keys.sh` prints them; add each under the repo's
  Settings → Deploy keys), GitHub's host key pinned. Or `GITHUB_TOKEN` in `/etc/ngw/ngw.env`, sent as a header only.
- **Secrets:** `/etc/ngw/ngw.env` (root, 0600): `ANTHROPIC_API_KEY` for a team key, or leave it empty and users paste
  their own in the chat settings.
- **nginx:** no buffering and 1 h timeouts for event streams; SELinux `httpd_can_network_connect` and port 8080 as
  `http_port_t`; firewalld opens 8080 when it runs.

Deployed 2026-12-02 at **http://10.128.142.7:8080** (`ssh ngw`: user `rocky`, the same key as the
neuroglancer-chat VM). After boot:

```bash
sudo /opt/ngw/new_deploy_keys.sh                 # add the two printed keys to the repos (read-only)
sudo vi /etc/ngw/ngw.env                         # optional ANTHROPIC_API_KEY
sudo systemctl restart ngw-app                   # first start: clone, install, ~400 MB atlas
sudo journalctl -u ngw-app -n 100 --no-pager     # progress and errors
# open http://<VM_IP>:8080
```

The service runs `ngw app --login`, so each colleague gets their own viewer, chat and key (see Multiple users).
Limits: names aren't verified, and it's plain HTTP on the org network.

#### Notes for a hardened setup

- **Access:** org network only, or oauth2-proxy limited to the AllenNeuralDynamics GitHub org, so the page and
  people's keys sit behind sign-in; TLS at nginx once the VM has a hostname.
- **Updates:** restart pulls. Sessions are in memory, so a restart drops conversations; keys remembered in browsers
  come back.
- **Load:** 20 users is light. Chat turns wait mostly on the API; atlas and DocDB reads are cached. A VM with 4 CPUs
  and 8–16 GB is plenty.
#### Steps

1. Confirm the VM: OS version, Python, the existing proxy, how other apps are exposed (URL, sign-in), and the
   service account.
2. ~~Run the app behind the proxy and fix the viewer's public URL~~ (`deploy/rocky`, `--viewer-public-url`).
3. ~~Add sessions (option A)~~ (`ngw app --login`). Still to do: close idle sessions.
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
