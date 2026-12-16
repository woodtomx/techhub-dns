# TechHub | FedEx server setup

Deploy the same revision to both sites. Keep dev on its working sandbox settings. Use site-specific values for the same keys in each backend. No second patch is required when promoting dev.

## 1. PythonAnywhere owner | Before staging the release

- Verify dev uses `/home/techhub/techhub-dns-dev` and production uses `/home/techhub/techhub-dns`. Both read their own private `backend/.env` unless overridden. Confirm separate files, databases and startup commands directly in PythonAnywhere. If they share a file or database, pause and isolate the environments with your database administrator. Never point dev at live credentials or copy test shipments into production.
- Check for server-only edits before GitHub deployment. The deploy script resets the checkout. Back up each database and private config, verify restore access and keep the last good Git reference. Verify the production inFlow integration can read and update sales orders. Preserve its existing settings.
- Check the production web app runs its own backend virtualenv with Gunicorn `--worker-class gthread --threads 32 -w 1 --timeout 120` and the correct backend working directory. See `docs/setup/deployment.md` and `docs/setup/delivery-proof-production-handoff.md` for the startup command and scheduler procedure. Verify the existing Always-on scheduler and retry queue. No scheduler rewrite is included.
- In a PythonAnywhere Bash console run the following checks. Keep output private. Expect `0028_active_shipping_catalog` on dev and `0024_prod_inflow_order_retries` on main before this release. Investigate any difference first.

```bash
cd /home/techhub/techhub-dns-dev/backend &&
.venv/bin/python -m alembic current &&
cd /home/techhub/techhub-dns/backend &&
.venv/bin/python -m alembic current
```

The GitHub deployment installs the pinned PyMuPDF package in the target site’s backend virtual environment and checks the import before starting the deploy script. If this step fails, check that site’s virtual environment and package access before retrying.

## 2. FedEx account owner | Production access

Verify the FedEx production project has the correct billing account, OAuth credentials, Ship API and Rates and Transit Times API access. Complete any required label certification or project approval with FedEx. Confirm scheduled pickup arrangements and the approved return address and phone.

The existing dev values continue to work. If `FEDEX_ENVIRONMENT` is absent it defaults to `sandbox`. Keep `FEDEX_ENABLED=true` on dev for sandbox labels. Never use one shared set of effective FedEx values for both web apps. If they share a settings file, set independent per-app overrides or separate the files first.

On the production site, update the same keys in its private `backend/.env`. Preserve the sender in `FEDEX_SHIPPER_JSON` if it is already valid. Use the format in `backend/.env.example` if you need to add it.

```dotenv
FEDEX_ENVIRONMENT=production
FEDEX_ENABLED=false
FEDEX_CLIENT_ID=<production API key>
FEDEX_CLIENT_SECRET=<production secret>
FEDEX_ACCOUNT_NUMBER=<production billing account>
```

Use `production` exactly. The service connects to `https://apis.fedex.com` in production and `https://apis-sandbox.fedex.com` in sandbox. The site hostname and deployment directory must match. A mismatch blocks shipping and printer requests. Save the settings together, reload the correct web app and check Settings → Overview → System status. No credentials go to the print PC.

## 3. GitHub maintainer | Stage on dev, then promote

Review the complete diff and deploy the release candidate to dev before opening the production pull request. Verify split picks, remainder handling and serials separately before approving partial shipments.

1. Wait for GitHub Actions to finish deploying dev. Verify `https://dev-techhub.pythonanywhere.com/health`, sign-in, sandbox rates, packing and printer status. With a dedicated inFlow test order, confirm **Mark Shipped** updates the **Ship** tab with the saved tracking. The connected inFlow account receives real updates even when FedEx is in sandbox.
2. Review the **complete** [dev to main pull request](https://github.com/woodtomx/techhub-dns/compare/main...dev), including related catalog filters and delivery handoff notes. Recheck approval and all CI results. Choose **Create a merge commit** so the alignment workflow can fast-forward dev.
3. Watch the production GitHub Actions deploy. It runs Alembic, builds the frontend and reloads the web app. Verify `https://techhub.pythonanywhere.com/health`, logs, sign-in, orders, QA, delivery, picklists and scheduler. Check `.venv/bin/python -m alembic current` from each backend after its deployment. Expect one head, `0029_merge_fedex_production`. Check retry rows and the due-time index. Do not stamp over errors or drop the queue.

## 4. TechHub admin and printer operator | Rates only

- On **production** Settings → Overview, check FedEx Production. Verify key, secret and account show Set, sender is Valid and label creation is disabled. This confirms loaded settings only.
- Refresh the active inFlow catalog under Product shipping weights. Review and apply missing weights from the product CSV. Import the approved FedEx contact export once in Manage address book if needed. Check existing values before importing. A code deployment does not move dev contacts or weights.
- In production Settings → FedEx label printer, download the production Windows ZIP. Keep the picklist agent running. Stop the dev label window and extract the new ZIP into a separate folder on the print PC. Run `SETUP.cmd`, then `PRINT-TEST-LABEL.cmd`. Check 4 × 6 stock, edges and scale. Review queued jobs. Generate a production pairing code and run `START-LABEL-AGENT.cmd`. Verify PRODUCTION, the PC name, the Brother queue and Agent online. Restart using the same folder and Windows account. No shared picklist token or SumatraPDF is needed.
- Use an approved real shipment to check recipient, QA, box contents, weights and the cheapest eligible price. The **Create FedEx labels** button must be disabled. A rate confirms OAuth and Rates access only. Final billing can differ from weight-only estimates.

## 5. Owner | Enable and observe one real shipment

Only after approval and all checks, change the single production flag to `FEDEX_ENABLED=true`. Reload just the production app through PythonAnywhere or the configured CLI.

```bash
pa website reload --domain techhub.pythonanywhere.com
```

Refresh Settings and verify the live banner and permission to create live labels. Review the first real shipment and price with a second person. **Create FedEx labels** queues one label per box. FedEx charges the account when it scans the package label. Creating or printing a label alone does not incur a shipping charge. Verify the physical label and tracking on every box. Creating, printing and reprinting leave fulfillment pending.

At actual handoff use **Shipping → Ready orders → Mark Shipped** once. Confirm every listed order. TechHub marks the whole shipment Delivered locally, then sends each order's boxes, quantities, serials, FedEx carrier, handoff date and tracking to inFlow. Check **Synced** in history and refresh the inFlow Ship tab. Compare every tracking number before expanding rollout.

## Recovery

- **Missing print** — Check the agent, Windows queue and physical output. Pending or claimed jobs can still print. Reprint saved label or download the saved 4 × 6 PDF from Shipment history. Reprint only for the same package before FedEx scans it. Keep only one copy in use.
- **inFlow unconfirmed** — Check picks, prior shipments and the active picking session. Once any finished session has been closed correctly, choose **Retry inFlow only** from the saved shipment. Verify readback. A timeout can mean the remote write already succeeded.
- **Uncertain FedEx response** — Reconcile with FedEx using the saved shipment reference. Wait for confirmation before creating another shipment. Handle cancellations or voids in FedEx.
- **Disable live label creation** — Set the flag to false, reload production and verify disabled status. Stop the Windows label agent separately if needed. Existing labels, handoffs, inFlow writes and in-flight requests remain. For deployment failures, pause traffic, preserve logs and engage the database owner. Keep the merged schema during an application rollback. Do not run a destructive downgrade or restore a backup over newer orders.
