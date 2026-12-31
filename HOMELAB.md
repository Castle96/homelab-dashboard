# Observatory Homelab — Status and Plan

Astrophysics-themed naming for the tailnet homelab. The display names in the
dashboard use observatory codenames. Hostnames, URLs and ports stay unchanged,
so every link keeps working.

## Tailnet inventory (checked 2026-12-30)

| Tailnet name | Observatory alias | IP | OS | State | Role |
| --- | --- | --- | --- | --- | --- |
| mordecai | Orion Station | 100.99.116.88 | Fedora | online | Control console, runs Homelab Command and the Roman page |
| Odette | Andromeda Core | 100.118.143.49 | Debian 13 | online | Service core (proxy, git, media, passwords) |
| Borant | Boötes Lab | 100.69.68.14 | Debian 13 | online | App lab (books, dashboards, printing) |
| Donut | Draco Media | 100.87.138.74 | Debian 13 | online | Idle after duplicate Jellyfin removal |
| Katia | Lyra Media | 100.83.43.96 | Debian 13 | online | Idle after duplicate Jellyfin removal |
| carl | Carina Hypervisor | 100.78.23.65 | Linux | online | Proxmox VE host for Home Assistant VM |
| homeassistant | Helios Home | 100.68.219.60 | Linux | online | Home Assistant VM on carl |
| iphone-12-pro-max | (excluded) | 100.121.115.97 | iOS | online | Excluded from dashboard |
| DESKTOP-O2QLIQD | — | 100.78.103.31 | Windows | offline | Last seen 2026-12-09 |
| EvansDesktop | — | 100.89.205.55 | Windows | offline | Last seen 2026-12-19 |
| Terraspark-Mainframe | — | 100.72.3.57 | Windows | offline | Last seen 2026-12-29 |

No device or container named **mongo** exists on the tailnet or on any host.
SSH on `mordecai` and `homeassistant` is not enabled (port 22 refused).

## What is running

- **Odette (podman):** Zoraxy (80/443/44091), HolyArrs (6262, media on
  Carl NFS at /mnt/media-store -> container /data), Jellyfin (8096, same
  NFS mount -> /data), Prowlarr (9696),
  qBittorrent (8080), FlareSolverr (8191),
  Gitea (42033, SSH 46073) + postgres, Gitea Mirror (42801),
  FreshRSS (42725), Networking Toolbox (45389), Pi.Alert (35193),
  Vaultwarden (43015), LibreSpeed (34785).
- **Borant (podman):** BookOrbit + pgvector, Homarr (45159),
  Romarr (40501), OctoPrint (43183).
- **Donut / Katia:** no containers. Duplicate Jellyfin containers removed.
  Jellyfin runs again on Odette only.
- **carl:** Proxmox VE web UI on 8006, NFS, SPICE proxy. Proxmox storage
  `tank` (ZFS pool on 6TB HDD, 5.3 TiB, `/tank`) holds VM disks and
  container roots. Dataset `tank/datasets` (`/mnt/media-store`) is shared
  by NFS to Odette (tailnet) and Borant (LAN).
- **homeassistant:** Home Assistant web UI on port 80.
- **mordecai:** Homelab Command on 127.0.0.1:8787, Roman page at `/roman`.
  Tailscale Serve is enabled for `https://mordecai.tailb84042.ts.net/`.

## Changes made

1. Fixed `get_all_devices()` in `backend/discovery.py`: it returned a dict
   but callers iterate it as a list. This broke scheduled policies with
   `'str' object has no attribute 'get'`. A manual OS check now runs 5/5 OK.
2. Removed duplicate Jellyfin containers and images from **Donut** and
   **Katia**. Later removed Jellyfin from **Odette** and replaced it with
   **HolyArrs** (`/home/kyle/holyarrs/compose.yml`, podman-compose, port
   6262, `restart: always`). The old `jellyfin_config` volume was left on
   disk for backup.
3. Moved **Roman Command** into Homelab Command on mordecai:
   - Page: `/roman` with mission clock, arXiv feed, software release,
     Carl status, telemetry deck, and quest log.
   - Data: `data/roman.db` (quests, completion state, telemetry history).
   - API: `/api/roman/status`, `/api/telemetry` (POST ingest),
     `/api/telemetry/latest`, `/api/telemetry/history`,
     `/api/roman/quests/{id}/complete|uncomplete`, `/api/roman/quests/reset`.
   - Legacy paths `/api/status`, `/api/telemetry/...`, `/api/quests/...`
     also work.
   - Removed `roman-command` and `roman-lab` containers and images from
     Borant. The old source folder on Borant was left in place.
4. Updated display names in `services.toml` and `data/config.json` to the
   Observatory theme and removed entries for deleted services.
5. Carl storage: added the existing 6TB ZFS pool `tank` as Proxmox
   storage `tank` (content images,rootdir, sparse, mountpoint `/tank`).
   Exported `/mnt/media-store` (`tank/datasets`) over NFS to Odette.
   Created `/mnt/media-store/media/{movies,tv,music}`. Odette mounts the
   share at `/mnt/media-store` and HolyArrs mounts it at `/data`. Library
   folders are `/data/media/movies`, `/data/media/tv`, `/data/media/music`;
   save path is `/data/downloads`.
6. Installed Prowlarr on Odette (`/home/kyle/prowlarr/compose.yml`,
   podman-compose, port 9696 on the Tailscale IP, config at
   `/home/kyle/prowlarr/config`, `restart: always`). Added it to the
   dashboard catalog and discovery rules. Linked Prowlarr to HolyArrs:
   HolyArrs bridge 1 uses Prowlarr at `http://100.118.143.49:9696` and
   callback `http://100.118.143.49:6262`. Prowlarr has three apps for
   HolyArrs (Movies/Radarr, TV shows/Sonarr, Music/Lidarr). Prowlarr has
   no indexers yet, so no sources have arrived in HolyArrs.
7. Media stack: installed qBittorrent 5.3.2 (`/home/kyle/qbittorrent/compose.yml`,
   port 8080 on the Tailscale IP) and FlareSolverr 3.5.2
   (`/home/kyle/flaresolverr/compose.yml`, port 8191 on the Tailscale IP)
   on Odette. qBittorrent mounts `/mnt/media-store` at `/data`, saves to
   `/data/downloads`, and has the `holyarrs` category. The WebUI password
   is in `/home/kyle/qbittorrent/webui-credentials.txt` on Odette.
   HolyArrs downloader 1 uses qBittorrent and reports Working. Prowlarr
   has the FlareSolverr indexer proxy, plus five working public indexers:
   YTS, The Pirate Bay, Knaben, LimeTorrents, SubsPlease. They are synced
   to HolyArrs. 1337x is not added to Prowlarr because Cloudflare did not
   clear through FlareSolverr. TorrentsCSV was removed because it only has
   the Other category. HolyArrs built-in 1337x stays paused.
8. Jellyfin: deployed Jellyfin (`/home/kyle/jellyfin/compose.yml`,
   podman-compose, port 8096 on the Tailscale IP, config at
   `/home/kyle/jellyfin/config`, `restart: always`) on Odette. It mounts
   `/mnt/media-store` at `/data`; library folders are
   `/data/media/{movies,tv,music}`. The old `jellyfin_config` volume was
   left on disk as backup. Ready to map as the media server in HolyArrs
   apps (Radarr/Sonarr/Lidarr).

## Open issues

- `svc:immich` points at 100.90.255.223:2283, but nothing listens there.
  Deploy Immich on Odette or remove the Tailscale service.
- Zoraxy HTTPS (443) hangs from other nodes. A local request works and the
  certificate is valid. Check the Zoraxy HTTPS listener / router config.
  The same timeout happens for `https://mordecai.tailb84042.ts.net/`, so the
  tailnet HTTPS path needs a check.
- SSH password login works for `kyle` on Odette, Donut, Katia and Borant, and
  fails on carl. The dashboard uses a Proxmox API token for carl, so that
  link works. Use SSH keys instead of a shared password.
- Several containers on Odette and Borant show health `(starting)` after
  4 days. Check their healthcheck commands.
- Package updates are pending on all hosts (Odette 25, Donut 22, Katia 22,
  Borant 36, mordecai 89 at the last check).
- Carl's 6TB HDD shows 421 reallocated sectors and 599 UDMA CRC errors.
  The ZFS pool is ONLINE and SMART passed, but watch the disk and check
  the SATA cable.

## Remaining candidate containers to review

| Host | Container | Why it is a candidate |
| --- | --- | --- |
| Borant | `roman` leftovers | Already removed; `quay.io/jupyter/scipy-notebook` image is still cached |
| Odette | `gitea-mirror` | Mirror of Gitea; useful only if a mirror target is set |

## Suggested target layout

- **Andromeda Core (Odette):** ingress (Zoraxy), identity (Vaultwarden),
  code (Gitea), photos (Immich).
- **Boötes Lab (Borant):** apps, dashboards, books, 3D printing.
- **Draco / Lyra (Donut, Katia):** idle; use for backup, media transcode, or
  sensor work.
- **Carina (carl):** hypervisor, snapshots and backups for Home Assistant.
- **Orion Station (mordecai):** dashboard, Roman campaign page, builds,
  local AI model.
- **Helios (homeassistant):** automation; connect the ESP32 observatory sensor
  hub through MQTT.

## Projects

See [PROJECTS.md](PROJECTS.md).
