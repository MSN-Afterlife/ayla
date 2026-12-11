# Ayla production release on Contabo

The release workflow is manual and must run from `main` with its exact reviewed SHA. It uses Cloudflare Access and a separate SSH key. The production SSH account on the VPS has no interactive shell, forwarding, sudo shell, or Docker group membership. Its forced command accepts only `preflight`, `deploy <sha>` and `status <sha>`. It cannot upload archives: the server fetches the current `MSN-Afterlife/ayla` main revision directly from GitHub and compares its full SHA before building. The old test route and its credentials remain isolated.

## VPS setup

Install the reviewed files in this directory as root: `ayla-release-gate` and `ayla-release-ssh` go in `/usr/local/libexec` (mode 0755); `ayla-release@.service` goes in `/etc/systemd/system` (0644); `sudoers` goes in `/etc/sudoers.d/ayla-release` (0440, validate using visudo). Install `scripts/deploy-remote.sh` as the separate root-only `/usr/local/libexec/ayla-release-engine` (0700). Keep `/etc/ayla-release` root-only (0700). Do not change the staging deploy engine. Keep the loopback-only listener and its restrictions, Cloudflare Access service token and pinned SSH host key in sync. The release token must not be valid for administrative or test SSH.

In GitHub's production environment, restrict deployment branches to `main` and put the three dedicated credentials in `AYLA_RELEASE_ACCESS_CLIENT_ID`, `AYLA_RELEASE_ACCESS_CLIENT_SECRET` and `AYLA_RELEASE_SSH_KEY`. Do not put them in repository-level secrets, a commit, or a workflow log.

First run **Deploy production** from main with `operation=validate`. This uses the final production credentials to verify the tunnel and SSH restrictions without requesting a release or requiring a SHA approval.

## Per release

1. Review the exact main SHA, verify production health and a restorable database backup, and check whether schema changes are backward-compatible. Do not rely on application rollback to undo writes or migrations.
2. The operator records the full approved SHA in `/etc/ayla-release/approved-sha` (root:root 0600, written atomically) immediately before dispatch. Do not approve a SHA simply because it is on main. Only one approval is pending at a time.
3. Dispatch **Deploy production** from main with `operation=deploy` and that exact SHA. The host checks the approval again, consumes it before activation, and reports success only after health checks. Cloudflare SSH reconnects for status; a runner timeout does not cancel the server-side unit.
4. On failure, check the private VPS journal for the corresponding `ayla-release@<sha>.service`, confirm prior bot/site API health and verify database compatibility. Re-dispatch of the same SHA is refused, even after reboot. Do not reset a request marker or systemd unit until you have checked its private journal, the active release, and production health. Do not automatically retry or re-approve. The separate release engine preserves the recognized production Compose override during application rollback. Activation and rollback require the bot, site API and Lavalink to pass health checks. The engine explicitly makes only the Git-tracked, non-secret Lavalink configuration readable by its non-root container; runtime credentials remain in their protected environment file. Update the installed root-owned gate and engine from the same reviewed revision before the next deployment.

To disable the route quickly, remove any pending approval, disable the dedicated listener, and revoke its Cloudflare Access service token. Do not remove the shared tunnel or its other hostnames.
