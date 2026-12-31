# Homelab Command Dashboard

A zero-dependency Python + vanilla web dashboard for monitoring, controlling, pushing files to, and auto-updating your Tailscale homelab devices.

See [HOMELAB.md](HOMELAB.md) for the tailnet status, the Observatory naming plan and open issues, and [PROJECTS.md](PROJECTS.md) for the project list.

**Roman campaign page:** open `/roman` from the sidebar (or `http://127.0.0.1:8787/roman`). It replaces the old `roman-command` and `roman-lab` containers on Borant and keeps the mission clock, arXiv feed, software release, Carl status, telemetry deck, and quest log. Telemetry ingest stays at `POST /api/telemetry`; quest and telemetry API paths also work under `/api/roman/...`.

## Features

- **Automatic Tailnet Discovery**: Polls `tailscale status --json` continuously and automatically includes every machine owned by `kcastle96@gmail.com` (excluding iOS / iPhone and other tailnet users). When a new machine joins or goes online/offline, the UI updates live over Server-Sent Events (SSE).
- **Automatic App & Service Fingerprinting**: Scans homelab TCP/HTTP/HTTPS ports on online devices (plus Tailscale `CapMap` / `ExtraRecords` services like `svc:immich`), detects titles/status/latency with sparklines, and surfaces newly online applications automatically.
- **Podman Control (Local + Remote SSH)**: Manages containers, images, logs, inspect JSON, deployments, image pruning, host CPU/RAM/disk/uptime metrics, and `podman auto-update` across `fedora` (local) and any SSH-linked peer.
- **Multi-Device File Push**: Drag-and-drop broadcast across selected devices or **All Online** via **Taildrop (`tailscale file cp`)** (ready immediately on all Linux peers with zero SSH setup!) or **SCP over SSH** (exact destination path).
- **Live Updates & SSH Onboarding**: Generates a local Ed25519 key (`data/keys/homelab_ed25519`), shows one-click `ssh-copy-id` / `authorized_keys` commands per node, tests connectivity, and runs `apt`/`dnf` update checks and upgrades.

## Quick Start

```bash
cd /home/kyle/Projects/homelab-dashboard
./start.sh
```

Then open **http://127.0.0.1:8787**.

### Expose privately on your tailnet (HTTPS)

```bash
tailscale serve --bg 8787
```

Your dashboard will then be reachable privately across your tailnet at `https://fedora.tailb84042.ts.net/`.

### Run automatically on login (systemd user service)

```bash
mkdir -p ~/.config/systemd/user
cp /home/kyle/Projects/homelab-dashboard/homelab-dashboard.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now homelab-dashboard.service
```

## Linking Remote Nodes for Podman & OS Updates

All 5 remote Debian peers (`Odette`, `Donut`, `Katia`, `carl`, `Borant`) already accept **Taildrop** file pushes out of the box.

To enable **remote Podman management**, **host metrics**, **SCP destination pushes**, and **OS update checks**:

1. Open **Updates & SSH** in the dashboard and click **Generate SSH Key**.
2. Click **SSH** on any device card to copy its exact `ssh-copy-id` or `authorized_keys` command.
3. Run that command once, then click **Test SSH Connection**.

## Declarative Service Catalog

The file `services.toml` in the project root is the source of truth for your services. Open **Catalog** in the dashboard to see every declared service, its matched live status, and drift:

- **Online / Down**: the service matches a detected app and is healthy or not.
- **Missing**: the service is declared, but it is not detected (or its host is offline).
- **Undeclared**: the dashboard detected an app that is not in `services.toml`. Add it with one click.

Each service is one `[[services]]` table:

```toml
version = 1

[[services]]
id = "immich"                  # stable id (lowercase letters, digits, - or _)
name = "Immich"
url = "https://fedora.tailb84042.ts.net:2283"   # optional, must be http(s)
host = "fedora"                # optional, tailnet name, DNS name or IP
port = 2283                    # optional
category = "photos"            # optional
tags = ["media", "photos"]     # optional
owner = "kyle"                 # optional
criticality = "high"           # low | medium | high (default: medium)
container = "immich_server"    # optional, Matches container name
notes = "Back up the database before upgrades."
maintenance = false            # true while planned downtime is active
```

You can edit the file with git, or use **Add service**, **Edit** and **Delete** in the Catalog page. The page writes back to `services.toml`, and reloads automatically when the file changes on disk. Parse and validation errors are shown on the page; valid entries still load.

Matching order: host (or URL hostname) -> port -> container name. A service matches an app when the host is a known tailnet device (or the URL hostname points at one) and the port matches (the port comes from `port`, else the URL, else any port on that host).

API: `GET /api/catalog`, `POST /api/catalog/services` (`{"service": {...}}`), `POST /api/catalog/delete` (`{"id": "..."}`), `POST /api/catalog/reload`. The catalog is also included in `GET /api/snapshot` as `catalog`.

## Life Page

The **Life** page (sidebar `#life`) adds household life management ported from the Lifetime project: chores and rooms, members, XP and levels, streaks, coins, rewards, skills, achievements, a yearly heatmap, weekly digest, pets, vehicle maintenance, errands, and household events. Data stays in `data/life.db`.

API: `GET /api/life?user_id=<id>` returns the state. Actions use `POST /api/life/<action>`.

## Secrets and keys

- `data/` and `uploads/` hold runtime state and private keys. They are ignored by git and not served as static files.
- `data/config.json` stores the Proxmox token secret. The API redacts secret, password, token, and API-key fields in every config response.
- The SSH private key (`data/keys/homelab_ed25519`) is mode `600` inside a `700` directory. Only the public key is shown in the UI for onboarding.
- File modes: `data/` is `700`, `uploads/` is `750`, and JSON data files are `600`.

## CI/CD

- `.github/workflows/ci.yml` runs on pull requests and pushes to `main`: Python compile, JS syntax check, a Life manager smoke test, and a container build.
- `.github/workflows/cd.yml` builds and pushes `ghcr.io/<owner>/homelab-dashboard` on pushes to `main`, tags, or manual runs using `GITHUB_TOKEN`.
- This folder is not a git repository yet. To use the workflows, push it to GitHub first. Automatic deploy is not included; add a deploy job with your own SSH secret if you want the pipeline to update mordecai.

## Configuration

Settings persist automatically in `data/config.json` and can be edited directly in the **Updates & SSH** view (poll intervals, port scan list, per-host custom ports, owner email, excluded name patterns, default SSH user, and default SCP directory).
