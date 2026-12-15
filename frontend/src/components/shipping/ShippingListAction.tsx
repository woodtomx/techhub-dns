import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { shippingApi } from "../../api/shipping";
import type { ShipmentHistoryRow, ShippingListChange, ShippingQueueOrder } from "../../api/shipping";
import { extractApiErrorMessage } from "../../utils/apiErrors";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../ui/dialog";

type Props = {
    removed: boolean;
    onChanged?: () => void;
} & ({ view: "ready"; row: ShippingQueueOrder } | { view: "history"; row: ShipmentHistoryRow });

export function ShippingListAction(props: Props) {
    const client = useQueryClient();
    const [confirmation, setConfirmation] = useState<{ name: string; change: ShippingListChange } | null>(null);
    const { view, row, removed, onChanged } = props;
    const ready = view === "ready";
    const name = ready ? row.order_number : row.orders.map(order => order.order_number).join(" · ");
    const list = ready ? "Ready orders" : "Shipment history";
    const label = removed ? "Restore" : ready ? "Remove from queue" : "Remove from history";
    const mutation = useMutation({
        mutationFn: (change: ShippingListChange) => shippingApi.changeList(row.id, change),
        onSuccess: () => {
            setConfirmation(null);
            onChanged?.();
            toast.success(removed ? `Restored to ${list}` : `Removed from ${list}`);
        },
        onError: (error: unknown) => {
            setConfirmation(null);
            toast.error(extractApiErrorMessage(error, "Could not update Shipping. Refresh and try again."));
        },
        onSettled: () => client.invalidateQueries({ queryKey: [ready ? "shipping-queue" : "shipping-history"] }),
    });
    // Keep the revision the admin saw even if the list refreshes during confirmation.
    const review = () => setConfirmation({ name, change: {
        view, removed: !removed,
        shipment_id: ready ? row.shipment_id : row.id,
        expected_revision: ready ? row.shipment_revision ?? null : row.revision,
        expected_status: ready ? row.shipment_status : row.status,
    } });

    return <>
        <Button size="sm" variant="outline" className={removed ? "" : "text-red-700"} disabled={mutation.isPending}
            aria-label={`${label} for ${name}`} onClick={review}>{label}</Button>
        {confirmation && <Dialog open onOpenChange={open => { if (!open && !mutation.isPending) setConfirmation(null); }}>
            <DialogContent>
                <DialogHeader><DialogTitle>{removed ? `Restore to ${list}?` : `Remove from ${list}?`}</DialogTitle></DialogHeader>
                <p className="max-h-36 overflow-auto font-medium">{confirmation.name}</p>
                <DialogDescription>
                    {removed ? "This entry will appear in the list again." : ready
                        ? "This hides only this order from Ready orders. Shipment history stays available."
                        : "This hides the entire shipment from history, including all orders listed above. The Ready orders list stays unchanged."}
                    {" "}This does not change the original order, cancel labels or update inFlow.
                    {!removed && " An admin can restore it from Show removed."}
                </DialogDescription>
                <DialogFooter>
                    <Button variant="outline" disabled={mutation.isPending} onClick={() => setConfirmation(null)}>Cancel</Button>
                    <Button disabled={mutation.isPending} onClick={() => mutation.mutate(confirmation.change)}>
                        {mutation.isPending ? "Saving…" : label}
                    </Button>
                </DialogFooter>
            </DialogContent>
        </Dialog>}
    </>;
}
