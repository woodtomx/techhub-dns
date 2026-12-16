import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { shippingApi } from "../../api/shipping";
import type { ShipmentHistory as History } from "../../api/shipping";
import { ShipmentHistory } from "./ShipmentHistory";

vi.mock("../../api/shipping", () => ({ shippingApi: { history: vi.fn(), changeList: vi.fn() } }));
const data: History = { page: 1, page_size: 25, total: 26, shipments: [{
    revision: 4, id: "shipment", order_id: "primary", orders: [{ id: "primary", order_number: "TH-EX-1" }, { id: "member", order_number: "TH-EX-2" }],
    status: "created", environment: "sandbox", created_at: "2026-12-02T15:00:00Z", updated_at: "2026-12-02T15:00:00Z",
    recipient_name: "Example Receiver", city: "Galveston", state: "TX", service_type: "FEDEX_GROUND", estimated_cost: "12.34", currency: "USD", package_count: 2, master_tracking_number: "MOCK-TRACKING",
}] };
const clients: QueryClient[] = [];
function open(isAdmin = false) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }); clients.push(client);
    render(<QueryClientProvider client={client}><MemoryRouter><ShipmentHistory isAdmin={isAdmin} /></MemoryRouter></QueryClientProvider>);
    const user = userEvent.setup();
    return { click: (...args: Parameters<typeof user.click>) => act(async () => { await user.click(...args); }),
        type: (...args: Parameters<typeof user.type>) => act(async () => { await user.type(...args); }) };
}
beforeEach(() => { vi.resetAllMocks(); vi.mocked(shippingApi.history).mockResolvedValue(data); });
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); });

it("shows one row per batch with tracking, quote and reopen link", async () => {
    open(); await screen.findByText("TH-EX-1 · TH-EX-2");
    expect(screen.getByText("MOCK-TRACKING")).toBeInTheDocument();
    expect(screen.queryByText(/sandbox|environment/i)).not.toBeInTheDocument();
    expect(screen.getByText("USD 12.34")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open shipment / labels" })).toHaveAttribute("href", "/shipping/orders/primary?from=history");
});

it("paginates and resets to the first page when searching", async () => {
    const user = open(); await screen.findByText("TH-EX-1 · TH-EX-2");
    await user.click(screen.getByRole("button", { name: "Next shipments" }));
    await waitFor(() => expect(shippingApi.history).toHaveBeenCalledWith(2, "", false));
    await user.type(screen.getByLabelText("Search shipment history"), "TH-EX-2");
    await waitFor(() => expect(shippingApi.history).toHaveBeenCalledWith(1, "TH-EX-2", false));
});

it("offers retry and an empty state", async () => {
    vi.mocked(shippingApi.history).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ ...data, total: 0, shipments: [] });
    const user = open(); await user.click(await screen.findByRole("button", { name: "Retry history" }));
    expect(await screen.findByText("No saved shipments yet.")).toBeInTheDocument();
});


it("calls an unfinished shipment a packing plan", async () => {
    vi.mocked(shippingApi.history).mockResolvedValue({ ...data, shipments: [{ ...data.shipments[0], status: "draft" }] });
    open(); await screen.findByText("Packing plan", { exact: true });
    expect(screen.getByRole("link", { name: "Continue packing" })).toBeInTheDocument();
    expect(screen.queryByText(/draft/i)).not.toBeInTheDocument();
});

it("hides history removal and restore controls from staff", async () => {
    open();
    await screen.findByText("MOCK-TRACKING");
    expect(screen.queryByRole("button", { name: /Remove from history|Show removed/ })).toBeNull();
});

it("confirms all members of a history row and restores it independently", async () => {
    let removed = false;
    vi.mocked(shippingApi.history).mockImplementation(async (_page, _search, show) =>
        removed === show ? data : { ...data, total: 0, shipments: [] });
    vi.mocked(shippingApi.changeList).mockImplementation(async (_id, change) => { removed = change.removed; });
    const user = open(true);
    await user.click(await screen.findByRole("button", { name: /Remove from history for TH-EX-1/ }));
    expect(screen.getByRole("dialog")).toHaveTextContent("TH-EX-1 · TH-EX-2");
    await user.click(screen.getByRole("button", { name: "Remove from history" }));
    expect(shippingApi.changeList).toHaveBeenCalledWith("shipment", { view: "history", removed: true,
        shipment_id: "shipment", expected_revision: 4, expected_status: "created" });
    await screen.findByText("No saved shipments yet.");
    await user.click(screen.getByRole("button", { name: "Show removed" }));
    await user.click(await screen.findByRole("button", { name: /Restore for TH-EX-1/ }));
    await user.click(screen.getByRole("button", { name: "Restore" }));
    await screen.findByText("No removed shipments.");
    expect(shippingApi.changeList).toHaveBeenLastCalledWith("shipment", expect.objectContaining({ removed: false }));
});
