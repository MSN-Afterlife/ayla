# SSH host-key pinning

The production workflow verifies the Contabo SSH host using `.github/known_hosts/contabo`. Verify any rotated fingerprint through a trusted administrative session before changing the entry. Do not fetch or trust a new key during deployment.

The GitHub `production` environment provides `CONTABO_DEPLOY_HOST`, `CONTABO_DEPLOY_USER`, `CONTABO_DEPLOY_PORT` and a dedicated `CONTABO_DEPLOY_SSH_KEY`. The VPS key must be restricted to the installed production deployment command, which accepts the revision archive on standard input. Do not use a root or operator login key. Staging has a separate rollout path and is not changed by this workflow.

Production is manual and restricted to `main`. Enter the full reviewed commit SHA when dispatching. Before the first run, verify the configured endpoint and dedicated key, reconcile the candidate with the live production configuration and hotfixes (including the moderation command, inbound message filter and disabled production chat), then verify health and rollback in a non-production run. Do not dispatch merely because this workflow was merged.

Before the first production run, set `AYLA_IGNORED_MESSAGE_USER_IDS` in the private production runtime env file to the existing approved list (comma-separated Discord user IDs). Do not commit the IDs or print them in CI. The production bot container refuses to start without a valid nonempty list. Staging does not require it. Verify `/bansilence` remains registered, the chat controls are absent in production, and the filter acts before text commands; do not exercise the filter with the real account in a test.
