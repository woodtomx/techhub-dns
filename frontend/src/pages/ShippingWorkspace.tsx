import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { shippingApi } from "../api/shipping";
import type { PackingPlan, Recipient, ShippingBox, ShippingWorkspace as Workspace } from "../api/shipping";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogFooter } from "../components/ui/dialog";
import { extractApiErrorMessage } from "../utils/apiErrors";
import { useAuth } from "../contexts/AuthContext";
import { OriginalOrderDeliveryDetails } from "../components/shipping/OriginalOrderDeliveryDetails";
import { shippingStatusLabel } from "../components/shipping/shippingStatus";

type BoxSettings = Omit<ShippingBox, "items"> & { key: string };

const emptyBox = (key: string, name: string, own = false): BoxSettings => ({
    key, name, use_as_box: own,
});

function nextBoxName(boxes: BoxSettings[]) {
    const numbers = boxes.map(box => Number(/^box\s+(\d+)$/i.exec(box.name.trim())?.[1] ?? 0));
    return `Box ${Math.max(0, ...numbers.filter(Number.isSafeInteger)) + 1}`;
}

function PackingEditor({ data, orderId, refresh }: { data: Workspace; orderId: string; refresh: () => void }) {
    const { isAdmin } = useAuth();
    const shipment = data.shipment;
    const [recipient, setRecipient] = useState<Recipient>(shipment?.draft.recipient ?? data.recipient);
    const units = data.items.flatMap(item => Array.from({ length: item.quantity }, (_, index) => ({
        ...item, unit: index + 1, serial: item.serial_numbers?.[index],
        key: `${item.order_id}:${item.product_id}:${item.serial_numbers?.[index] ?? index}`,
    })));
    const [boxes, setBoxes] = useState<BoxSettings[]>(() => {
        if (!shipment) return [emptyBox("box-1", "Box 1"), emptyBox("box-2", "Box 2")];
        const saved: BoxSettings[] = shipment.draft.boxes.map((box, index) => ({ ...box, key: `saved-${index}` }));
        while (saved.filter(box => !box.use_as_box).length < 2) {
            saved.push(emptyBox(`available-${saved.length}`, nextBoxName(saved)));
        }
        return saved;
    });
    const [assignments, setAssignments] = useState<Record<string, string>>(() => {
        const result: Record<string, string> = {};
        const consumed: Record<string, number> = {};
        shipment?.draft.boxes.forEach((box, index) => box.items.forEach(item => {
            const itemKey = `${item.order_id ?? data.order_ids[0]}:${item.product_id}`;
            if (item.serial_numbers?.length) {
                for (const serial of item.serial_numbers) result[`${itemKey}:${serial}`] = `saved-${index}`;
                return;
            }
            const start = consumed[itemKey] ?? 0;
            for (let i = start; i < start + item.quantity; i++) result[`${itemKey}:${i}`] = `saved-${index}`;
            consumed[itemKey] = start + item.quantity;
        }));
        return result;
    });
    const [dirty, setDirty] = useState(false);
    const [confirm, setConfirm] = useState(false);
    const [reviewReopen, setReviewReopen] = useState(false);
    const [verified, setVerified] = useState(false);
    const [serviceOverride, setServiceOverride] = useState<string | null>(null);
    const [selectedContact, setSelectedContact] = useState(shipment?.draft.contact_id ?? data.contact_id ?? "");
    const live = data.config.environment === "production";
    const ratesOnly = live && data.config.purchases_enabled !== true;
    const canRetryInflow = shipment?.handoff_recorded && shipment.environment === data.config.environment;
    const preview = shipment?.inflow_orders?.some(order => order.status === "preview");
    const [manualOverride, setManualOverride] = useState(shipment?.draft.manual_address_override ?? false);
    const location = useLocation();
    const [approved, setApproved] = useState(() => !!shipment?.draft.location_override ||
        (!shipment && location.state?.locationOverride === true));
    const locationOverride = !!data.location_conflict && isAdmin && approved;
    const [contactSearch, setContactSearch] = useState("");
    const [contactFilter, setContactFilter] = useState("");
    const [selectedContactLabel, setSelectedContactLabel] = useState("");
    useEffect(() => {
        const timer = window.setTimeout(() => setContactFilter(contactSearch.trim()), 300);
        return () => window.clearTimeout(timer);
    }, [contactSearch]);
    const contactsQuery = useQuery({
        queryKey: ["shipping-order-contacts", orderId, contactFilter],
        queryFn: () => shippingApi.contacts(orderId, contactFilter),
        staleTime: 60000,
    });
    const contacts = contactsQuery.data ?? [];
    const savedContact = contacts.find(contact => contact.id === selectedContact);
    const contactChanged = !!savedContact && (Object.keys(recipient) as Array<keyof Recipient>)
        .some(key => savedContact.recipient[key] !== recipient[key]);
    const editable = !shipment || ["draft", "rejected"].includes(shipment.status);
    const activeBoxes = boxes.filter(box => Object.values(assignments).includes(box.key));
    const missingWeights = data.items.some(item => item.weight_lb === null);
    const unassigned = units.filter(unit => !assignments[unit.key]).length;
    const buildPlan = (): PackingPlan => ({
        order_ids: data.order_ids, recipient, service_type: shipment?.draft.service_type ?? "FEDEX_GROUND",
        location_override: locationOverride,
        contact_id: selectedContact || null, manual_address_override: manualOverride,
        boxes: activeBoxes.map(box => {
            const counts = new Map<string, ShippingBox["items"][number]>();
            units.filter(unit => assignments[unit.key] === box.key).forEach(unit => {
                const key = JSON.stringify([unit.order_id, unit.product_id]);
                const item: ShippingBox["items"][number] = counts.get(key) ?? { order_id: unit.order_id, product_id: unit.product_id, quantity: 0 };
                if (unit.serial) (item.serial_numbers ??= []).push(unit.serial);
                item.quantity++; counts.set(key, item);
            });
            return { name: box.name, use_as_box: box.use_as_box, items: [...counts.values()] };
        }),
    });
    const save = useMutation({
        mutationFn: () => shippingApi.save(orderId, buildPlan(), shipment?.revision ?? 0),
        onSuccess: () => { toast.success("Packing saved. Get the cheapest FedEx price."); setDirty(false); refresh(); },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Packing could not be saved")),
    });
    const create = useMutation({
        mutationFn: (confirmedHighCost: boolean) => shippingApi.create(
            orderId, shipment!.revision, confirmedHighCost, live ? shipment!.id : undefined,
            isAdmin && serviceOverride ? serviceOverride : undefined,
        ),
        onSuccess: result => { setConfirm(false); refresh(); if (result.status === "created") {
            toast.success("FedEx labels saved and queued for the Brother printer");
        } else toast.info(result.last_error ?? "Shipment is processing. Refresh for its current status."); },
        onError: (error: unknown) => { setConfirm(false); refresh(); toast.error(extractApiErrorMessage(error, "Could not confirm shipment creation. Refresh its status before continuing.")); },
    });
    const download = useMutation({
        mutationFn: ({ index, original = false }: { index: number; original?: boolean }) => original ? shippingApi.download(orderId, index, true) : shippingApi.download(orderId, index),
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Label download failed")),
    });
    const reprint = useMutation({
        mutationFn: (index: number) => shippingApi.print(orderId, index),
        onSuccess: () => { toast.success("Saved label queued for printing"); refresh(); },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Could not queue the label")),
    });
    const rates = useMutation({
        mutationFn: () => shippingApi.rates(orderId, shipment?.revision ?? 0),
        onSuccess: () => { toast.success("Prices loaded; the cheapest eligible service is selected"); refresh(); },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Could not retrieve FedEx prices")),
    });
    const sync = useMutation({
        mutationFn: () => shippingApi.retryInflow(orderId, shipment!.revision),
        onSuccess: result => {
            if (result.inflow_orders?.every(order => order.status === "synced")) toast.success("inFlow shipping confirmed");
            else toast.error("Some inFlow orders still need review.");
        },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Check the saved shipment before retrying inFlow.")),
        onSettled: refresh,
    });
    const reopen = useMutation({
        mutationFn: () => shippingApi.reopen(orderId, shipment!.id, shipment!.revision, verified),
        onSuccess: () => {
            setReviewReopen(false);
            toast.success("Packing reopened. Get FedEx prices to continue.");
        },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Could not reopen packing.")),
        onSettled: refresh,
    });
    const busy = save.isPending || create.isPending || rates.isPending || sync.isPending || reopen.isPending;
    const recipientAllowed = manualOverride ? isAdmin : !!selectedContact && !contactChanged;
    const quote = shipment?.draft.rate_quote;
    const defaultRate = quote?.options.find(option => option.service_type === shipment?.draft.service_type);
    const alternatives = isAdmin ? quote?.alternatives : undefined;
    const selectedRate = serviceOverride
        ? alternatives?.find(option => option.service_type === serviceOverride)
        : defaultRate;
    const price = (amount: string, currency: string) => new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(amount));
    const highCost = !!selectedRate && Number(selectedRate.amount) > 100;
    const quoteExpired = !!quote && (quote.environment !== data.config.environment || Date.parse(quote.expires_at) <= Date.now());
    const changeBox = (key: string, patch: Partial<BoxSettings>) => { setBoxes(current => current.map(box => box.key === key ? { ...box, ...patch } : box)); setDirty(true); };
    const addNumberedBox = (unitKey?: string) => {
        const name = nextBoxName(boxes);
        const key = `numbered-${Date.now()}-${boxes.length}`;
        setBoxes(current => [...current, emptyBox(key, name)]);
        if (unitKey) setAssignments(current => ({ ...current, [unitKey]: key }));
        setDirty(true);
        toast.success(unitKey ? `${name} created and product assigned` : `${name} is available in each product's package selector`);
    };
    const assign = (unitKey: string, value: string) => {
        if (value === "new") { addNumberedBox(unitKey); return; }
        if (value === "own") {
            const key = `own-${unitKey}`;
            if (!boxes.some(box => box.key === key)) setBoxes(current => [...current, emptyBox(key, `Product box ${boxes.filter(box => box.use_as_box).length + 1}`, true)]);
            value = key;
        }
        setAssignments(current => ({ ...current, [unitKey]: value })); setDirty(true);
    };
    if (editable && data.location_conflict && !locationOverride) {
        return <section className="space-y-4">
            <p role="alert">These orders have different or missing delivery locations. Pack them separately or ask an admin to approve one destination.</p>
            <OriginalOrderDeliveryDetails orders={data.orders} />
            {isAdmin && <Button onClick={() => { setApproved(true); setDirty(true); }}>Allow different locations (admin only)</Button>}
        </section>;
    }
    return <div className="space-y-6">
        {data.orders.length > 1 && <p className="text-sm font-medium">{data.orders.map(order => order.order_number).join(" · ")}</p>}
        {editable && locationOverride && <p role="status" className="text-sm font-medium text-amber-700">Location override on. Verify the shared destination before saving.</p>}
        {!editable && shipment?.draft.location_override && <p className="text-sm">Admin location override used.</p>}
        {!data.config.configured
            ? <p role="alert" className="text-sm">{isAdmin ? `Setup needed: ${data.config.missing.join(", ")}.` : "FedEx setup needs an administrator."}</p>
            : ratesOnly && <p role="status" className="text-sm">FedEx label creation is disabled.</p>}
        {editable && !data.eligible && <p role="alert" className="text-sm">This order must complete shipping QA and be in the Shipping queue before a shipment can be created.</p>}
        {shipment?.last_error && <div role="alert" className="rounded-xl border border-destructive/50 p-4 text-sm">{shipment.last_error}</div>}
        {shipment && !editable && <section className="rounded-xl border border-border p-5 space-y-3">
            <h2 className="text-lg font-semibold">Shipment: {shippingStatusLabel(shipment.status)}</h2>
            {shipment.status === "needs_review" && <>
                <p className="break-all text-sm">Shipment reference: {shipment.id}</p>
                {shipment.updated_at && <p className="text-sm text-muted-foreground">Last attempt: {new Date(shipment.updated_at).toLocaleString()}</p>}
                {isAdmin && shipment.can_reopen && data.eligible && shipment.environment === data.config.environment ?
                    <Dialog open={reviewReopen} onOpenChange={open => {
                        if (!reopen.isPending) { setReviewReopen(open); setVerified(false); }
                    }}>
                        <Button disabled={busy} onClick={() => setReviewReopen(true)}>Reopen packing</Button>
                        <DialogContent>
                            <DialogHeader>
                                <DialogTitle>Reopen packing?</DialogTitle>
                                <DialogDescription>The boxes and recipient will stay saved. Get new prices and review the shipment before sending another request.</DialogDescription>
                            </DialogHeader>
                            <p className="break-words font-medium">{data.orders.map(order => order.order_number).join(" · ")}</p>
                            {live && <label className="flex items-start gap-2 text-sm">
                                <input type="checkbox" className="mt-1" checked={verified} disabled={busy} onChange={e => setVerified(e.target.checked)} />
                                I verified with FedEx that no shipment was created for this attempt.
                            </label>}
                            <DialogFooter>
                                <Button variant="outline" disabled={busy} onClick={() => { setReviewReopen(false); setVerified(false); }}>Cancel</Button>
                                <Button disabled={busy || (live && !verified)} onClick={() => reopen.mutate()}>
                                    {reopen.isPending ? "Reopening…" : "Return to packing"}
                                </Button>
                            </DialogFooter>
                        </DialogContent>
                    </Dialog>
                    : <p className="text-sm">{isAdmin ? "Check the saved shipment with FedEx before proceeding." : "Ask an admin to review this shipment."}</p>}
            </>}
            {shipment.master_tracking_number && <p>Master tracking: <strong>{shipment.master_tracking_number}</strong></p>}
            {!!shipment.inflow_orders?.length && <section aria-label="inFlow shipping" className="space-y-2 text-sm">
                <h3 className="font-semibold">inFlow Ship tab{preview ? " preview" : ""}</h3>
                {preview && <p>Use <Link className="underline" to="/shipping">Ready orders</Link> → Mark Shipped to update inFlow.</p>}
                {shipment.inflow_orders.map(order => <div key={order.number} className="rounded-md border border-border p-3">
                    <strong>{order.number}</strong> · FedEx · {order.boxes.length} {order.boxes.length === 1 ? "box" : "boxes"}
                    {order.status !== "preview" && <span> · {{ synced: "Synced", pending: "Pending", blocked: "Review needed", failed: "Update unconfirmed" }[order.status]}</span>}
                    {order.boxes.map(box => <div key={box.sequence} className="mt-1 flex flex-wrap justify-between gap-2">
                        <span>{box.name} · {box.quantity} {box.quantity === 1 ? "unit" : "units"}</span>
                        <span className="font-mono">{box.tracking}</span>
                    </div>)}
                    {!canRetryInflow && ["failed", "pending"].includes(order.status)
                        ? <p className="text-muted-foreground">Historical result only. Check this order in inFlow.</p>
                        : order.error && <p role="alert" className="text-destructive">{order.error}</p>}
                </div>)}
                {canRetryInflow && shipment.inflow_orders.some(o => ["pending", "failed"].includes(o.status)) &&
                    <Button variant="outline" disabled={busy} onClick={() => sync.mutate()}>{sync.isPending ? "Checking inFlow…" : "Retry inFlow only"}</Button>}
            </section>}
            {shipment.status === "creating" && <p className="text-sm">If this takes longer than expected, ask an admin to check transaction {shipment.id} with FedEx.</p>}
            {shipment.status === "processing_response" && <Button disabled={busy} onClick={() => create.mutate(false)}>Finish processing saved FedEx response</Button>}
            {download.isError && <p role="alert" className="text-sm text-destructive">{extractApiErrorMessage(download.error, "Label download failed")}</p>}
            {shipment.packages.map(box => <div key={box.index} className="rounded-lg border border-border p-4 space-y-2">
                <p className="break-words font-medium">{box.name} · {box.shipping_weight_lb} lb · {box.tracking_number}</p>
                <p className="text-xs text-muted-foreground">{box.print_jobs.map(job => `Print: ${job.status}${job.last_error ? ` — ${job.last_error}` : ""}`).join("; ") || "Not queued"}</p>
                <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={download.isPending} onClick={() => download.mutate({ index: box.index })}>Download 4 × 6 label PDF</Button>
                    <Button variant="outline" disabled={download.isPending} onClick={() => download.mutate({ index: box.index, original: true })}>Download carrier original</Button>
                    <Button disabled={reprint.isPending || box.print_jobs.some(job => ["pending", "claimed"].includes(job.status))} onClick={() => reprint.mutate(box.index)}>Reprint saved label</Button></div>
            </div>)}
        </section>}
        <fieldset disabled={!editable || busy || !data.eligible} className="min-w-0 space-y-6 disabled:opacity-70">
            <section className="rounded-xl border border-border p-5 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold">1. Pack items</h2>
                    <Link to="/shipping/products" className="text-sm underline">Product weights</Link></div>
                {missingWeights && <p role="alert" className="text-sm text-amber-600">Save missing product weights to continue.</p>}
                <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr><th className="p-2">Product / unit</th><th className="p-2">Weight (lb)</th><th className="p-2">Package</th></tr></thead><tbody>
                    {units.map(unit => <tr key={unit.key} className="border-t border-border"><td className="p-2">{data.orders.length > 1 && <span className="block text-xs text-muted-foreground">{unit.order_number}</span>}
                        {unit.name}{unit.quantity > 1 && <span className="text-muted-foreground"> ({unit.unit} of {unit.quantity})</span>}
                        {unit.serial && <span className="block font-mono text-xs">Serial {unit.serial}</span>}</td><td className="p-2">{unit.weight_lb ?? "Missing"}</td>
                        <td className="p-2"><select aria-label={`Package for ${unit.order_number} ${unit.name} unit ${unit.unit}`} className="rounded-md border border-input bg-background p-2" value={assignments[unit.key] ?? ""} onChange={e => assign(unit.key, e.target.value)}>
                            <option value="">Choose package…</option>{boxes.filter(box => !box.use_as_box || box.key === assignments[unit.key]).map(box => <option key={box.key} value={box.key}>{box.use_as_box ? "Use as box — " : ""}{box.name}</option>)}<option value="new">New numbered box ({nextBoxName(boxes)})</option><option value="own">Use as box (one product unit)</option>
                        </select></td></tr>)}
                </tbody></table></div>
                <Button variant="outline" aria-label="Add another box" onClick={() => addNumberedBox()}>Add another box ({nextBoxName(boxes)})</Button>
                {unassigned > 0 && <p className="text-xs text-muted-foreground">{unassigned} unassigned</p>}
            </section>
            <section className="rounded-xl border border-border p-5 space-y-4"><h2 className="text-lg font-semibold">2. Box weights</h2>
                {activeBoxes.length === 0 && <p className="text-sm">No boxes assigned.</p>}
                {activeBoxes.map(box => {
                    const productWeight = units.filter(unit => assignments[unit.key] === box.key).reduce((sum, unit) => sum + (unit.weight_lb ?? 0), 0);
                    return <div key={box.key} className="rounded-lg bg-muted/30 p-4 space-y-3">
                        <label className="block text-sm">Package name<Input maxLength={80} value={box.name} onChange={e => changeBox(box.key, { name: e.target.value })} className="mt-1 max-w-sm" /></label>
                        <p className="text-sm"><strong>FedEx weight: {productWeight.toFixed(3)} lb</strong></p>
                    </div>;
                })}
            </section>
            <section className="rounded-xl border border-border p-5 space-y-4"><h2 className="text-lg font-semibold">3. Recipient</h2>
                <div className="grid gap-4 lg:grid-cols-2">
                    <OriginalOrderDeliveryDetails orders={data.orders} />
                <div className="rounded-lg bg-muted/30 p-4 space-y-3">
                    <Input aria-label="Search FedEx contacts" placeholder="Search city, location, name, or address…" value={contactSearch} onChange={e => setContactSearch(e.target.value)} />
                    <label className="block text-sm font-medium">Ship to saved FedEx contact<select aria-label="Ship to saved FedEx contact" className="mt-1 block w-full rounded-md border border-input bg-background p-3 font-normal" disabled={contactsQuery.isPending} value={manualOverride ? "" : selectedContact} onChange={e => {
                        const contact = contacts.find(item => item.id === e.target.value);
                        setSelectedContact(e.target.value); setManualOverride(false); setDirty(true);
                        if (contact) { setRecipient({ ...contact.recipient }); setSelectedContactLabel(contact.label); }
                        else setSelectedContactLabel("");
                    }}><option value="">{contactsQuery.isPending ? "Loading saved contacts…" : "Choose a saved contact…"}</option>
                        {selectedContact && !savedContact && <option value={selectedContact}>{selectedContactLabel || recipient.name} · {recipient.city} (selected)</option>}
                        {contacts.map(contact => <option key={contact.id} value={contact.id}>{contact.label} · {contact.recipient.city} · {contact.recipient.address1}{contact.recipient.address2 ? `, ${contact.recipient.address2}` : ""}</option>)}
                    </select></label>
                    {contactsQuery.isError && <p role="alert" className="text-sm text-destructive">Could not load saved contacts. <Button variant="outline" disabled={contactsQuery.isFetching} onClick={() => void contactsQuery.refetch()}>Retry contacts</Button></p>}
                    {contactsQuery.isSuccess && contacts.length === 0 && <p className="text-sm">No matching contacts.</p>}
                    {contactChanged && !manualOverride && <p role="alert" className="text-sm text-amber-700">This saved contact changed. Use its updated details, then save packing and refresh the price. <Button variant="outline" onClick={() => { if (savedContact) { setRecipient({ ...savedContact.recipient }); setDirty(true); } }}>Use updated contact</Button></p>}
                    <div className="flex flex-wrap items-center gap-4"><Button variant="outline" disabled={contactsQuery.isFetching} onClick={() => void contactsQuery.refetch()}>{contactsQuery.isFetching ? "Loading contacts…" : "Refresh contacts"}</Button><Link to="/shipping/contacts" className="text-sm underline">Manage address book</Link></div>
                </div>
                </div>
                {isAdmin && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={manualOverride} onChange={e => { setManualOverride(e.target.checked); setSelectedContact(""); setSelectedContactLabel(""); setDirty(true); }} />One-off address override (admin only)</label>}
                {manualOverride && <p className="text-sm text-amber-700">An admin must complete this shipment. The address won’t be added to the address book.</p>}
                {recipient.country !== "US" && <p role="alert" className="text-sm text-amber-600">Use the international shipping process for {recipient.country}.</p>}
                {(!!selectedContact || manualOverride) && <><div className="grid gap-3 sm:grid-cols-2">{([
                    ["name", "Recipient name"], ["company", "Company (optional)"], ["phone", "Phone"], ["address1", "Street address"],
                    ["address2", "Suite / room (optional)"], ["city", "City"], ["state", "State (two letters)"], ["postal_code", "ZIP code"],
                ] as const).map(([field, label]) => <label key={field} className="text-sm">{label}<Input readOnly={!isAdmin || !manualOverride} value={recipient[field]} onChange={e => { setRecipient(current => ({ ...current, [field]: field === "state" ? e.target.value.toUpperCase() : e.target.value })); setDirty(true); }} /></label>)}</div>
                <label className="flex gap-2 text-sm"><input type="checkbox" disabled={!isAdmin || !manualOverride} checked={recipient.residential} onChange={e => { setRecipient(current => ({ ...current, residential: e.target.checked })); setDirty(true); }} />Residential address</label></>}
            </section>
            <Button disabled={busy || !recipientAllowed || missingWeights || unassigned > 0 || activeBoxes.length === 0} onClick={() => save.mutate()}>{save.isPending ? "Saving…" : "Save packing & review totals"}</Button>
        </fieldset>
        {editable && shipment && !dirty && <section className="rounded-xl border border-border p-5 space-y-3">
            <h2 className="text-lg font-semibold">4. FedEx service</h2>
            {shipment.draft.computed_boxes?.map((box, index) => {
                const count = box.items.reduce((sum, item) => sum + item.quantity, 0);
                return <p key={index} className="text-sm">{box.name} · {count} {count === 1 ? "unit" : "units"} · {box.shipping_weight_lb} lb</p>;
            })}
            <p className="text-sm">{shipment.draft.recipient.name} · {shipment.draft.recipient.address1}, {shipment.draft.recipient.city}, {shipment.draft.recipient.state} {shipment.draft.recipient.postal_code}</p>
            <Button variant="outline" disabled={!data.config.configured || !data.eligible || !recipientAllowed || busy} onClick={() => rates.mutate()}>{rates.isPending ? "Getting FedEx prices…" : quote ? "Refresh FedEx prices" : "Get FedEx prices"}</Button>
            {isAdmin && defaultRate && !quoteExpired && alternatives === undefined &&
                <p className="text-sm">Refresh FedEx prices to check for other services.</p>}
            {defaultRate && !quoteExpired && !!alternatives?.length && <>
                <label className="flex gap-2 items-center text-sm">
                    <input type="checkbox" disabled={busy} checked={serviceOverride !== null}
                        onChange={e => setServiceOverride(e.target.checked ? "" : null)} />
                    Override FedEx service (admin only)
                </label>
                {serviceOverride !== null && <label className="block text-sm font-medium">
                    FedEx service
                    <select className="mt-1 block w-full rounded-md border border-input bg-background p-3 font-normal"
                        disabled={busy} value={serviceOverride} onChange={e => setServiceOverride(e.target.value)}>
                        <option value="">{defaultRate.name} · {price(defaultRate.amount, defaultRate.currency)} (lowest rate)</option>
                        {alternatives.map(rate => <option key={rate.service_type} value={rate.service_type}>
                            {rate.name} · {price(rate.amount, rate.currency)}
                        </option>)}
                    </select>
                </label>}
            </>}
            {selectedRate && serviceOverride === null && !quoteExpired && <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border p-4 text-sm">
                <span>{selectedRate.name}</span>
                <strong>{price(selectedRate.amount, selectedRate.currency)}</strong>
            </div>}
            {quoteExpired && <p role="alert" className="text-sm text-amber-600">Prices expired. Refresh before creating the shipment.</p>}
            <Button disabled={ratesOnly || !data.config.configured || !data.eligible || !recipientAllowed || busy || !selectedRate || quoteExpired} onClick={() => setConfirm(true)}>Review FedEx shipment</Button>
        </section>}
        <Dialog open={confirm} onOpenChange={value => { if (!create.isPending) setConfirm(value); }}><DialogContent><DialogHeader><DialogTitle>{highCost ? "Confirm shipment over $100" : "Create FedEx shipment?"}</DialogTitle></DialogHeader>
            <DialogDescription>{data.orders.length === 1 ? "Order" : "Orders"} {data.orders.map(order => order.order_number).join(", ")} for {shipment?.draft.recipient.name} at {shipment?.draft.recipient.address1}, {shipment?.draft.recipient.address2} {shipment?.draft.recipient.city}, {shipment?.draft.recipient.state} {shipment?.draft.recipient.postal_code}. {selectedRate?.name} (estimated {selectedRate ? price(selectedRate.amount, selectedRate.currency) : "price unavailable"}) · {activeBoxes.length} {activeBoxes.length === 1 ? "box" : "boxes"}. One label per box.{live && " FedEx charges the account when it scans each package label."}</DialogDescription>
            <DialogFooter><Button variant="outline" disabled={create.isPending} onClick={() => setConfirm(false)}>Back</Button><Button disabled={ratesOnly || create.isPending || !selectedRate || quoteExpired} onClick={() => create.mutate(highCost)}>{create.isPending ? "Creating…" : "Create FedEx labels"}</Button></DialogFooter>
        </DialogContent></Dialog>
    </div>;
}

export default function ShippingWorkspace() {
    const { orderId = "" } = useParams();
    const client = useQueryClient();
    const [params] = useSearchParams();
    const orders = params.get("orders") ?? "";
    const contact = params.get("contact") ?? "";
    const query = useQuery({ queryKey: ["shipping-workspace", orderId, orders, contact], queryFn: () => shippingApi.workspace(orderId, orders, contact), refetchInterval: 5000 });
    const queueLink = params.get("from") === "history" ? "/shipping?tab=history" : query.data && !query.data.shipment ? `/shipping?${new URLSearchParams({ orders: query.data.order_ids.join(",") })}` : "/shipping";
    return <div className="mx-auto max-w-5xl space-y-6"><Link to={queueLink} className="text-sm underline">{params.get("from") === "history" ? "Back to shipment history" : "Back to order selection"}</Link>
        <h1 className="text-2xl font-semibold">Pack & ship {query.data && query.data.orders.length > 1 ? `${query.data.orders.length} orders` : query.data?.order_number ?? "order"}</h1>
        {query.isPending ? <p>Loading shipment…</p> : query.isError ? <p role="alert">Could not load this shipment. <Button onClick={() => void query.refetch()}>Retry</Button></p> :
            <PackingEditor key={`${orders}-${contact}-${query.data.shipment?.revision ?? 0}-${query.data.shipment?.status ?? "new"}`} data={query.data} orderId={orderId} refresh={() => { void client.invalidateQueries({ queryKey: ["shipping-workspace", orderId] }); void client.invalidateQueries({ queryKey: ["shipping-queue"] }); void client.invalidateQueries({ queryKey: ["shipping-history"] }); }} />}
    </div>;
}
