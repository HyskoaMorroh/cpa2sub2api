# Dynamic source contracts

Source-contract data is reviewed separately from deployment configuration. This release tree contains no production host names, credentials, or account files.

The CPA embedded-model catalogue parser follows channel getters only when each getter resolves to one field in staticModelsJSON. This supports getter-backed selectors such as GetGoogleUltraModels() while keeping unknown or ambiguous source shapes fail-closed. Parsed catalogue evidence describes the embedded models.json. Runtime-added defaults and account-specific model access are tracked separately.


## CI source revision agreement (2026-12-21)

The release resolver emits one CPA release commit, one Sub2API head commit, and one CPAMP head commit. The contract-check step now passes those exact commits to `verify_contract(current=True)` and fails if its report does not bind all three resolved revisions. This keeps the checked source set aligned with the CPA runtime binary and the CPAMP source pin embedded into the config-sync image. Normal release resolution remains dynamic and does not hardcode upstream tags.

Root `tutorial.html` is ignored by push and pull-request path filters with the other documentation-only files. A code change in the same push still runs the workflow. Tag pushes and scheduled/manual runs retain their existing triggers.

Regression tests cover the three-ref checker, stale-ref rejection, workflow wiring, and documentation-only path filtering. No remote workflow run, image publication, VPS update, or live-provider request was performed. Local changes have not been pushed or deployed.
