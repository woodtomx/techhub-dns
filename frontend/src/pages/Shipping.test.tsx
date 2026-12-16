import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { shippingApi } from "../api/shipping";
import type { ShippingQueue, ShippingQueueOrder, ShippingWorkspace } from "../api/shipping";
import Shipping from "./Shipping";

const auth = vi.hoisted(() => ({ isAdmin: false }));
vi.mock("../contexts/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../api/shipping", () => ({ shippingApi: { queue: vi.fn(), changeList: vi.fn(), handoff: vi.fn(), workspace: vi.fn(), releasePacking: vi.fn() } }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
const row = (id: string, number: string, city: string): ShippingQueueOrder => ({
    id, order_number: number, city, packing_location: city.toLowerCase() || null, recipient_name: "Example Requester",
    products: [{ product_id: "laptop", name: "Laptop", quantity: 1 }],
    shipment_id: null, shipment_order_id: null, shipment_status: null, shipping_workflow_status: "work_area",
});
const first = row("order-1", "TH000178", "Houston");
const second = row("order-2", "TH000196-P", "Galveston");
const reserved = { ...row("reserved", "TH-RESERVED", "Dallas"), shipment_id: "saved-shipment", shipment_order_id: "reserved", shipment_status: "draft" };
const empty = { ...row("empty", "TH-EMPTY", ""), products: [] };
const clients: QueryClient[] = [];
function Destination() {
    const location = useLocation();
    const navigate = useNavigate();
    return <><output aria-label="Prepared order batch">{location.pathname}{location.search}</output>
        {location.state?.locationOverride && <span>Override requested</span>}<button onClick={() => navigate(-1)}>Browser back</button></>;
}
function openQueue(initial = "/shipping") {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    clients.push(client);
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[initial]}><Routes>
        <Route path="/shipping" element={<Shipping />} /><Route path="/shipping/orders/:id" element={<Destination />} />
    </Routes></MemoryRouter></QueryClientProvider>);
    const user = userEvent.setup();
    return { client, click: (...args: Parameters<typeof user.click>) => act(async () => { await user.click(...args); }),
        type: (...args: Parameters<typeof user.type>) => act(async () => { await user.type(...args); }),
        clear: (...args: Parameters<typeof user.clear>) => act(async () => { await user.clear(...args); }) };
}
beforeEach(() => {
    vi.resetAllMocks();
    auth.isAdmin = false;
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [first, second, reserved, empty] });
});
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); });

describe("Order-first shipping queue", () => {
    it("shows orders directly without destination matching and prevents selecting reserved or empty orders", async () => {
        openQueue();
        expect(await screen.findByLabelText("Select TH000178")).toBeEnabled();
        expect(screen.getByLabelText("Select TH000196-P")).toBeEnabled();
        expect(screen.queryByLabelText("Destination city")).not.toBeInTheDocument();
        expect(screen.queryByText("API key")).not.toBeInTheDocument();
        expect(screen.queryByText(/Address needs review/)).not.toBeInTheDocument();
        expect(screen.getByLabelText("Select TH-RESERVED")).toBeDisabled();
        expect(screen.queryByText("Saved packing plan")).toBeNull();
        expect(screen.getByLabelText("Select TH-EMPTY")).toBeDisabled();
    });

    it("blocks Houston while either Galveston order is selected, including bulk selection", async () => {
        vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [second, first, row("third", "TH201-P", "galveston")] });
        const user = openQueue();
        await screen.findByLabelText("Select TH000178");
        expect(screen.queryByLabelText(/Allow different locations/)).not.toBeInTheDocument();
        const bulk = screen.getByRole("button", { name: "Select shown orders" });
        expect(bulk).toBeDisabled();
        await user.click(screen.getByLabelText("Select TH000196-P"));
        expect(screen.getByLabelText("Select TH000178")).toBeDisabled();
        await user.click(bulk);
        expect(screen.getByLabelText("Select TH201-P")).toBeChecked();
        expect(screen.getByLabelText("Select TH000178")).not.toBeChecked();
        await user.click(screen.getByRole("button", { name: "Clear selection" }));
        expect(screen.getByLabelText("Select TH000178")).toBeEnabled();
    });

    it("filters a restored mixed selection and keeps different Dallas sites apart", async () => {
        vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [
            { ...first, city: "Dallas", packing_location: "dallas 3300" },
            { ...second, city: "Dallas", packing_location: "dallas 3302" },
        ] });
        openQueue("/shipping?orders=order-2,order-1");
        expect(await screen.findByLabelText("Select TH000196-P")).toBeChecked();
        expect(screen.getByLabelText("Select TH000178")).toBeDisabled();
        expect(screen.getByRole("button", { name: "Pack 1 order" })).toBeEnabled();
    });

    it("lets an admin explicitly override locations for this batch only", async () => {
        auth.isAdmin = true;
        const user = openQueue();
        await user.click(await screen.findByLabelText("Select TH000178"));
        expect(screen.getByLabelText("Select TH000196-P")).toBeDisabled();
        const override = screen.getByLabelText(/Allow different locations/);
        await user.click(override);
        await user.click(screen.getByLabelText("Select TH000196-P"));
        await user.click(override);
        expect(screen.getByLabelText("Select TH000196-P")).not.toBeChecked();
        await user.click(override);
        await user.click(screen.getByLabelText("Select TH000196-P"));
        await user.click(screen.getByRole("button", { name: "Pack 2 orders together" }));
        expect(screen.getByText("Override requested")).toBeInTheDocument();
        const url = new URL(screen.getByLabelText("Prepared order batch").textContent!, "http://example.test");
        expect(url.pathname).toBe("/shipping/orders/order-1");
        expect(url.searchParams.get("orders")).toBe("order-1,order-2");
        expect(url.searchParams.has("contact")).toBe(false);
    });

    it("keeps selected orders while searching and selects only the shown orders", async () => {
        vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [row(first.id, first.order_number, "Galveston"), second] });
        const user = openQueue(); await screen.findByLabelText("Select TH000178");
        await user.type(screen.getByLabelText("Search order number"), "196");
        await user.click(screen.getByRole("button", { name: "Select shown orders" }));
        await user.clear(screen.getByLabelText("Search order number"));
        expect(screen.getByLabelText("Select TH000196-P")).toBeChecked();
        expect(screen.getByLabelText("Select TH000178")).not.toBeChecked();
        await user.click(screen.getByLabelText("Select TH000178"));
        await user.type(screen.getByLabelText("Search order number"), "178");
        expect(screen.getByRole("button", { name: "Pack 2 orders together" })).toBeEnabled();
    });

    it("drops a selection if another user reserves that order", async () => {
        const user = openQueue(); await user.click(await screen.findByLabelText("Select TH000178"));
        const next: ShippingQueue = { orders: [{ ...first, shipment_id: "other-shipment", shipment_order_id: first.id, shipment_status: "draft" }, second] };
        await act(async () => { user.client.setQueryData(["shipping-queue", false], next); });
        await waitFor(() => expect(screen.getByLabelText("Select TH000178")).not.toBeChecked());
        expect(screen.getByLabelText("Select TH000178")).toBeDisabled();
        expect(screen.getByRole("button", { name: "Pack selected orders" })).toBeDisabled();
    });

    it("limits a bulk selection to fifty orders", async () => {
        vi.mocked(shippingApi.queue).mockResolvedValue({ orders: Array.from({ length: 51 }, (_, i) => row(`id-${i}`, `TH-${i}`, "Dallas")) });
        const user = openQueue(); await screen.findByLabelText("Select TH-50");
        await user.click(screen.getByRole("button", { name: "Select shown orders" }));
        expect(screen.getByRole("button", { name: "Pack 50 orders together" })).toBeEnabled();
        expect(screen.getByLabelText("Select TH-50")).toBeDisabled();
        expect(screen.getAllByRole("checkbox").filter(input => (input as HTMLInputElement).checked)).toHaveLength(50);
    });

    it("allows retrying a failed queue load", async () => {
        vi.mocked(shippingApi.queue).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ orders: [first] });
        const user = openQueue(); await user.click(await screen.findByRole("button", { name: "Retry" }));
        await waitFor(() => expect(screen.getByLabelText("Select TH000178")).toBeEnabled());
    });
});


it("restores unsaved batch selection after browser Back and permits changing orders", async () => {
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [row(first.id, first.order_number, "Galveston"), second] });
    const user = openQueue();
    await user.click(await screen.findByLabelText("Select TH000178"));
    await user.click(screen.getByLabelText("Select TH000196-P"));
    await user.click(screen.getByRole("button", { name: "Pack 2 orders together" }));
    await user.click(screen.getByRole("button", { name: "Browser back" }));
    expect(await screen.findByLabelText("Select TH000178")).toBeChecked();
    expect(screen.getByLabelText("Select TH000196-P")).toBeChecked();
    await user.click(screen.getByLabelText("Select TH000178"));
    expect(screen.getByLabelText("Select TH000178")).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Pack 1 order" })).toBeEnabled();
});

it("restores same-location released orders from the return URL", async () => {
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [row(first.id, first.order_number, "Galveston"), second] });
    openQueue("/shipping?orders=order-1,order-2");
    expect(await screen.findByLabelText("Select TH000178")).toBeChecked();
    expect(screen.getByLabelText("Select TH000196-P")).toBeChecked();
});


const planWorkspace: ShippingWorkspace = {
    order_ids: ["reserved", "follower"], orders: [{ id: "reserved", order_number: "TH-RESERVED" }, { id: "follower", order_number: "TH-FOLLOWER" }],
    contact_id: "contact", order_number: "TH-RESERVED", order_status: "shipping", shipping_workflow_status: "work_area", eligible: true,
    items: [], recipient: { name: "Example", company: "", phone: "9795550100", address1: "100 Example St", address2: "", city: "Dallas", state: "TX", postal_code: "75001", country: "US", residential: false },
    config: { configured: true, environment: "sandbox", missing: [] },
    shipment: { id: "saved-shipment", order_ids: ["reserved", "follower"], revision: 7, status: "draft", environment: "sandbox",
        draft: { recipient: { name: "Example", company: "", phone: "9795550100", address1: "100 Example St", address2: "", city: "Dallas", state: "TX", postal_code: "75001", country: "US", residential: false }, service_type: "FEDEX_GROUND", boxes: [] },
        packages: [], master_tracking_number: null, last_error: null },
};
const follower: ShippingQueueOrder = { ...row("follower", "TH-FOLLOWER", "Dallas"), shipment_id: "saved-shipment", shipment_order_id: "reserved", shipment_status: "draft" };

it("opens the entire packing plan from a member on the selection screen and cancels without changes", async () => {
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [reserved, follower] });
    vi.mocked(shippingApi.workspace).mockResolvedValue(planWorkspace);
    const user = openQueue();
    await user.click(await screen.findByRole("button", { name: "Clear packing plan for TH-FOLLOWER" }));
    expect(await screen.findByText("2 orders in this plan")).toBeInTheDocument();
    expect(shippingApi.workspace).toHaveBeenCalledWith("reserved");
    await user.click(screen.getByRole("button", { name: "Keep packing plan" }));
    expect(shippingApi.releasePacking).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Select TH-RESERVED")).toBeDisabled();
});

it("clears a plan and reselects its members without mixing in a different location", async () => {
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [first, reserved, follower] });
    vi.mocked(shippingApi.workspace).mockResolvedValue(planWorkspace);
    vi.mocked(shippingApi.releasePacking).mockImplementation(async () => {
        vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [first, row("reserved", "TH-RESERVED", "Dallas"), row("follower", "TH-FOLLOWER", "Dallas")] });
        return { order_ids: ["reserved", "follower"] };
    });
    const user = openQueue(); await user.click(await screen.findByLabelText("Select TH000178"));
    await user.click(screen.getByRole("button", { name: "Clear packing plan for TH-RESERVED" }));
    await screen.findByText("2 orders in this plan");
    await user.click(screen.getByRole("button", { name: "Clear packing plan", exact: true }));
    await waitFor(() => expect(shippingApi.releasePacking).toHaveBeenCalledWith("reserved", "saved-shipment", 7));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    for (const number of ["TH-RESERVED", "TH-FOLLOWER"]) {
        expect(screen.getByLabelText(`Select ${number}`)).toBeEnabled();
        expect(screen.getByLabelText(`Select ${number}`)).toBeChecked();
    }
    expect(screen.getByLabelText("Select TH000178")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Pack 2 orders together" })).toBeEnabled();
});

it("refuses clearing if the reviewed plan changed or creation started", async () => {
    vi.mocked(shippingApi.workspace).mockResolvedValue({ ...planWorkspace, shipment: { ...planWorkspace.shipment!, status: "creating" } });
    const user = openQueue(); await user.click(await screen.findByRole("button", { name: "Clear packing plan for TH-RESERVED" }));
    await screen.findByText(/This plan changed or shipment creation has started/);
    expect(screen.getByRole("button", { name: "Clear packing plan", exact: true })).toBeDisabled();
    expect(shippingApi.releasePacking).not.toHaveBeenCalled();
});

it("requires reviewing again after a stale release fails", async () => {
    vi.mocked(shippingApi.workspace).mockResolvedValue(planWorkspace);
    vi.mocked(shippingApi.releasePacking).mockRejectedValue(new Error("Packing changed"));
    const user = openQueue(); await user.click(await screen.findByRole("button", { name: "Clear packing plan for TH-RESERVED" }));
    await screen.findByText("2 orders in this plan");
    vi.mocked(shippingApi.workspace).mockResolvedValue({ ...planWorkspace, shipment: { ...planWorkspace.shipment!, id: "replacement" } });
    await user.click(screen.getByRole("button", { name: "Clear packing plan", exact: true }));
    await screen.findByText(/This plan changed or shipment creation has started/);
    expect(screen.getByLabelText("Select TH-RESERVED")).toBeDisabled();
    expect(shippingApi.releasePacking).toHaveBeenCalledTimes(1);
});

it("allows retrying a failed plan inspection", async () => {
    vi.mocked(shippingApi.workspace).mockRejectedValueOnce(new Error("offline")).mockResolvedValue(planWorkspace);
    const user = openQueue(); await user.click(await screen.findByRole("button", { name: "Clear packing plan for TH-RESERVED" }));
    await user.click(await screen.findByRole("button", { name: "Retry plan" }));
    await screen.findByText("2 orders in this plan");
    expect(screen.getByRole("button", { name: "Clear packing plan", exact: true })).toBeEnabled();
});

it("does not offer plan clearing for created or uncertain shipments", async () => {
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [
        { ...reserved, shipment_status: "created" }, { ...follower, shipment_status: "needs_review" },
    ] });
    openQueue(); await screen.findByLabelText("Select TH-RESERVED");
    expect(screen.queryByRole("button", { name: /Clear packing plan/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/draft/i)).not.toBeInTheDocument();
});

it.each(["sandbox", "production"])("confirms one %s handoff for all members without a sync step", async environment => {
    const members = [first, second].map(order => ({ ...order, shipment_id: "labelled", shipment_status: "created",
        shipment_environment: environment, can_handoff: true, shipment_revision: 3 }));
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: members });
    vi.mocked(shippingApi.handoff).mockResolvedValue({ order_ids: ["order-1", "order-2"],
        inflow_orders: [{ status: "synced" }] } as Awaited<ReturnType<typeof shippingApi.handoff>>);
    const user = openQueue();
    await user.click((await screen.findAllByRole("button", { name: "Mark Shipped" }))[1]);
    expect(screen.getByText("TH000178 · TH000196-P")).toBeInTheDocument();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("FedEx received every box");
    expect(dialog).toHaveTextContent("send tracking to inFlow");
    expect(dialog).not.toHaveTextContent(/sandbox|\btest\b|invalid for shipping/i);
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(shippingApi.handoff).not.toHaveBeenCalled();
    await user.click(screen.getAllByRole("button", { name: "Mark Shipped" })[0]);
    expect(shippingApi.handoff).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm handoff" }));
    expect(shippingApi.handoff).toHaveBeenCalledWith("order-1", "labelled", 3, ["order-1", "order-2"]);
    expect(shippingApi.handoff).toHaveBeenCalledTimes(1);
});

it("keeps list removal and removed orders out of the staff view", async () => {
    openQueue();
    await screen.findByLabelText("Select TH-EMPTY");
    expect(screen.queryByRole("button", { name: /Remove from queue|Show removed/ })).toBeNull();
});

it("lets admins remove and restore a partial with labels and no remaining products", async () => {
    auth.isAdmin = true;
    const order = { ...reserved, order_number: "TH200-P", products: [], shipment_status: "created", shipment_revision: 3 };
    let removed = false;
    vi.mocked(shippingApi.queue).mockImplementation(async show => ({ orders: removed === show ? [order] : [] }));
    vi.mocked(shippingApi.changeList).mockImplementation(async (_id, change) => { removed = change.removed; });
    const user = openQueue();
    const remove = await screen.findByRole("button", { name: "Remove from queue for TH200-P" });
    await user.click(remove);
    expect(screen.getByRole("dialog")).toHaveTextContent("TH200-P");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(shippingApi.changeList).not.toHaveBeenCalled();
    await user.click(remove);
    await user.click(screen.getByRole("button", { name: "Remove from queue" }));
    expect(shippingApi.changeList).toHaveBeenCalledWith("reserved", { view: "ready", removed: true,
        shipment_id: "saved-shipment", expected_revision: 3, expected_status: "created" });
    await screen.findByText(/No QA-ready orders/);
    await user.click(screen.getByRole("button", { name: "Show removed" }));
    await user.click(await screen.findByRole("button", { name: "Restore for TH200-P" }));
    await user.click(screen.getByRole("button", { name: "Restore" }));
    await screen.findByText("No removed orders.");
    await user.click(screen.getByRole("button", { name: "Back to ready orders" }));
    expect(await screen.findByLabelText("Select TH200-P")).toBeDisabled();
    expect(shippingApi.handoff).not.toHaveBeenCalled();
    expect(shippingApi.releasePacking).not.toHaveBeenCalled();
});

it("does not offer a partial handoff when a batch member is missing", async () => {
    vi.mocked(shippingApi.queue).mockResolvedValue({ orders: [{ ...reserved, shipment_size: 2, can_handoff: true, shipment_status: "created", shipment_environment: "production" }] });
    openQueue();
    await screen.findByText(/Restore all orders/);
    expect(screen.queryByRole("button", { name: "Mark Shipped" })).toBeNull();
});
