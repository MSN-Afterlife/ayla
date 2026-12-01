# SSH host-key pinning

Both deployment workflows use `.github/known_hosts/contabo` to verify the Contabo SSH server. When rotating the host key, verify its fingerprint through a trusted administrative session before changing this file.

The `production` and `staging` GitHub environments each define `CONTABO_DEPLOY_HOST`, `CONTABO_DEPLOY_USER` and `CONTABO_DEPLOY_PORT`, plus their own `CONTABO_DEPLOY_SSH_KEY` secret. Each public key uses a forced SSH command for its environment on the VPS. That command accepts the revision archive on standard input and calls the installed Ayla deployment script.
