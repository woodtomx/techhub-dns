# FedEx shipping

FedEx charges the account when it scans the package label. Creating or printing a label alone does not incur a shipping charge. See [FedEx’s guidance on unused labels](https://www.fedex.com/en-us/shipping/create-shipping-label.html). **Confirm handoff** sends tracking to inFlow and can fulfill the selected orders.

## Staff workflow

1. **Select orders.** Open **Shipping → Ready orders**. Search by order number and select up to 50 orders for one recipient. Choose **Pack selected orders** or the button showing the selected count.
2. **Pack items.** Assign each unit to a numbered box. Choose **New numbered box** to create the next box and assign that unit. Choose **Use as box** for a single item that ships in its own carton. Match each serial number to the physical unit.
3. **Check weights.** TechHub adds the unit weights in each box. Empty boxes are omitted. Each package must weigh more than zero and at most 150 lb, with up to 40 packages per shipment. Ask an admin to [resolve missing weights](#product-names-skus-and-saved-weights).
4. **Choose a recipient.** Compare the original order details with the saved FedEx contact. Check the street, suite, ZIP and phone. Only an admin can enter a one-off address. That address stays with the shipment.
5. **Review the rate.** Select **Save packing & review totals**, then **Get FedEx prices**. TechHub selects the lowest eligible US account rate for the full shipment. If FedEx quotes other services, an admin can select **Override FedEx service** and choose a service by name and price. For example, select **FedEx Priority Overnight** for an urgent shipment when available. Clear the override or refresh prices to return to the lowest rate. The override applies only to this shipment. Check the service and estimate before creating labels. Estimates over $100 require an extra confirmation. A quote expires after 15 minutes or a ship-date change. Refresh the quote after changing packing or recipient details.
6. **Create labels.** Choose **Review FedEx shipment** and check the address and total before **Create FedEx labels**. If label creation is disabled, ask the server owner to verify approval. Each box gets a tracking number and a 4 × 6 print job. Check the physical output against each box.
7. **Record handoff.** At carrier handoff, choose **Ready orders → Mark Shipped** on any order in the shipment. Review every listed order and select **Confirm handoff** once. Verify the [inFlow result](#inflow-ship-tab).

Rates use product weights only. FedEx can adjust charges for dimensional weight. The app assumes an existing scheduled pickup and does not book a pickup.

## Combining orders by location

Select the first order to set the delivery location. Capitalization and extra spaces do not affect matching. Different sites in the same city, such as Dallas 3300 and Dallas 3302, stay separate. If a location is missing, pack the order alone.

Different requester names can share a saved recipient. For example, two Galveston orders can go to the same receiving office. If a location was entered incorrectly, an admin can allow different locations for one shipment after verifying the shared destination.

## Change orders in a saved packing plan

Before saving, use **Back to order selection** to change the batch. After saving, choose **Continue packing** to resume or **Clear packing plan** to release all members. Clearing removes the boxes, contact selection and price. QA remains complete. Once creation starts, check shipment history before taking further action.

## inFlow Ship tab

Creating or reprinting a label leaves inFlow unchanged. For existing labels, use **Mark Shipped** in **Ready orders** without creating more labels. Confirming handoff records **Delivered** in TechHub, then sends the carrier, handoff date, quantities, serials and tracking to inFlow. Delivered means the carrier received the shipment. It does not confirm arrival at the destination.

| Box | Contents | Orders that receive this tracking number |
| --- | --- | --- |
| Box 1 | Items from A and B | A and B |
| Box 2 | Another item from A | A only |

**Synced** means TechHub verified the update in inFlow. If an update is unconfirmed, check the picked quantities, existing shipments and any active picking session. Close the session only when picking is complete. Use **Retry inFlow only** in the saved shipment. It checks unfinished orders without creating or printing another label.

For a partial order, verify the specific leg and its unshipped picks. Leave the remaining units on the original order. Stop if the serials or quantities disagree.

## Removing a stale entry

Admins can remove an entry from either Shipping list. The change applies to everyone using that site.

- In **Ready orders**, choose **Remove from queue** and confirm the order number. This works for a partial order with labels and no remaining products. Other orders in the shipment stay listed. Restore any missing members before recording a combined handoff.
- In **Shipment history**, choose **Remove from history**. Review all the order numbers in the shipment before confirming. This leaves the ready queue unchanged. If someone creates labels for a previously hidden packing plan, the shipment returns to history.
- To undo a removal, open the same tab, select **Show removed**, find the entry and choose **Restore**.

Removal only changes list visibility. It keeps the original order, tracking numbers, labels, documents and print jobs. It does not clear a packing plan, mark an order shipped, cancel a FedEx shipment or update inFlow.

## Shipment history

Open **Shipping → Shipment history** and search by order number or master tracking. Choose **Open shipment / labels** and locate the box.

| What you see | What to do |
| --- | --- |
| Pending or claimed | Check the agent and Windows queue. The label may still print. |
| Completed | Windows accepted the job. Verify the physical label and barcode. |
| Missing or damaged label | Once the previous job has ended, choose **Reprint saved label**. It keeps the original tracking number. |
| Label sizing error | Inspect **Download carrier original**. Never crop through a barcode. |
| Needs review | Open the shipment and check the error, time and reference. Ask an admin to review the attempt. |

**Download 4 × 6 label PDF** provides the prepared label for manual printing. Check for duplicate copies before applying labels.

### Reopen packing

If FedEx may have received a live request, verify with FedEx that no shipment was created. If tracking exists, keep the order on hold and use the original shipment.

When no response, tracking, label or print job was saved, an admin can choose **Reopen packing → Return to packing**. The orders, boxes and recipient stay together. Reopening clears the quote and sends nothing to FedEx or inFlow. Choose **Get FedEx prices**, review the service and select **Create FedEx labels** once.

## Product names, SKUs, and saved weights

In **Shipping → Product shipping weights**, an admin selects **Refresh inFlow catalog** after catalog changes. The last complete refresh determines which products appear. The **Internal** and **Testing** inventory categories are excluded. Saved weights follow the inFlow product ID.

Enter pounds per unit, including the product carton if it ships with the item. Use **Save weight** to correct a value or enter the weight for an active product without a SKU.

### Import missing product weights

1. Refresh the inFlow catalog, then choose **Import weights CSV**. Use the original BigCommerce export in its original row order. Verify the weights are in pounds.
2. Check **Missing weights** and deselect uncertain matches. Each variant uses its parent product’s weight and matches its own active inFlow SKU. Preserve leading zeros in SKUs.
3. Save the selected weights. **Already saved** values stay unchanged. Resolve duplicate SKUs or invalid weights under **Needs review**. Repeat the import when products are added.

The CSV supplies weights only. Historical storefront products cannot add items to the inFlow catalog.

## FedEx address-book CSV

An admin imports the unedited **FedExABExport.csv** under **Shipping → Manage address book**. Contacts are shared across shipments. Reimport when the address book changes. The nickname identifies the location in search results and the recipient name appears on the label.

If a saved contact changes during packing, choose **Use updated contact**, verify the address and refresh the price.

## Brother QL-1110NWB setup

See [FedEx setup and printer pairing](setup/fedex.md) for configuration, printer pairing and restart instructions.
