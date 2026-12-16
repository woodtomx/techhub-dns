import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { shippingApi, type WeightPreview } from "../api/shipping";
import ShippingProducts from "./ShippingProducts";

const auth = vi.hoisted(() => ({ isAdmin: true }));
vi.mock("../contexts/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../api/shipping", () => ({ shippingApi: {
    products: vi.fn(), importProducts: vi.fn(), previewWeights: vi.fn(), applyWeights: vi.fn(),
} }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const file = new File(["SKU,Weight\nA,1"], "products.csv", { type: "text/csv" });
const item = { row: 2, sku: "A", name: "Wire", inflow_name: "Cable", weight_lb: 1, saved_lb: null,
    reason: "Unique SKU match", status: "ready" } as const;
const data: WeightPreview = { preview_id: "preview", images: 1, ignored: 104, rows: [
    item, { ...item, row: 3, sku: "B", parent_sku: "BASE" },
    { ...item, row: 4, sku: "C", status: "kept", saved_lb: 7, reason: "Different saved weight kept" },
    { ...item, row: 5, sku: "D", status: "review", reason: "Duplicate SKU in CSV" },
] };

function openPage(admin = true) {
    auth.isAdmin = admin;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    vi.mocked(shippingApi.products).mockResolvedValue([{
        product_id: "c8e916b0-61a3-419a-8a9f-554bd53f1285", name: "Dock", sku: "", weight_lb: null,
    }]);
    render(<QueryClientProvider client={client}><MemoryRouter><ShippingProducts /></MemoryRouter></QueryClientProvider>);
}

function upload() {
    fireEvent.change(screen.getByLabelText("Product weights CSV"), { target: { files: [file] } });
}

afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("offers only missing weights and rechecks the same file after saving", async () => {
    vi.mocked(shippingApi.previewWeights).mockResolvedValueOnce(data)
        .mockResolvedValueOnce({ ...data, rows: data.rows.slice(2) });
    vi.mocked(shippingApi.applyWeights).mockResolvedValue({ imported: 1 });
    openPage();
    upload();
    fireEvent.click(await screen.findByLabelText("Select all missing weights"));
    expect(screen.getByText("From BASE")).toBeInTheDocument();
    expect(screen.getByText("Save 0 missing weights")).toBeDisabled();
    fireEvent.click(screen.getByLabelText("Include B"));
    fireEvent.click(screen.getByText("Already saved (1)"));
    expect(screen.getByText("Different saved weight kept")).toBeInTheDocument();
    expect(screen.queryByLabelText("Include C")).toBeNull();
    fireEvent.click(screen.getByText("Needs review (1)"));
    expect(screen.getByText("Duplicate SKU in CSV")).toBeInTheDocument();
    expect(screen.getByText(/104 rows skipped without an active inFlow SKU match/)).toBeInTheDocument();
    expect(shippingApi.applyWeights).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Missing weights (2)"));
    fireEvent.click(screen.getByText("Save 1 missing weight"));
    await waitFor(() => expect(shippingApi.applyWeights).toHaveBeenCalledWith(file, "preview", [3]));
    await waitFor(() => expect(screen.queryByText("Close preview")).toBeNull());
    upload();
    expect(await screen.findByText("No missing weights to fill from this file.")).toBeInTheDocument();
    expect(shippingApi.previewWeights).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/Save .* missing/)).toBeNull();
});

it("never substitutes the internal product ID for a missing SKU", async () => {
    openPage();
    expect(await screen.findByText("No SKU in inFlow")).toBeInTheDocument();
    expect(screen.queryByText(/c8e916b0/)).toBeNull();
    fireEvent.change(screen.getByLabelText("Search shipping products"), { target: { value: "c8e916b0" } });
    expect(screen.getByText("No matching products.")).toBeInTheDocument();
});

it("requires the first active catalog refresh before uploading a CSV", async () => {
    vi.mocked(shippingApi.products).mockResolvedValueOnce([]);
    openPage();
    expect(await screen.findByText(/Refresh the inFlow catalog to load/)).toBeInTheDocument();
    expect(screen.getByText("Import weights CSV")).toBeDisabled();
    expect(screen.getByText("Refresh inFlow catalog")).toBeEnabled();
});

it("shows staff the saved weights without duplicate inputs or admin actions", async () => {
    openPage(false);
    expect(await screen.findByText("Weight needed")).toBeInTheDocument();
    expect(screen.queryByRole("spinbutton")).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Action" })).toBeNull();
    expect(screen.queryByText("Import weights CSV")).toBeNull();
    expect(screen.queryByLabelText("Product weights CSV")).toBeNull();
});
