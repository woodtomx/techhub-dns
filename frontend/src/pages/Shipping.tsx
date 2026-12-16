import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { ordersApi } from "../api/orders";
import { useAuth } from "../contexts/AuthContext";
import { shippingApi } from "../api/shipping";
import type { ShippingQueueOrder } from "../api/shipping";
import { Button } from "../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { ShippingListAction } from "../components/shipping/ShippingListAction";
import { ShipmentHistory } from "../components/shipping/ShipmentHistory";
import { ClearPackingPlanDialog } from "../components/shipping/ClearPackingPlanDialog";
import { OriginalOrderDeliveryDetails } from "../components/shipping/OriginalOrderDeliveryDetails";
import { shippingStatusLabel } from "../components/shipping/shippingStatus";
import { invalidateOrderQueries } from "../queries/orders";
import { ShippingWorkflowStatus } from "../types/order";
import { extractApiErrorMessage } from "../utils/apiErrors";

const selectable = (order: ShippingQueueOrder) => !order.shipment_id && order.products.some(product => product.quantity > 0);
const sameLocation = (first: ShippingQueueOrder, order: ShippingQueueOrder) =>
    first.id === order.id || (!!first.packing_location && first.packing_location === order.packing_location);

export default function Shipping() {
    const { isAdmin } = useAuth();
    const [override, setOverride] = useState(false);
    const allowMixed = isAdmin && override;
    const navigate = useNavigate();
    const client = useQueryClient();
    const [params, setParams] = useSearchParams();
    const tab = params.get("tab") === "history" ? "history" : "ready";
    const [planToClear, setPlanToClear] = useState<ShippingQueueOrder | null>(null);
    const [search, setSearch] = useState(params.get("search") ?? "");
    const [selected, setSelected] = useState<string[]>(() => [...new Set((params.get("orders") ?? "").split(",").filter(Boolean))].slice(0, 50));
    const [showRemoved, setShowRemoved] = useState(false);
    const removed = isAdmin && showRemoved;
    const query = useQuery({ queryKey: ["shipping-queue", removed], queryFn: () => shippingApi.queue(removed), refetchInterval: 10000, enabled: tab === "ready" });
    const orders = query.data?.orders ?? [];
    const available = removed ? [] : orders.filter(selectable);
    const byId = new Map(available.map(order => [order.id, order]));
    const requested = selected.map(id => byId.get(id)).filter((order): order is ShippingQueueOrder => !!order);
    const first = requested[0];
    const compatible = (order: ShippingQueueOrder) => allowMixed || !first || sameLocation(first, order);
    const selectedOrders = requested.filter(compatible);
    const selectedIds = selectedOrders.map(order => order.id);
    const mixed = selectedOrders.some(order => !sameLocation(first, order));
    const visible = orders.filter(order => order.order_number.toLowerCase().includes(search.trim().toLowerCase()));
    const visibleAvailable = visible.filter(order => selectable(order) && compatible(order));
    const chooseFirst = !first && !allowMixed && visibleAvailable.some(order => !sameLocation(visibleAvailable[0], order));
    const allShownSelected = visibleAvailable.length > 0 && visibleAvailable.every(order => selectedIds.includes(order.id));
    useEffect(() => {
        // Reservations, a changed address or a restored URL can invalidate a selection.
        if (query.data && selectedIds.length !== selected.length) setSelected(selectedIds);
    }, [query.data, selectedIds, selected.length]);
    const [batch, setBatch] = useState<ShippingQueueOrder[]>([]);
    const fedexHandoff = useMutation({
        mutationFn: (members: ShippingQueueOrder[]) => {
            const first = members[0];
            return shippingApi.handoff(first.id, first.shipment_id!, first.shipment_revision!, members.map(row => row.id));
        },
        onSuccess: shipment => {
            if (shipment.inflow_orders?.length && shipment.inflow_orders.every(row => row.status === "synced")) {
                toast.success("Marked shipped and confirmed tracking in inFlow");
            } else {
                toast.error("Handoff recorded. Open Shipment history to review the inFlow update.");
                navigate(`/shipping/orders/${shipment.order_ids[0]}`);
            }
        },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Check Shipment history and inFlow before trying again.")),
        onSettled: async (_data, _error, members) => {
            setBatch([]);
            client.removeQueries({ queryKey: ["shipping-workspace"] });
            await Promise.all([client.invalidateQueries({ queryKey: ["shipping-queue"] }),
                client.invalidateQueries({ queryKey: ["shipping-history"] }),
                ...members.map(row => invalidateOrderQueries(client, row.id))]);
        },
    });
    const handoff = useMutation({
        mutationFn: (orderId: string) => ordersApi.updateShippingWorkflow(orderId, { status: ShippingWorkflowStatus.SHIPPED }),
        onSuccess: async (_data, orderId) => {
            await Promise.all([client.invalidateQueries({ queryKey: ["shipping-queue"] }), invalidateOrderQueries(client, orderId)]);
            toast.success("Carrier handoff recorded");
        },
        onError: (error: unknown) => toast.error(extractApiErrorMessage(error, "Could not update shipping status")),
    });
    const planCleared = async (orderIds: string[]) => {
        client.removeQueries({ queryKey: ["shipping-workspace"] });
        await Promise.all([client.invalidateQueries({ queryKey: ["shipping-queue"] }), client.invalidateQueries({ queryKey: ["shipping-history"] })]);
        setOverride(false);
        setSelected(current => [...new Set([...orderIds, ...current])].slice(0, 50));
        setSearch("");
        setParams(current => { const next = new URLSearchParams(current); next.delete("search"); return next; }, { replace: true });
    };
    const toggleShown = () => {
        const shown = new Set(visibleAvailable.map(order => order.id));
        setSelected(current => allShownSelected ? current.filter(id => !shown.has(id)) : [...new Set([...selectedIds, ...shown])].slice(0, 50));
    };
    const pack = () => {
        if (!selectedIds.length) return;
        const params = new URLSearchParams({ orders: selectedIds.join(",") });
        const queueParams = new URLSearchParams(params);
        if (search) queueParams.set("search", search);
        navigate(`/shipping?${queueParams}`, { replace: true });
        navigate(`/shipping/orders/${selectedIds[0]}?${params}`, { state: { locationOverride: mixed && allowMixed } });
    };
    return <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6">
        <div className="space-y-2"><h1 className="text-2xl font-semibold">Shipment Queue</h1>
            <div className="flex flex-wrap gap-2"><Button variant="outline" onClick={() => navigate("/shipping/products")}>Product shipping weights</Button><Button variant="outline" onClick={() => navigate("/shipping/contacts")}>Manage address book</Button></div>
        </div>
        <Tabs value={tab} onValueChange={value => setParams(current => { const next = new URLSearchParams(current); if (value === "history") next.set("tab", "history"); else next.delete("tab"); return next; }, { replace: true })}>
            <Dialog open={batch.length > 0} onOpenChange={open => { if (!open && !fedexHandoff.isPending) setBatch([]); }}>
                <DialogContent>
                    <DialogHeader><DialogTitle>Mark shipment as shipped?</DialogTitle></DialogHeader>
                    <DialogDescription>
                        {batch[0]?.shipment_environment === "sandbox"
                            ? "FedEx sandbox. This writes tracking to the connected inFlow account and can fulfill the orders below. Confirm only if every order is safe to fulfill."
                            : "Confirm that FedEx received every box. TechHub will mark these orders Delivered and send tracking to inFlow."}
                    </DialogDescription>
                    <p className="max-h-40 overflow-auto font-medium">{batch.map(row => row.order_number).join(" · ")}</p>
                    <DialogFooter>
                        <Button variant="outline" disabled={fedexHandoff.isPending} onClick={() => setBatch([])}>Back</Button>
                        <Button disabled={!batch.length || fedexHandoff.isPending} onClick={() => fedexHandoff.mutate(batch)}>
                            {fedexHandoff.isPending ? "Recording handoff…" : "Confirm handoff"}
                        </Button>
                    </DialogFooter>
                </DialogContent>
            </Dialog>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <TabsList aria-label="Shipping views"><TabsTrigger value="ready">Ready orders</TabsTrigger><TabsTrigger value="history">Shipment history</TabsTrigger></TabsList>
                {isAdmin && tab === "ready" && <Button variant="outline" onClick={() => { setShowRemoved(!removed); setSearch(""); }}>
                    {removed ? "Back to ready orders" : "Show removed"}
                </Button>}
            </div>
            <TabsContent value="history"><ShipmentHistory isAdmin={isAdmin} /></TabsContent>
            <TabsContent value="ready" className="space-y-6">
        {query.isPending && <p>Loading shipping queue…</p>}
        {query.isError && <p role="alert">Could not load the shipping queue. <Button onClick={() => void query.refetch()}>Retry</Button></p>}
        {query.data && removed && <section className="rounded-xl border border-border bg-card p-5 space-y-4">
            <h2 className="text-lg font-semibold">Removed orders ({orders.length})</h2>
            <Input aria-label="Search removed orders" placeholder="Find an order number…" className="max-w-sm"
                value={search} onChange={e => setSearch(e.target.value)} />
            {!visible.length && <p>{search ? "No matching orders." : "No removed orders."}</p>}
            {visible.map(order => <div key={order.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border p-4">
                <span><strong>{order.order_number}</strong> · {order.city || order.recipient_name || "Location unknown"}</span>
                <ShippingListAction view="ready" row={order} removed />
            </div>)}
        </section>}
        {query.data && !removed && <>
            <section className="rounded-xl border border-border bg-card p-5 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold">Select orders ({orders.length})</h2>
                    <span className="text-sm text-muted-foreground">{selectedIds.length} / 50 selected</span></div>
                <div className="flex flex-wrap items-center gap-3"><Input aria-label="Search order number" placeholder="Find an order number…" className="max-w-sm" value={search} onChange={e => setSearch(e.target.value)} />
                    <Button variant="outline" disabled={chooseFirst || !visibleAvailable.length} onClick={toggleShown}>{allShownSelected ? "Clear shown orders" : "Select shown orders"}</Button>
                    <Button variant="outline" disabled={!selectedIds.length} onClick={() => { setSelected([]); setOverride(false); }}>Clear selection</Button></div>
                {isAdmin && <label className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={allowMixed} onChange={e => setOverride(e.target.checked)} />
                    Allow different locations (admin only)
                </label>}
                {chooseFirst && <p className="text-sm text-muted-foreground">Select one order to match its location.</p>}
                {allowMixed && <p role="status" className="text-sm font-medium">Location override on. Verify the shared address.</p>}
                {first && !allowMixed && available.some(order => !compatible(order)) &&
                    <p role="status" className="text-sm text-muted-foreground">{first.packing_location
                        ? `Only orders matching ${first.order_number}’s delivery location can be added.`
                        : "This order has no confirmed location. Pack it separately or ask an admin."}</p>}
                {!orders.length && <p className="text-sm text-muted-foreground">No QA-ready orders are waiting for shipping.</p>}
                {!!orders.length && !visible.length && <p className="text-sm text-muted-foreground">No order numbers match your search.</p>}
                {visible.map(order => <div key={order.id} className="rounded-lg border border-border p-4 space-y-3">
                    <label className="flex items-start gap-3"><input className="mt-1" type="checkbox" aria-label={`Select ${order.order_number}`} checked={selectedIds.includes(order.id)} disabled={!selectable(order) || !compatible(order) || (selectedIds.length >= 50 && !selectedIds.includes(order.id))} onChange={e => setSelected(e.target.checked ? [...selectedIds, order.id] : selectedIds.filter(id => id !== order.id))} />
                        <span><strong>{order.order_number}</strong><span className="ml-2 text-sm text-muted-foreground">{order.recipient_name || "Recipient not listed"}{order.city && !order.delivery_details ? ` · ${order.city}` : ""}</span>
                            <span className="mt-1 block text-sm">{order.products.map(product => `${product.quantity} × ${product.name}`).join(" · ") || "No unshipped physical products"}</span>
                            {selectable(order) && !compatible(order) && <span className="mt-1 block text-xs text-muted-foreground">{order.packing_location ? "Different delivery location" : "Location unknown"}</span>}
                            {order.shipment_id && <span className="mt-1 block text-xs text-muted-foreground">{["draft", "rejected"].includes(order.shipment_status ?? "") ? "Saved packing plan" : shippingStatusLabel(order.shipment_status ?? "")}</span>}</span></label>
                    {order.delivery_details && <OriginalOrderDeliveryDetails orders={[order]} compact />}
                    <div className="flex flex-wrap items-center gap-2">{!order.delivery_details && <Link className="text-sm underline" to={`/orders/${order.id}`}>Order details</Link>}
                        {order.shipment_id && <Button size="sm" variant="outline" onClick={() => navigate(`/shipping/orders/${order.shipment_order_id ?? order.id}`)}>{["draft", "rejected"].includes(order.shipment_status ?? "") ? "Continue packing" : `Open shipment · ${shippingStatusLabel(order.shipment_status ?? "")}`}</Button>}
                        {order.shipment_id && ["draft", "rejected"].includes(order.shipment_status ?? "") && <Button size="sm" variant="outline" aria-label={`Clear packing plan for ${order.order_number}`} onClick={() => setPlanToClear(order)}>Clear packing plan</Button>}
                        {!order.shipment_id ?
                            <Button size="sm" variant="outline" disabled={handoff.isPending} onClick={() => handoff.mutate(order.id)}>Mark Shipped</Button>
                            : order.shipment_status === "created" && order.can_handoff &&
                            ((order.shipment_size ?? 1) > orders.filter(row => row.shipment_id === order.shipment_id).length
                                ? <span className="text-sm">Restore all orders in this shipment before handoff.</span>
                                : <Button size="sm" variant="outline" disabled={fedexHandoff.isPending}
                                    onClick={() => setBatch(orders.filter(row => row.shipment_id === order.shipment_id))}>Mark Shipped</Button>)}
                        {isAdmin && <ShippingListAction view="ready" row={order} removed={false}
                            onChanged={() => setSelected(current => current.filter(id => id !== order.id))} />}
                    </div>
                </div>)}
            </section>
            <section className="sticky bottom-0 rounded-xl border border-border bg-background p-5 shadow-sm space-y-3">
                <div className="flex flex-wrap items-center justify-end gap-3">
                    {!!selectedIds.length && <p className="mr-auto break-words text-sm">{selectedOrders.map(order => order.order_number).join(" · ")}</p>}
                    <Button disabled={!selectedIds.length} onClick={pack}>{selectedIds.length ? `Pack ${selectedIds.length} order${selectedIds.length === 1 ? "" : "s together"}` : "Pack selected orders"}</Button></div>
            </section>
        </>}
            </TabsContent>
        </Tabs>
        {planToClear && <ClearPackingPlanDialog order={planToClear} onClose={() => setPlanToClear(null)} onCleared={planCleared} />}
    </div>;
}
