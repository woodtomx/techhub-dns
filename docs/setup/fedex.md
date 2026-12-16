# FedEx configuration and printing

[Staff shipping guide](../fedex-shipping.md) · [Deployment](deployment.md)

## Server setup

Dev and production run the same code. Each site reads its own private `backend/.env` or process environment. Use the same setting names on both. Never commit credentials, exported contacts or printer keys.

| Setting | Dev | Production |
| --- | --- | --- |
| `FEDEX_ENVIRONMENT` | `sandbox` (default if omitted) | `production` |
| `FEDEX_ENABLED` | `true` for sandbox shipping | `false` for rates only, `true` for live labels |
| `FEDEX_CLIENT_ID` | Sandbox key | Live key |
| `FEDEX_CLIENT_SECRET` | Sandbox secret | Live secret |
| `FEDEX_ACCOUNT_NUMBER` | Test account | Shipping account |
| `FEDEX_SHIPPER_JSON` | Sender address and phone | Same format, verify sender |

See `backend/.env.example` for the sender format. Keep the existing dev settings. Set all production values together before reloading that site. The mode selects the FedEx endpoint. **Confirm handoff** updates the configured inFlow account in both environments, so reserve sandbox handoffs for test orders. Site checks block mismatched settings before shipping or label printing. See [server setup](fedex-production-release.md) for initial deployment and printer pairing.

The FedEx project needs Ship API and Rates and Transit Times API access. Reload the web app after changing server settings. In **Settings → Overview → System status**, check the FedEx card. **Configured** means the settings loaded. Requesting a price in packing verifies OAuth and rate access.

Use the normal deployment process for database migrations and install backend dependencies in the site's virtual environment. PyMuPDF prepares the 4 × 6 PDF by removing blank margins and rotating landscape pages. If the content does not fit at full scale, inspect the saved original.

## Brother QL-1110NWB setup

1. Keep the existing picklist agent running. In **Settings → Overview → FedEx label printer**, download the Windows agent from the site that will send labels.
2. Extract it into a separate folder on the print PC. Choose the correct Brother queue and 4 × 6 portrait stock. Run `SETUP.cmd` and `PRINT-TEST-LABEL.cmd`. Check all four edges and the one-inch line.
3. Review the waiting jobs. Starting the agent prints pending labels for the paired site. Generate a pairing code and run `START-LABEL-AGENT.cmd` on the PC. Enter the code within ten minutes.
4. Verify **Agent online**, the PC name and the Windows queue. Leave the window open. After a restart, use the same Windows account and folder to run `START-LABEL-AGENT.cmd` again. Windows protects the saved device key.

Use **Disconnect PC** to revoke pairing before replacing a workstation. A job already sent to Windows can still print. See the [Windows operator instructions](../../ops/label_printer/READ-ME-FIRST.txt) for interrupted jobs.

## Import reference

| File | Rules |
| --- | --- |
| FedEx address book | Up to 4 MB and 10,000 rows. Keep contact IDs or nicknames stable to update existing entries. Native residential flags are `R` and `C`. |
| BigCommerce product export | Up to 8 MiB, 50,000 records and 5,000 product or variant rows. Keep each parent before its variants. A UTF-8 file with `SKU,Name,Weight (lb)` also works. |

## Recovery

If shipment creation is interrupted, check the saved status. **Finish processing saved FedEx response** resumes local processing without resubmitting to FedEx. For an uncertain outcome, reconcile the saved shipment ID with the carrier before any new request. Retain the original PDFs and protect backups containing recipient data.
