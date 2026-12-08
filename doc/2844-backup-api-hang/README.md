# YunoHost webadmin hangs during backups (issue #2844 reproduction)

Problem report + reproduction for [YunoHost/issues#2844](https://github.com/YunoHost/issues/issues/2844).
Fix proposal with live verification: [quartztester/yunohost#5](https://github.com/quartztester/yunohost/pull/5).

## The problem

While a backup archive is being created **through the webadmin/API**, the
YunoHost web API stops answering every other request until the backup
finishes. The admin UI loads its static shell, then blocks on its first API
call (`GET /installed`) and shows a blank page — not even the login form
renders. On a real server with slower disks this is the "backup makes the
whole GUI unreachable" experience.

## Root cause

`yunohost-api` runs moulinette on gevent (`monkey.patch_all()` +
`GeventServer`) — one event loop. `TarBackupMethod.backup()` in
`src/backup.py` streams the whole archive through the `tarfile` module
inside the request's greenlet. Plain filesystem syscalls are **not**
green-patched, so the multi-GB read/write blocks the hub and starves every
other greenlet. `ps` shows the API process itself in `D` (uninterruptible
disk sleep) for the whole window.

Note: a backup started from the **CLI** does *not* trigger this (separate
process) — it must be API/webadmin-issued.

## Reproduction

Environment: `ynh-dev` Incus container, YunoHost 13.0.11 (testing), 2 cores,
3 GB RAM. Seed ~5 GB of data under `/home/<adminuser>/` (picked up by the
`data_home` backup hook), then:

1. Get an admin session cookie for the API.
2. `POST /yunohost/api/backups` (needs header `X-Requested-With: XMLHttpRequest`
   to pass the CSRF filter).
3. While it runs, time `GET /yunohost/api/installed`, `/apps`, `/domains`
   and reload the admin UI.

`scripts/probe_during_backup.py` does 2+3; `scripts/screenshot_during_backup.py`
captures the UI mid-backup (Playwright, `--host-resolver-rules` to point the
main domain at the container IP, `ignore_https_errors` for the self-signed cert).

## Results (before fix)

| endpoint | idle API | during 5 GB backup |
|---|---|---|
| `GET /installed` | 0.1s | **no response after 20s+** |
| `GET /apps` | 0.1s | **no response after 20s+** |
| `GET /domains` | 0.1s | **no response after 20s** |

The API POST itself only returns when the backup finishes (~125s) — the
request handler runs the backup synchronously on the hub.

Screenshots:

- `screenshots/03_after_login.png` — baseline: dashboard renders normally
- `screenshots/HANG_10s.png` — admin page reloaded mid-backup: fully blank
- `screenshots/HANG_40s.png` — 40s later: still only header/footer shell
- `screenshots/LOGIN_BLOCKED_15s.png` — login form itself never appears (0 inputs)
- `screenshots/LOGIN_BLOCKED_30s.png` — form finally renders once the API frees

## Results after the fix (branch live-mounted in the same container)

Same 5 GB backup, 124s window: all three endpoints `200` in ~0.1s at every
12s probe; admin reloads in 1.6–3.3s mid-backup
(`screenshots/FIXED_midbackup_dashboard.png`); archive listing identical to
pre-fix (63 entries, same arcnames), `yunohost backup info` parses it.

## Status

Upstream intends to address the general architecture in
[YunoHost/issues#2430](https://github.com/YunoHost/issues/issues/2430)
(FastAPI rewrite). This repro + the fork PR keep a minimal, backportable fix
on record: move the archive write to a short-lived child process
(`os.waitpid` is green-patched, so the hub yields while the child does I/O).
