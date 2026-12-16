import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { shippingApi } from "../api/shipping";
import type { Recipient, ShippingContact, ShippingWorkspace as Workspace } from "../api/shipping";
import ShippingWorkspace from "./ShippingWorkspace";

const auth = vi.hoisted(() => ({ isAdmin: false }));
vi.mock("../contexts/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../api/shipping", () => ({ shippingApi: { workspace: vi.fn(), contacts: vi.fn(), save: vi.fn(), releasePacking: vi.fn(), reopen: vi.fn(), download: vi.fn(), retryInflow: vi.fn(), create: vi.fn(), print: vi.fn() } }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const destination: Recipient = { name: "Saved Galveston Receiver", company: "Example Office", phone: "4095550100",
    address1: "100 Example Dock", address2: "", city: "Galveston", state: "TX", postal_code: "77550", country: "US", residential: false };
const contact: ShippingContact = { id: "galveston-contact", label: "Galveston office", recipient: destination };
const workspace: Workspace = {
    order_ids: ["order-1"], orders: [{ id: "order-1", order_number: "TH-EXAMPLE" }], contact_id: null,
    order_number: "TH-EXAMPLE", order_status: "shipping", shipping_workflow_status: "work_area", eligible: true,
    items: [{ order_id: "order-1", order_number: "TH-EXAMPLE", product_id: "laptop", name: "Laptop", sku: "LT", quantity: 1, weight_lb: 3 }],
    shipment: null, recipient: { ...destination, name: "Different Order Requester", company: "", phone: "", address1: "", city: "Houston", postal_code: "" },
    config: { configured: true, environment: "sandbox", missing: [] },
};
const clients: QueryClient[] = [];
function actions() {
    const user = userEvent.setup();
    return {
        click: (...args: Parameters<typeof user.click>) => act(async () => { await user.click(...args); }),
        selectOptions: (...args: Parameters<typeof user.selectOptions>) => act(async () => { await user.selectOptions(...args); }),
        type: (...args: Parameters<typeof user.type>) => act(async () => { await user.type(...args); }),
    };
}
function QueueDestination() {
    const location = useLocation();
    return <output aria-label="Return to queue">{location.pathname}{location.search}</output>;
}
function openWorkspace() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } });
    clients.push(client);
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/shipping/orders/order-1"]}>
        <Routes><Route path="/shipping/orders/:orderId" element={<ShippingWorkspace />} /><Route path="/shipping" element={<QueueDestination />} /></Routes>
    </MemoryRouter></QueryClientProvider>);
    return actions();
}
async function picker() {
    await screen.findByRole("option", { name: /Galveston office/ });
    return screen.getByLabelText("Ship to saved FedEx contact", { exact: true });
}
async function pack(user: ReturnType<typeof actions>) {
    await user.selectOptions(screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 1"), "box-1");
}

beforeEach(() => {
    vi.resetAllMocks(); auth.isAdmin = false;
    vi.mocked(shippingApi.workspace).mockResolvedValue(workspace);
    vi.mocked(shippingApi.contacts).mockResolvedValue([contact]);
    vi.mocked(shippingApi.save).mockResolvedValue({} as Awaited<ReturnType<typeof shippingApi.save>>);
});
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); });

describe("Saved shipping recipient selection", () => {
    it("loads contacts without a search and lets a regular user replace a mismatched order recipient", async () => {
        const user = openWorkspace(); const select = await picker();
        expect(shippingApi.contacts).toHaveBeenCalledWith("order-1", "");
        expect(select).toHaveValue("");
        expect(screen.queryByLabelText("Recipient name", { exact: true })).not.toBeInTheDocument();
        expect(screen.queryByLabelText("One-off address override (admin only)")).not.toBeInTheDocument();
        await user.selectOptions(select, contact.id);
        expect(screen.getByLabelText("Recipient name", { exact: true })).toHaveValue(destination.name);
        expect(screen.getByLabelText("Street address", { exact: true })).toHaveValue(destination.address1);
        expect(screen.getByLabelText("Phone", { exact: true })).toHaveValue(destination.phone);
        expect(screen.getByLabelText("City", { exact: true })).toHaveValue("Galveston");
        expect(screen.getByLabelText("Recipient name", { exact: true })).toHaveAttribute("readonly");
        await pack(user);
        await user.click(screen.getByRole("button", { name: "Save packing & review totals" }));
        await waitFor(() => expect(shippingApi.save).toHaveBeenCalledWith("order-1", expect.objectContaining({
            contact_id: contact.id, manual_address_override: false, recipient: destination, order_ids: ["order-1"],
        }), 0));
    });

    it("keeps the chosen recipient while searching for a different contact", async () => {
        vi.mocked(shippingApi.contacts).mockImplementation(async (_orderId, search) => search ? [] : [contact]);
        const user = openWorkspace(); await user.selectOptions(await picker(), contact.id);
        await user.type(screen.getByLabelText("Search FedEx contacts"), "not-found");
        await waitFor(() => expect(shippingApi.contacts).toHaveBeenCalledWith("order-1", "not-found"));
        await screen.findByText(/No matching contacts/);
        expect(screen.getByLabelText("Ship to saved FedEx contact")).toHaveValue(contact.id);
        expect(screen.getByLabelText("Recipient name", { exact: true })).toHaveValue(destination.name);
    });

    it("requires reviewing updated details when the saved contact changes before the next save", async () => {
        const user = openWorkspace(); await user.selectOptions(await picker(), contact.id); await pack(user);
        const updated = { ...contact, recipient: { ...destination, phone: "4095550199" } };
        vi.mocked(shippingApi.contacts).mockResolvedValue([updated]);
        await user.click(screen.getByRole("button", { name: "Refresh contacts" }));
        await screen.findByText(/This saved contact changed/);
        expect(screen.getByRole("button", { name: "Save packing & review totals" })).toBeDisabled();
        await user.click(screen.getByRole("button", { name: "Use updated contact" }));
        expect(screen.getByLabelText("Phone", { exact: true })).toHaveValue("4095550199");
        expect(screen.getByRole("button", { name: "Save packing & review totals" })).toBeEnabled();
    });

    it("offers a retry if the address book fails to load", async () => {
        vi.mocked(shippingApi.contacts).mockRejectedValueOnce(new Error("offline")).mockResolvedValue([contact]);
        const user = openWorkspace();
        await user.click(await screen.findByRole("button", { name: "Retry contacts" }));
        await picker();
    });

    it("keeps manual entry admin-only and exits the override when a saved contact is chosen", async () => {
        auth.isAdmin = true;
        const user = openWorkspace(); await picker();
        const override = screen.getByLabelText("One-off address override (admin only)");
        await user.click(override);
        expect(screen.getByLabelText("Street address", { exact: true })).not.toHaveAttribute("readonly");
        await user.type(screen.getByLabelText("Street address", { exact: true }), "One-off address");
        await user.selectOptions(screen.getByLabelText("Ship to saved FedEx contact"), contact.id);
        expect(override).not.toBeChecked();
        expect(screen.getByLabelText("Street address", { exact: true })).toHaveValue(destination.address1);
        expect(screen.getByLabelText("Street address", { exact: true })).toHaveAttribute("readonly");
    });

    it("offers Box 2 immediately even while product weights are missing", async () => {
        vi.mocked(shippingApi.workspace).mockResolvedValue({ ...workspace, items: [{ ...workspace.items[0], quantity: 3, weight_lb: null }] });
        const user = openWorkspace(); await picker();
        const select = screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 2");
        await user.selectOptions(select, "box-2");
        expect(select).toHaveValue("box-2");
        expect(within(select).getByRole("option", { name: "Box 2", exact: true })).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Save packing & review totals" })).toBeDisabled();
    });

    it("creates and assigns Box 3 directly in a unit selector without sending empty boxes", async () => {
        const user = openWorkspace(); await user.selectOptions(await picker(), contact.id);
        await user.selectOptions(screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 1"), "new");
        expect(screen.getByRole("option", { name: "Box 3", exact: true })).toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Save packing & review totals" }));
        await waitFor(() => expect(shippingApi.save).toHaveBeenCalled());
        expect(vi.mocked(shippingApi.save).mock.calls[0][1].boxes).toEqual([{ name: "Box 3", use_as_box: false,
            items: [{ order_id: "order-1", product_id: "laptop", quantity: 1 }] }]);
    });

    it("keeps creating numbered boxes beyond Box 2 and exposes them in every selector", async () => {
        const user = openWorkspace(); await picker();
        for (let number = 3; number <= 7; number++) {
            await user.click(screen.getByRole("button", { name: "Add another box", exact: true }));
            expect(screen.getByRole("option", { name: `Box ${number}`, exact: true })).toBeInTheDocument();
        }
        expect(screen.getByRole("button", { name: "Add another box", exact: true })).toHaveTextContent("Box 8");
    });

    it("saves units split between Box 1 and Box 7 while leaving unused boxes out", async () => {
        vi.mocked(shippingApi.workspace).mockResolvedValue({ ...workspace, items: [{ ...workspace.items[0], quantity: 2 }] });
        const user = openWorkspace(); await user.selectOptions(await picker(), contact.id);
        for (let number = 3; number <= 7; number++) await user.click(screen.getByRole("button", { name: "Add another box", exact: true }));
        await user.selectOptions(screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 1"), "box-1");
        const last = screen.getAllByRole("option", { name: "Box 7", exact: true })[0] as HTMLOptionElement;
        await user.selectOptions(screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 2"), last.value);
        await user.click(screen.getByRole("button", { name: "Save packing & review totals" }));
        await waitFor(() => expect(shippingApi.save).toHaveBeenCalled());
        expect(vi.mocked(shippingApi.save).mock.calls[0][1].boxes.map(box => box.name)).toEqual(["Box 1", "Box 7"]);
    });


    it("keeps detailed credential setup fields hidden from regular packing staff", async () => {
        vi.mocked(shippingApi.workspace).mockResolvedValue({ ...workspace,
            config: { configured: false, environment: "sandbox", missing: ["fedex_client_id"] } });
        openWorkspace(); await picker();
        expect(screen.getByText(/FedEx setup needs an administrator/)).toBeInTheDocument();
        expect(screen.queryByText(/fedex_client_id/)).not.toBeInTheDocument();
    });

});


function savedWorkspace(status: NonNullable<Workspace["shipment"]>["status"] = "draft"): Workspace {
    return { ...workspace, shipment: { id: "saved-draft", order_ids: ["order-1"], status, revision: 7, environment: "sandbox",
        draft: { order_ids: ["order-1"], recipient: destination, contact_id: contact.id, service_type: "FEDEX_GROUND",
            boxes: [{ name: "Box 1", use_as_box: false, items: [{ order_id: "order-1", product_id: "laptop", quantity: 1 }] }] },
        master_tracking_number: null, packages: [], last_error: null } };
}

it("preserves the picked serial when a unit is put into a different box", async () => {
    vi.mocked(shippingApi.workspace).mockResolvedValue({ ...workspace, items: [
        { ...workspace.items[0], quantity: 2, serial_numbers: ["ABC", "DEF"] },
    ] });
    const user = openWorkspace();
    await user.selectOptions(await picker(), contact.id);
    expect(screen.getByText("Serial ABC")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 1"), "box-2");
    await user.selectOptions(screen.getByLabelText("Package for TH-EXAMPLE Laptop unit 2"), "box-1");
    await user.click(screen.getByRole("button", { name: "Save packing & review totals" }));
    await waitFor(() => expect(shippingApi.save).toHaveBeenCalled());
    expect(vi.mocked(shippingApi.save).mock.calls[0][1].boxes.map(box => box.items[0].serial_numbers)).toEqual([["DEF"], ["ABC"]]);
});

it("shows the Ship tab preview for each sandbox box without a write button", async () => {
    const saved = savedWorkspace("created");
    saved.shipment!.inflow_orders = [{ number: "TH-EXAMPLE", status: "preview", boxes: [
        { sequence: 1, name: "Box 1", container: "FEDEX-111", tracking: "111", quantity: 2 },
        { sequence: 2, name: "Box 2", container: "FEDEX-222", tracking: "222", quantity: 1 },
    ] }];
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    openWorkspace();
    const preview = within(await screen.findByRole("region", { name: "inFlow shipping" }));
    expect(preview.getByRole("link", { name: "Ready orders" })).toHaveAttribute("href", "/shipping");
    expect(preview.getByText(/Mark Shipped to update inFlow/)).toBeInTheDocument();
    expect(preview.getByText("111")).toBeInTheDocument();
    expect(preview.getByText("222")).toBeInTheDocument();
    expect(preview.queryByRole("button")).toBeNull();
});

it.each(["synced", "failed", "pending"] as const)("keeps a past %s sandbox result read-only for admins", async status => {
    auth.isAdmin = true;
    const saved = savedWorkspace("created");
    saved.eligible = false;
    saved.order_status = "delivered";
    saved.shipment!.inflow_orders = [{ number: "TH-EXAMPLE", status, boxes: [
        { sequence: 1, name: "Box 1", container: "FEDEX-111", tracking: "111", quantity: 6 },
    ] }];
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    openWorkspace();
    const history = within(await screen.findByRole("region", { name: "inFlow shipping" }));
    expect(history.getByText("111")).toBeInTheDocument();
    expect(history.queryByText(/No orders were updated/)).toBeNull();
    expect(history.queryByRole("button")).toBeNull();
    if (status === "synced") expect(history.getByText(/Synced/)).toBeInTheDocument();
    expect(shippingApi.retryInflow).not.toHaveBeenCalled();
    expect(shippingApi.print).not.toHaveBeenCalled();
    expect(shippingApi.create).not.toHaveBeenCalled();
});

it("creates a sandbox label without a test sync option even for admins", async () => {
    auth.isAdmin = true;
    const saved = savedWorkspace();
    saved.shipment!.draft.rate_quote = { options: [{ service_type: "FEDEX_GROUND", name: "Ground", amount: "9.00", currency: "USD" }],
        quoted_at: "", expires_at: "2099-01-01T00:00:00Z", ship_date: "", environment: "sandbox" };
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.create).mockResolvedValue(savedWorkspace("created").shipment!);
    const user = openWorkspace();
    await user.click(await screen.findByRole("button", { name: "Review FedEx shipment" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("One label per box");
    expect(document.body).not.toHaveTextContent(/sandbox|\btest\b|invalid for shipping/i);
    await user.click(screen.getByRole("button", { name: "Create FedEx labels" }));
    expect(shippingApi.create).toHaveBeenCalledWith("order-1", 7, false, undefined, undefined);
});

it("retries only inFlow after the handoff was recorded", async () => {
    const saved = savedWorkspace("created");
    saved.config = { ...saved.config, environment: "production" };
    saved.shipment!.handoff_recorded = true;
    saved.shipment!.environment = "production";
    saved.shipment!.inflow_orders = [{ number: "TH-EXAMPLE", status: "failed", boxes: [], error: "Check picks" }];
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.retryInflow).mockResolvedValue(saved.shipment!);
    const user = openWorkspace();
    await user.click(await screen.findByRole("button", { name: "Retry inFlow only" }));
    expect(shippingApi.retryInflow).toHaveBeenCalledWith("order-1", 7);
    expect(shippingApi.save).not.toHaveBeenCalled();
});

it("moves saved-plan clearing to the order-selection screen", async () => {
    vi.mocked(shippingApi.workspace).mockResolvedValue(savedWorkspace());
    openWorkspace(); await picker();
    expect(screen.queryByRole("button", { name: /[Rr]elease|[Cc]lear packing plan/ })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to order selection" })).toBeInTheDocument();
});

it.each(["created", "creating", "needs_review"] as const)("does not offer draft release for %s", async status => {
    vi.mocked(shippingApi.workspace).mockResolvedValue(savedWorkspace(status));
    openWorkspace(); await picker();
    expect(screen.queryByRole("button", { name: "Release draft and reselect orders" })).not.toBeInTheDocument();
});

it("returns an unsaved packing selection to the queue without a release request", async () => {
    const user = openWorkspace(); await picker();
    await user.click(screen.getByRole("link", { name: "Back to order selection" }));
    expect(await screen.findByLabelText("Return to queue")).toHaveTextContent("/shipping?orders=order-1");
    expect(shippingApi.releasePacking).not.toHaveBeenCalled();
});


it("offers prepared 4x6 and original downloads from an existing label without creating another shipment", async () => {
    const saved = savedWorkspace("created");
    saved.shipment!.packages = [{ ...saved.shipment!.draft.boxes[0], index: 0, shipping_weight_lb: 3,
        tracking_number: "MOCK-TRACKING", print_jobs: [] }];
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.download).mockResolvedValue(undefined);
    const user = openWorkspace(); await picker();
    await user.click(screen.getByRole("button", { name: "Download 4 × 6 label PDF", exact: true }));
    expect(shippingApi.download).toHaveBeenCalledWith("order-1", 0);
    await user.click(screen.getByRole("button", { name: "Download carrier original", exact: true }));
    expect(shippingApi.download).toHaveBeenCalledWith("order-1", 0, true);
    expect(shippingApi.save).not.toHaveBeenCalled();
    expect(shippingApi.releasePacking).not.toHaveBeenCalled();
});


it("blocks mixed locations when staff open a direct packing link", async () => {
    vi.mocked(shippingApi.workspace).mockResolvedValue({ ...workspace, location_conflict: true });
    openWorkspace();
    expect(await screen.findByRole("alert")).toHaveTextContent("different or missing delivery locations");
    expect(screen.queryByLabelText("Package for TH-EXAMPLE Laptop unit 1")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Allow different locations/ })).not.toBeInTheDocument();
});

it("keeps original locations visible when an admin approves mixed orders with a saved contact", async () => {
    auth.isAdmin = true;
    const original = (location: string) => ({ recipient_name: `Requester ${location}`, location,
        address: { company: "Example Department", address1: "100 Original St", address2: location, city: "Dallas", state: "TX", postal_code: "75001", country: "US" } });
    const batch = { ...workspace, location_conflict: true, order_ids: ["order-1", "order-2"], orders: [
        { id: "order-1", order_number: "TH-EXAMPLE", delivery_details: original("Dallas 3300") },
        { id: "order-2", order_number: "TH-SECOND", delivery_details: original("Dallas 3302") },
    ] };
    vi.mocked(shippingApi.workspace).mockResolvedValue(batch);
    const user = openWorkspace();
    await user.click(await screen.findByRole("button", { name: /Allow different locations/ }));
    const select = await picker();
    const panel = screen.getByRole("region", { name: "Original order delivery details" });
    expect(within(panel).getByRole("article", { name: "Original delivery for TH-EXAMPLE" })).toHaveTextContent("Dallas 3300");
    expect(within(panel).getByRole("article", { name: "Original delivery for TH-SECOND" })).toHaveTextContent("Dallas 3302");
    await user.selectOptions(select, contact.id);
    expect(screen.getByLabelText("City", { exact: true })).toHaveValue("Galveston");
    expect(panel).toHaveTextContent("Dallas 3300"); expect(panel).toHaveTextContent("Dallas 3302");
    const links = within(panel).getAllByRole("link", { name: "Open original order details" });
    expect(links[0]).toHaveAttribute("href", "/orders/order-1"); expect(links[1]).toHaveAttribute("href", "/orders/order-2");
    expect(links.every(link => link.getAttribute("target") === "_blank")).toBe(true);
    await pack(user);
    await user.click(screen.getByRole("button", { name: "Save packing & review totals" }));
    expect(shippingApi.save).toHaveBeenCalledWith("order-1", expect.objectContaining({
        location_override: true, manual_address_override: false, contact_id: contact.id,
    }), 0);
});

it("keeps the real label preparation error visible and allows downloading the original", async () => {
    const saved = savedWorkspace("created");
    saved.shipment!.packages = [{ ...saved.shipment!.draft.boxes[0], index: 0, shipping_weight_lb: 3,
        tracking_number: "MOCK-TRACKING", print_jobs: [] }];
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.download).mockRejectedValueOnce(new Error("Label content does not fit 4 x 6; review the carrier original"))
        .mockResolvedValue(undefined);
    const user = openWorkspace(); await picker();
    await user.click(screen.getByRole("button", { name: "Download 4 × 6 label PDF", exact: true }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Label content does not fit 4 x 6; review the carrier original");
    await user.click(screen.getByRole("button", { name: "Download carrier original", exact: true }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(shippingApi.download).toHaveBeenLastCalledWith("order-1", 0, true);
    expect(shippingApi.save).not.toHaveBeenCalled();
    expect(shippingApi.releasePacking).not.toHaveBeenCalled();
});

it.each([false, true])("requires server permission and confirmation for a live shipment (enabled=%s)", async enabled => {
    const saved = savedWorkspace();
    saved.config = { ...saved.config, environment: "production", purchases_enabled: enabled };
    saved.shipment!.environment = "production";
    saved.shipment!.draft.rate_quote = { options: [{ service_type: "FEDEX_GROUND", name: "Ground", amount: "101.00", currency: "USD" }],
        quoted_at: "", expires_at: "2099-01-01T00:00:00Z", ship_date: "", environment: "production" };
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.create).mockResolvedValue(savedWorkspace("created").shipment!);
    const user = openWorkspace();
    const button = await screen.findByRole("button", { name: "Review FedEx shipment" });
    await user.click(button);
    expect(shippingApi.create).not.toHaveBeenCalled();
    if (!enabled) {
        expect(button).toBeDisabled();
        return;
    }
    expect(screen.getByText("Confirm shipment over $100")).toBeInTheDocument();
    expect(within(screen.getByRole("dialog")).getByText(/FedEx charges the account when it scans each package label/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create FedEx labels" }));
    expect(shippingApi.create).toHaveBeenCalledWith("order-1", 7, true, "saved-draft", undefined);
});

function workspaceWithOvernight(): Workspace {
    const saved = savedWorkspace();
    saved.shipment!.draft.rate_quote = {
        options: [{ service_type: "FEDEX_GROUND", name: "Ground", amount: "9.00", currency: "USD" }],
        alternatives: [{ service_type: "PRIORITY_OVERNIGHT", name: "Priority Overnight", amount: "121.50", currency: "USD" }],
        quoted_at: "", expires_at: "2099-01-01T00:00:00Z", ship_date: "", environment: "sandbox",
    };
    return saved;
}

it("only shows the cheapest rate to staff even if cached alternatives exist", async () => {
    vi.mocked(shippingApi.workspace).mockResolvedValue(workspaceWithOvernight());
    openWorkspace();
    expect(await screen.findByText("$9.00")).toBeInTheDocument();
    expect(screen.queryByLabelText(/Override FedEx service/)).toBeNull();
    expect(screen.queryByText(/Priority Overnight/)).toBeNull();
});

it("lets admins reset or confirm an overnight quote with its own price warning", async () => {
    auth.isAdmin = true;
    vi.mocked(shippingApi.workspace).mockResolvedValue(workspaceWithOvernight());
    vi.mocked(shippingApi.create).mockResolvedValue(savedWorkspace("created").shipment!);
    const user = openWorkspace();
    const toggle = await screen.findByLabelText(/Override FedEx service/);
    const select = () => screen.getByRole("combobox", { name: "FedEx service" });
    await user.click(toggle);
    expect(select()).toHaveDisplayValue(/Ground.*9.00.*lowest rate/);
    await user.selectOptions(select(), "PRIORITY_OVERNIGHT");
    await user.click(toggle);
    expect(screen.getByText("$9.00")).toBeInTheDocument();
    await user.click(toggle);
    await user.selectOptions(select(), "PRIORITY_OVERNIGHT");
    expect(select()).toHaveDisplayValue(/Priority Overnight.*121.50/);
    await user.click(screen.getByRole("button", { name: "Review FedEx shipment" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Confirm shipment over $100");
    expect(dialog).toHaveTextContent("Priority Overnight (estimated $121.50)");
    expect(shippingApi.create).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Create FedEx labels" }));
    expect(shippingApi.create).toHaveBeenCalledWith("order-1", 7, true, undefined, "PRIORITY_OVERNIGHT");
});

it.each(["sandbox", "production"])("offers inFlow-only retry after a confirmed %s handoff", async environment => {
    const saved = savedWorkspace("created");
    saved.config = { ...saved.config, environment };
    const shipment = saved.shipment!;
    shipment.environment = environment;
    shipment.handoff_recorded = true;
    shipment.inflow_orders = [{ number: "TH-EXAMPLE", status: "failed", error: "Picking is active", boxes: [] }];
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.retryInflow).mockResolvedValue(shipment);
    const user = openWorkspace();
    await user.click(await screen.findByRole("button", { name: "Retry inFlow only" }));
    expect(shippingApi.retryInflow).toHaveBeenCalledWith("order-1", 7);
    expect(shippingApi.create).not.toHaveBeenCalled();
    expect(shippingApi.print).not.toHaveBeenCalled();
});

it.each(["sandbox", "production"])("reopens %s packing only after admin review and never auto-submits", async environment => {
    auth.isAdmin = true;
    const saved = savedWorkspace("needs_review");
    saved.config.environment = environment;
    Object.assign(saved.shipment!, { environment, can_reopen: true, last_error: "FedEx returned HTTP 502." });
    const draft = savedWorkspace();
    draft.config.environment = environment;
    Object.assign(draft.shipment!, { environment, revision: 8 });
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    vi.mocked(shippingApi.reopen).mockImplementation(async () => {
        vi.mocked(shippingApi.workspace).mockResolvedValue(draft);
        return draft.shipment!;
    });
    const user = openWorkspace();
    const button = await screen.findByRole("button", { name: "Reopen packing" });
    expect(screen.getByRole("alert")).toHaveTextContent("HTTP 502");
    await user.click(button);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(shippingApi.reopen).not.toHaveBeenCalled();
    await user.click(button);
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText("TH-EXAMPLE")).toBeInTheDocument();
    const submit = dialog.getByRole("button", { name: "Return to packing" });
    if (environment === "production") {
        expect(submit).toBeDisabled();
        await user.click(dialog.getByRole("checkbox"));
    }
    await user.click(submit);
    expect(shippingApi.reopen).toHaveBeenCalledWith("order-1", "saved-draft", 7, environment === "production");
    expect(await screen.findByRole("button", { name: "Get FedEx prices" })).toBeEnabled();
    expect(shippingApi.create).not.toHaveBeenCalled();
    expect(shippingApi.print).not.toHaveBeenCalled();
    expect(shippingApi.retryInflow).not.toHaveBeenCalled();
});

it.each([[false, true], [true, false]])("restricts recovery to admins and eligible attempts (%s, %s)", async (admin, eligible) => {
    auth.isAdmin = admin;
    const saved = savedWorkspace("needs_review");
    saved.shipment!.can_reopen = eligible;
    vi.mocked(shippingApi.workspace).mockResolvedValue(saved);
    openWorkspace();
    await screen.findByText(/Shipment reference/);
    expect(screen.queryByRole("button", { name: "Reopen packing" })).toBeNull();
});
