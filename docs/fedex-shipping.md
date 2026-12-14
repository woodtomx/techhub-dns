# FedEx shipping pilot

This change adds a packing workspace under **Shipping** after orders complete shipping QA.
Staff select one or more orders first, pack their products, and choose the shared shipment recipient. It uses **FedEx sandbox only**.
Sandbox tracking numbers and labels must not be used for real deliveries.

## Staff workflow

1. An admin opens **Shipping → Product shipping weights** and clicks **Refresh
   inFlow catalog** on first use and after catalog changes. This loads active
   physical products outside **Internal** and **Testing** and preserves saved weights. Unknown
   weights stay blank.
2. Save each product's weight **per unit in pounds**, including manufacturer
   packaging that remains on the item. The catalog is keyed by Inflow product ID,
   so different products with the same name are independent.
3. In **Shipping**, select the ready orders by order number. All QA-completed
   Shipping orders appear directly, including those with missing, ambiguous, or
   different original addresses. Search by order number, select individual rows,
   or use **Select shown orders**. When multiple locations are visible, first
   select one order. Other locations remain visible with disabled checkboxes.
   Select up to 50 matching orders and choose **Pack N orders
   together**. Existing shipment members reopen their saved shipment and cannot be
   selected into a second shipment.
   In packing, assign each unit to Box 1, Box 2, and further numbered boxes as
   needed. Use **Add another box** repeatedly, or choose **New numbered box** in a
   product's selector to create the next box and assign that unit immediately.
   Every created box appears in every product selector; numbering is dynamic.
   Unused boxes are omitted from the saved shipment and do not generate labels.
   **Use as box** puts one product unit in its own carton. Two monitors in their
   own cartons need two packages. Partial orders use only that leg's unshipped
   picks; service/imaging lines are excluded. Units remain tied to their original
   order IDs and exact quantities, including when the same SKU spans orders.
4. Review package weights. Each package uses only `saved product weight × quantity`
   summed across its assigned items. No packing allowances, dimensions, or manual
   package-weight override are used. The calculated weight must be more than zero
   and at most 150 lb per package, with up to 40 packages per shipment.
5. An admin imports the FedEx CSV once under **Shipping → Manage address book**.
   Contacts persist in the database across shipments and server restarts. The
   shipment screen has no upload field: staff search and choose saved contacts.
   In **Confirm recipient**, saved contacts load automatically and the **Ship to
   saved FedEx contact** selector is always shown. Search by city, location,
   contact name, or address. Any staff member preparing a shipment can choose the
   actual saved destination for a compatible group, even when the source orders
   list different requesters. For example, choose the saved
   Galveston contact when orders use different requester names but ship to the
   same receiver. Selecting it fills in that contact's recipient, phone, and
   complete address without an admin override. All selected orders ship to that
   one chosen recipient. The selection persists with the packing draft
   and leaves original order/source details intact.
   Normal users cannot edit the recipient, phone, address, or residential flag.
   The backend checks the chosen contact exists and all recipient fields match
   before saving packing, requesting prices, or creating the shipment. If a saved
   contact changes, use **Use updated contact** to review its new details, then
   save packing and refresh the quote.
   Admins can enable **One-off address override (admin only)** for exceptional
   destinations. This permits manual fields for that shipment without adding or
   editing the shared book; the override and actor are audited. An admin must
   complete that shipment. Ordinary users cannot enable this through the API.
   The address book is an imported copy, not a live FedEx synchronization.
   Changing the chosen contact requires saving packing again and getting a fresh
   price before shipment creation. Process orders for different actual recipients
   as separate shipments; one packing batch has one explicit recipient.
6. Select **Save packing & review totals**, then **Get FedEx prices**. Only the cheapest eligible whole-shipment USD account estimate is shown.
   The backend selects it automatically; operators cannot choose a higher-priced
   service. Previous multi-service quotes must be refreshed before shipping. Supported domestic parcel services include Ground/Home Delivery,
   Express Saver, 2Day/2Day A.M., and Standard/Priority/First Overnight when eligible.
   Specialized services such as freight and Ground Economy are not offered here.
   No hard-coded prices are used. Weight-only estimates may change with dimensional
   billing or other carrier adjustments. Quotes expire after 15 minutes or a
   ship-date change. Saving any packing or recipient changes clears old quotes.
7. Review the service and price, then **Create FedEx sandbox shipment & print labels**.
   If the cheapest whole-shipment estimate is **strictly greater than $100 USD**, the
   dialog says **Hey, are you sure?**, shows the amount, and requires **Yes, create
   shipment**. $100.00 does not trigger the high-cost warning; $100.01 does. The
   backend independently requires explicit high-cost confirmation tied to the
   current draft revision and valid quote. Cancelling creates nothing. This creates
   one multi-package shipment and queues each package's 4 × 6 PDF label.
8. Inspect tracking numbers and print status. Download or reprint the **saved** label
   when necessary. Reprinting does not create another shipment. A completed print
   job means SumatraPDF returned success; physically check the label and barcode.

Creation and printing leave the existing order's Shipping/Work Area status intact.
The optional dev admin test sync updates inFlow separately and can fulfill units
in the connected account. Label printing by itself never triggers that update.
The existing manual carrier-handoff action remains available for normal operations.
The sandbox request specifies an existing scheduled pickup; it does not create one.

## Combining orders by location

The first selected order sets the delivery location. Select either Galveston
order to pack it with the other Galveston order. Houston stays visible and
disabled. **Clear selection** lets you start with Houston instead. Search,
**Select shown orders**, browser Back and released plans follow the same rule.

TechHub compares the original location (falling back to city), city, state,
ZIP before the hyphen, street, suite and site numbers on the company line.
Capitalization, extra whitespace and requester names do not matter. Texas and
TX match. Dallas 3300 and Dallas 3302 stay separate even if both list Dallas
as their city. Missing or inconsistent details can prevent a match. An order
missing both location and city can still ship by itself.

For a spelling error or an authorized reroute, an admin can check **Allow
different locations (admin only)** on **Ready orders**, select the orders,
then verify one shared destination in packing. This exception is recorded
with the operator and order IDs when packing is saved. The separate one-off
address permission is still required to type a new recipient.

An admin must also get prices and create labels for an overridden plan. If
the approved locations change, review and save again before pricing. For a
mixed plan saved before this update, an admin can approve it in packing or
staff can clear the plan and repack separately. Created shipments and label
downloads remain available.

## inFlow Ship tab

1. When packing a serialized product, check its serial number against the physical
   unit before picking a box. Recheck any older packing plan that predates serial
   assignments. If a serial changed, refresh, reassign the units and save again.
2. Once FedEx labels are saved, check **inFlow Ship tab preview**. To review existing
   labels, open **Shipping → Shipment history → Open shipment / labels**. No new
   label, reprint or carrier handoff is required to see the preview.
3. For example, if Box 1 contains orders A and B and Box 2 contains only A,
   A shows both tracking numbers. B shows only the Box 1 number. An item sent
   using **Use as box** gets its own container and tracking number.

### Sending sandbox tracking to test orders

**This writes to the connected inFlow account.** Verify every listed order
is a test, including each member of a combined shipment. TechHub cannot infer
this from an order number or product category. FedEx remains in sandbox.

- **Already marked shipped** — Sign in as an admin on
  [TechHub dev](https://dev-techhub.pythonanywhere.com/shipping?tab=history).
  Find the saved shipment in **Shipment history**, choose **Open shipment / labels**
  and **Sync test orders to inFlow**. Check quantities and tracking, then choose
  **Confirm test orders and sync**. Repeat for each test shipment you intend to
  update. This does not create or reprint labels, reopen the order, or repeat a
  handoff. A handoff without saved labels has no tracking to send.
- **New labels** — In the creation dialog, check **Sync test orders to inFlow
  after labels are saved** to run the update after labels and print jobs are
  saved. Leaving it unchecked keeps the preview. If processing was interrupted,
  finish the saved response and use the history action if it still shows preview.
- **Picking is active** — Verify the picked units in inFlow. If picking for this
  shipment is finished, end the active picking session there, verify the picked
  quantities remain correct, then use **Retry inFlow only** in TechHub. For 6
  picked out of 9, the saved boxes must account for those 6. Leave the other 3
  unpicked. TechHub never ends a picking session automatically.

The server checks the dev checkout, host, same-origin JSON request, normal admin
sign-in, shipment ID and revision. The feature needs existing inFlow read/write
access. It adds no credentials, migration, printer setting or environment flag.
Deployment and opening history send nothing. Production hosts cannot opt in.

### Verification and recovery

- The backend commits the labels and print jobs first. It then reads each affected
  inFlow sales order, verifies the available picks, and appends pack and ship lines
  using the current order timestamp. It sets the carrier to **FedEx**, the ship date
  to the label creation date and the container to `FEDEX-<piece tracking number>`.
  Normal TechHub delivery, pickup and **Mark Shipped** remain separate.
- Each sales order gets only its own quantities and serials. Existing pack and ship
  lines stay in place. Multiple partial legs for one sales order share one update.
  Sandbox tracking stays on the shipment and the confirmed inFlow test order.
  The local carrier handoff fields remain unchanged.
- **Synced** requires a matching readback. For an unconfirmed update, check the
  order's picks and existing containers in inFlow. Choose **Retry inFlow only**
  to recheck unfinished orders using the saved assignments. This skips confirmed
  orders, checks for a previously accepted write and leaves labels and printing
  alone. Conflicting records require review. If the saved package assignments or
  order link are ambiguous, stop and reconcile with an admin.

## Product names, SKUs, and saved weights

Only the most recent complete inFlow catalog refresh determines the products,
names and SKUs on the weight page. The dev deployment script runs migration
`0028_active_shipping_catalog`. Existing rows initially remain hidden because
they can include old orders. After deployment an admin must refresh once, even
if the catalog was imported earlier. A failed download keeps the previous list.

Click **Refresh inFlow catalog** once after deploying the category filter.
Each successful refresh hides retired products and items in **Internal** or
**Testing** from the weights list and CSV matches, even when they have SKUs.
Shipping uses the category IDs shared with Product Checker. If an ID is missing,
the exact category name also works, ignoring case and surrounding spaces.
Products in other categories can still appear with blank SKUs. Refresh again
after recategorizing products in inFlow. Existing weights are preserved.

Each refresh keeps saved weights by inFlow product ID.
If the same ID returns, its weight is available again. A new ID reusing an old
SKU starts with a blank weight. Order lines remain available for packing and
cannot add products to the list. A current product without a SKU shows **No SKU
in inFlow**. An admin can enter its weight manually or add the SKU in inFlow
and refresh. Internal product IDs never serve as substitute SKUs.

### Import missing product weights

1. Open **Shipping → Product shipping weights** as an admin. Click **Refresh
   inFlow catalog** and wait for it to finish before using a new export.
2. Choose **Import weights CSV** and select the original BigCommerce product export.
   Use the full file each time. Verify that its **Weight** field is pounds per
   unit. The importer performs no unit conversion. A smaller UTF-8 CSV with
   `SKU,Name,Weight (lb)` also works. Keep SKUs as text to preserve leading zeros.
3. Check **Missing weights** against the inFlow names. Only unique matches with
   blank TechHub weights appear here. All start checked. Uncheck any uncertain
   rows, then choose **Save … missing weights**. Closing the preview saves nothing.
4. **Already saved** includes manual entries and previous imports. Even if this
   export differs, the saved weight wins. Use the individual **Save weight**
   button for an intentional correction. CSV rows without an active inFlow SKU
   match appear only in the skipped count. **Needs review** shows problems with
   matched SKUs, such as duplicate entries or unusable weights. Use **Missing
   weights only** to find active products still blank, including those absent
   from the file. Verify the two names before saving if a SKU has been reused.

Matching ignores surrounding whitespace and letter case. It preserves punctuation
and leading zeros. Storefront IDs and product names never determine the match.
Images are ignored. In the full BigCommerce export, keep the original row order.
Each **Variant** row uses the weight of the preceding **Product** in its group,
even if the variant row lists a different weight. The preview shows the parent
SKU under **CSV lb**. A variant matches its own active inFlow SKU, so the parent
can be absent from inFlow. Two variants weighing 0.50 lb each add 1 lb when
packed together. Saved weights always win. After deploying this update, import
the original export again to fill missing variant weights.

A variant needs a valid physical parent with a positive weight. Nonphysical products,
test or template names, duplicate or unmatched SKUs, and invalid weights are
excluded. Use positive weights up to 150 lb. Values round up to 0.001 lb.
Upload limits are 8 MiB, 50,000 records and 5,000 product or variant rows.

The admin API previews and rechecks the CSV against the local shipping catalog
on save. If a matching product or weight changed, preview again. One transaction
writes the selected weights and audit entries to TechHub. The source CSV is
discarded. This leaves inFlow and BigCommerce unchanged. The catalog update
requires no new configuration variable, dependency or printer update.

Previously stored HTML names are resolved safely on read without deleting products
or weights. No data migration is required for this naming correction. Names are
shown as ordinary React text; the app does not render description HTML.

## Change orders in a saved packing plan

Opening unsaved packing does not reserve orders. Saving packing does. A grey
checkbox means the order belongs to a saved packing plan. On **Shipping → Ready
orders**, **Continue packing** resumes that plan; **Clear packing plan** opens the
confirmation directly on the order-selection screen. The workspace no longer
contains the clear action.

The confirmation loads the current plan and lists all its member orders, including
members outside the current search. **Keep packing plan** changes nothing.
Confirming **Clear packing plan** releases all members together and clears boxes,
recipient selection and quote. Members become available on the same screen.
The first released order and compatible orders are selected up to the 50-order limit. Search
is cleared so the returned orders are visible. Staff can remove any member,
including the previous primary order, add others, repack, save and quote again.
QA, product weights, contacts and carrier-handoff state remain unchanged.

The existing server release endpoint still checks exact shipment ID, revision and
status atomically against save/rate/create operations. It retains the audit
snapshot and protects replacement plans from stale tabs. Created, processing,
uncertain or carrier-artifact-bearing shipments cannot be cleared. This is not a
FedEx cancellation. Internal stored statuses and API field names stay compatible;
the interface calls an unfinished shipment a **Packing plan**.

## Original order delivery references

The order-selection cards show each order's original delivery location and address.
During recipient selection, **Original order delivery details** displays every
selected order beside the saved-contact picker: order number, requester name,
location, company, street, suite/room, city/state/ZIP and country. Long batches
scroll within the reference panel. **Open original order details** opens a new tab.

These references come from each order's stored delivery location and shipping
address; they are never filled from the selected shipping contact. Missing details
remain marked as unlisted, with an order-details link. Selecting a saved contact
updates the shipment recipient while retaining references such as Dallas 3300 and
Dallas 3302. Changing contacts does not bypass location checks. Values render
as React text. Repeated guidance and duplicate price summaries are removed while
operational errors, missing weights, unassigned counts and confirmations remain.

## Shipment history

**Shipping → Shipment history** shows saved packing plans, attempts and labels,
including after handoff. It reads local records, newest first, 25 per page, with
search by any member order number or master tracking. Each batch appears once with
recipient, package count, label status, service, environment, saved time and quoted
estimate. Estimates are not final billed charges.

**Continue packing** resumes an unfinished plan. **Open shipment / labels** reopens
saved PDFs for download/reprint. History does not create carrier transactions or
print jobs. Credentials, raw carrier payloads and encoded PDFs stay excluded from
list responses. Label downloads, cropping and print-agent authorization are unchanged.

## Server setup

Apply the additive migration using the existing deployment process:

```sh
cd backend
alembic upgrade head
```

Configure the following in the backend environment, then restart the web app:

```dotenv
FEDEX_ENABLED=true
FEDEX_CLIENT_ID=<FedEx sandbox API key>
FEDEX_CLIENT_SECRET=<FedEx sandbox secret>
FEDEX_ACCOUNT_NUMBER=<FedEx test shipping account number>
FEDEX_SHIPPER_JSON={"name":"TechHub","company":"Texas A&M University","phone":"YOUR_PHONE","address1":"YOUR_STREET","address2":"","city":"College Station","state":"TX","postal_code":"77843","country":"US","residential":false}
```

Use credentials from a FedEx Developer Portal sandbox project with Ship API and
Rates and Transit Times API access.
Do not put credentials into source control, frontend variables, or chat. The hostname
is fixed to `https://apis-sandbox.fedex.com`; browser requests cannot choose another
account, sender, or endpoint. Production activation is deliberately outside this pilot.
Without configuration, staff can still maintain weights and save packing plans.

### Check loaded FedEx settings (admins only)

Open **Settings → Overview → System status → FedEx Sandbox**, beside the existing
SharePoint and Microsoft integration entries. **Refresh system status** reloads
the backend's current configuration report. This entry is not on the Shipping page.

The checks show shipping enabled/disabled, API key/secret/test account set/missing,
and sender address/phone valid/invalid/missing. They never return credential values,
account numbers, or sender details. The API enforces admin access, and ordinary
users do not request or see these diagnostics.

**Configured** means required settings are loaded and the sender structure is
valid; it does not claim FedEx accepted the credentials. After a coworker edits the
dev server's private `backend/.env`, reload the web app before refreshing this
panel. Changing a local `.env` does not change the deployed server. Save a packing
plan and choose **Get FedEx prices** to test OAuth and Rates API access. Create a
sandbox shipment to verify Ship API access; printing needs the test workstation.

## Printable PDF sizing and the print queue

The source FedEx PDF remains saved unchanged. The ordinary label download and the
print-agent file endpoint prepare the same 4 × 6-inch (288 × 432-point) PDF. An
already-correct page is retained byte-for-byte. On larger pages, only blank margins
are trimmed, with the available whitespace retained around visible content rather
than a mandatory extra border. A landscape
6 × 4 label is rotated. Original text and barcode vector objects are copied at 1:1;
the rendering pass locates margins and is not the printed label. Malformed, blank,
multi-page or oversized-content PDFs are refused rather than silently clipping or
shrinking. **Download carrier original** bypasses preparation for inspection.

### Letter-page labels rejected by the earlier crop check

Some FedEx PDFs contain a valid near-full-width 4 × 6 label on letter-size paper.
The earlier crop check added a mandatory 6-point border on both sides before
checking fit, incorrectly rejecting artwork that fits the stock at original scale.
The corrected check compares the artwork itself with the stock, then centers the
available blank margin. It still rejects genuinely oversized content and does not
shrink, rasterize or clip label objects. Portrait and landscape cases are covered
by synthetic regression fixtures; uploaded customer labels are not included in
source control or test fixtures.

The fix also decodes JSON error responses returned as Blobs by PDF downloads. The
server's actual message remains visible near the label controls, rather than just
an HTTP 400 toast. HTML/binary/oversized error bodies use a safe fallback. Original
PDF download remains available. Retrying the existing label uses the saved carrier
result, without creating another shipment or print job. This fix adds no dependency,
private environment setting, printer-agent change or database migration.

A hosting operator must install the new dependency **before testing prepared
labels**. From a PythonAnywhere Bash console on the dev server:

```bash
cd /home/techhub/techhub-dns-dev/backend
.venv/bin/python -m pip install -r requirements.txt
```

Use the virtualenv configured for the dev app if it differs. A working
**Download 4 × 6 label PDF** confirms that the backend can already prepare
that label. Pairing adds no server packages, environment keys or migrations.

## Brother QL-1110NWB setup

Leave the picklist agent running. Use the [Windows guide](../ops/label_printer/READ-ME-FIRST.txt)
to install one native dev label agent. The admin card is at **Settings → Overview →
FedEx label printer** on [dev](https://dev-techhub.pythonanywhere.com/settings).
Download and extract the Windows agent, set the portrait 4 × 6 stock, run
`SETUP.cmd` and `PRINT-TEST-LABEL.cmd`, then check all four borders and the
one-inch line. The installer uses its own virtual environment for requests,
PyMuPDF, Pillow and pywin32. No PDF viewer or shared agent token is needed.

Check the waiting count, click **Generate pairing code** and open
`START-LABEL-AGENT.cmd`. Enter the code when prompted. Each code expires after
ten minutes or first use. Issuing a new code cancels the old one. The PC polls
every 15 seconds while its window is open. **Agent online** means it checked in
within the last minute. Confirm the PC name and Windows queue. Check the
physical label and barcode even after Windows accepts a print.

The dev queue includes existing pending labels and one label per new sandbox
box. The agent can claim only labels linked to saved sandbox shipments. The
server supplies one prepared PDF per claim. Acknowledgements are restricted
to that PC's active job. A lost confirmation never causes automatic resubmission.
The operator can request **Reprint saved label** after checking for a physical
copy. Downloading, pairing and reprinting never create a new shipment.

One internal `system_settings` row holds pairing hashes, PC and printer names,
check-in time and the active job ID. The PC keeps its key under Windows user
protection. Normal Settings responses and audit events omit the code and key.
Admins can use **Disconnect PC** to revoke future requests. A print already
submitted to Windows may still finish. Only one PC can pair at a time.

An admin can use Settings from a laptop before the Windows agent is installed.
The status card reads TechHub's database and does not contact the printer.
PythonAnywhere may forward a public HTTPS request to Flask over HTTP. The API
checks the exact dev hostname and deployment directory independently of this
internal scheme. Generating a code and disconnecting a PC require the browser's
HTTPS dev origin. The agent always contacts the HTTPS dev endpoint.

## Failure and recovery behavior

- Packing uses optimistic revisions. Stale edits, item changes, product-weight changes, or saved-contact
  changes require saving/reviewing again before shipment creation.
- Creation is claimed and committed before contacting FedEx. Concurrent staff
  requests and repeated browser requests cannot submit the same order twice.
- A definite FedEx rejection (or OAuth failure before creation) allows correction
  and retry. A timeout or uncertain response becomes **needs review**, blocking
  automatic resubmission because a shipment may already exist.
- The exact outbound request, raw successful response, tracking numbers, and PDF
  labels are persisted in the database. Responses are saved before label parsing
  and print queuing. Interrupted local response processing can be resumed without
  a second FedEx request.
- A record stuck in **creating** after an interrupted worker also needs manual
  reconciliation. Use its shipment UUID, sent as `x-customer-transaction-id`, and
  stored request to locate the transaction in FedEx. This identifier is for
  correlation; the code does not assume FedEx treats it as an idempotency key.
- Do not delete or reset an uncertain record just to retry. An admin should confirm
  the carrier outcome and reconcile any existing shipment/labels first. This pilot
  does not add carrier cancellation, label recovery, or an admin reset endpoint.
- Labels with expired workstation claims become failed instead of being silently
  reprinted. Check physical output before explicitly requesting a reprint.
- Labels and raw carrier responses contain recipient information. They are kept
  in authenticated app storage, not public URLs or logs. Database backups need to
  include the new tables.

## Verification

Backend tests mock FedEx and printers. They cover quantities, partial-order picks,
service exclusions, weight-only requests, package limits, optimistic revisions,
repeated/concurrent creation, uncertain outcomes, saved-response recovery, auth,
label mapping, printer routing, account-price sorting, quote expiry/invalidation,
cheapest selection, contact autofill, city/location matching, mixed-destination rejection,
per-order product ownership, order reservations, follower access, and QA revalidation for every member. The UI was checked in Chromium using
mocked API responses; actual FedEx sandbox and printer acceptance still require
the configured account and workstation.

FedEx references:

- https://developer.fedex.com/api/en-us/catalog/ship/v1/docs.html
- https://developer.fedex.com/wirc/json/api_groups/Ship/Shipment-Resource.json
- https://developer.fedex.com/api/en-us/catalog/rate/v1/docs.html
- https://cloudapi.inflowinventory.com/docs/api/swagger.json

Rate quotes use existing JSON draft storage. Run `alembic upgrade head` through `0026_shipping_delivery_merge` for contacts and combined-order reservations; existing single-order shipments are backfilled. Drafts saved with the earlier dimensions/manual
weight fields must be saved again before requesting prices.

## FedEx address-book CSV

Export the address book from your FedEx account using its Import/Export tools,
then import that CSV once in **Shipping → Manage address book**. No upload is needed per shipment. Up to 4 MB / 10,000 rows are accepted. Common
header spellings are recognized; the expected template is:

```csv
Contact ID,Contact Name,Company,Phone Number,Address Line 1,Address Line 2,City,State,Postal Code,Country,Residential
```

Contact ID is optional; preserve it when available so reimports update the same
contact. Without an ID, matching uses name/company/address. CSV formats without
recognized headers are rejected with an explanation rather than guessing column
positions. All rows are checked before database writes. The importer does not
require FedEx API credentials and can be tested offline with fictional contacts.

The native **FedExABExport.csv** format is also supported without editing:
`Nickname`, `FullName`, `FirstName`, `LastName`, `AddressOne`, `AddressTwo`, `Zip`,
`PhoneNumber`, `CountryCode`, and `ResidentialFlag` map to the saved contact.
Nickname is the displayed/searchable location label (for example, Dallas 3302),
while FullName remains the recipient printed on the shipment. If FullName is
blank, first/last name, company, or nickname can provide the recipient name.

Native `ResidentialFlag=R` means residential and `C` means commercial. Nine-digit
US ZIPs are formatted as ZIP+4 with leading zeroes preserved.
Extra empty trailing columns from FedEx are allowed; unexpected non-empty extra
cells still stop the import. Unused billing, service, and notification preferences
are ignored: shipments continue to use the app's configured account and cheapest
eligible quoted service. Reimporting the same nickname updates its contact rather
than creating another record. No new database migration is needed.

Official FedEx address-book information: https://www.fedex.com/en-us/address-book.html

Packing allowance settings from older versions are ignored. Existing drafts must be saved again with a saved-contact selection or an authorized admin override before requesting new prices. Apply migration `0025_shipment_orders` before combining orders. It adds a unique reservation for each member order and backfills existing shipments.

## Order-first batches and recipient choice

The queue is based on shipping QA eligibility, not destination matching. Staff
choose the orders first and select the actual saved recipient in the workspace.
The source city/name/address remains available for reference, but does not gate
selection or decide where the shipment goes. The final saved contact applies to
every selected order and package. Staff can also use an admin-authorized one-off
recipient for the batch. No automatic city or contact assignment is performed for
new batches. Recipient choice is explicit and persisted with packing.

Before quoting or submitting, the server rechecks every selected order's shipping
QA, handoff state, unshipped quantities, product weights, and saved recipient.
Changed quantities or recipient details require review. A member can belong to
only one shipment, and opening any member shows the complete shared plan.
Saving a draft without a member releases that member's reservation; submitted or
uncertain shipments cannot be edited to release orders. Label creation records
shared tracking in every member's audit history and leaves carrier handoff separate.

## Compatibility and migrations

This order-first update targets dev commit
`0ddabd3f7ed9cbefcbb658d4f6e10d7c8bc1ddc8`, checked November 23, 2026. It preserves
the new delivery-photo evidence and attached-services QA features.

The upstream `0023_delivery_evidence` migration and the existing shipping
migrations form two branches from `0022_compat_bundle_ready`.
`0026_shipping_delivery_merge` joins them into one head without renaming or
rewriting existing revisions. Run `alembic upgrade head` normally. This supports
both a current dev database and a database that already tested the older shipping
ZIP. Do not remove, stamp over, or manually rerun either branch.

Order-first selection, the saved-contact picker, and dynamic box creation use existing shipment JSON and member reservations. This update adds no database migration.
