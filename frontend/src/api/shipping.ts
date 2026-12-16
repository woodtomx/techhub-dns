import apiClient from "./client";
import { extractApiDownloadErrorMessage } from "../utils/apiErrors";

export interface ShippingProduct {
    product_id: string;
    name: string;
    sku: string;
    weight_lb: number | null;
}

export interface Recipient {
    name: string;
    company: string;
    phone: string;
    address1: string;
    address2: string;
    city: string;
    state: string;
    postal_code: string;
    country: string;
    residential: boolean;
}

export interface ShippingContact {
    id: string;
    label: string;
    recipient: Recipient;
}

export interface ShippingBox {
    name: string;
    use_as_box: boolean;
    items: Array<{ order_id?: string; product_id: string; quantity: number; serial_numbers?: string[] | null }>;
}

export interface PackingPlan {
    order_ids?: string[];
    recipient: Recipient;
    contact_id?: string | null;
    manual_address_override?: boolean;
    location_override?: boolean;
    service_type: string;
    boxes: ShippingBox[];
    computed_boxes?: Array<ShippingBox & { product_weight_lb: number; shipping_weight_lb: number }>;
    rate_quote?: { options: RateOption[]; alternatives?: RateOption[]; quoted_at: string; expires_at: string; ship_date: string; environment: string };
}

export interface RateOption {
    service_type: string;
    name: string;
    amount: string;
    currency: string;
}

export interface Shipment {
    handoff_recorded?: boolean;
    can_reopen?: boolean;
    updated_at?: string | null;
    inflow_orders?: Array<{
        number: string;
        status: "preview" | "pending" | "synced" | "failed" | "blocked";
        error?: string | null;
        boxes: Array<{ sequence: number; name: string; container: string; tracking: string; quantity: number }>;
    }>;
    order_ids: string[];
    id: string;
    status: "draft" | "creating" | "processing_response" | "created" | "rejected" | "needs_review";
    revision: number;
    environment: string | null;
    draft: PackingPlan;
    master_tracking_number: string | null;
    packages: Array<ShippingBox & { index: number; shipping_weight_lb: number; tracking_number: string; print_jobs: Array<{ id: string; status: string; last_error: string | null }> }>;
    last_error: string | null;
}

export interface OriginalDeliveryDetails {
    recipient_name: string;
    location: string;
    address: { company: string; address1: string; address2: string; city: string; state: string; postal_code: string; country: string };
}

export interface ShippingOrderReference {
    id: string;
    order_number: string;
    delivery_details?: OriginalDeliveryDetails;
}

export interface ShippingQueueOrder extends ShippingOrderReference {
    packing_location?: string | null;
    recipient_name: string | null;
    city: string;
    products: Array<{ product_id: string; name: string; quantity: number }>;
    shipment_id: string | null;
    shipment_order_id: string | null;
    shipment_status: string | null;
    shipment_revision?: number | null;
    shipment_size?: number | null;
    shipment_environment?: string | null;
    can_handoff?: boolean;
    shipping_workflow_status: string | null;
}
export interface ShippingQueue {
    orders: ShippingQueueOrder[];
}

export interface ShippingListChange {
    view: "ready" | "history";
    removed: boolean;
    shipment_id: string | null;
    expected_revision: number | null;
    expected_status: string | null;
}

export interface ShipmentHistoryRow {
    revision: number;
    id: string;
    order_id: string;
    orders: ShippingOrderReference[];
    status: string;
    environment: string | null;
    created_at: string | null;
    updated_at: string | null;
    recipient_name: string;
    city: string;
    state: string;
    service_type: string | null;
    estimated_cost: string | null;
    currency: string | null;
    package_count: number;
    master_tracking_number: string | null;
}

export interface ShipmentHistory {
    shipments: ShipmentHistoryRow[];
    page: number;
    page_size: number;
    total: number;
}

export interface ShippingWorkspace {
    location_conflict?: boolean;
    order_ids: string[];
    orders: ShippingOrderReference[];
    contact_id: string | null;
    order_number: string;
    order_status: string;
    shipping_workflow_status: string | null;
    eligible: boolean;
    items: Array<ShippingProduct & { order_id: string; order_number: string; quantity: number; serial_numbers?: string[] }>;
    shipment: Shipment | null;
    recipient: Recipient;
    config: { purchases_enabled?: boolean; configured: boolean; environment: string; missing: string[] };
}

export interface WeightPreview {
    preview_id: string;
    images: number;
    ignored: number;
    rows: Array<{
        row: number;
        sku: string;
        parent_sku?: string | null;
        name: string;
        inflow_name: string | null;
        weight_lb: number | null;
        saved_lb: number | null;
        status: "ready" | "kept" | "review";
        reason: string;
    }>;
}

const weightUpload = { headers: { "Content-Type": "multipart/form-data" }, timeout: 120000 };

export const shippingApi = {
    retryInflow: async (orderId: string, revision: number): Promise<Shipment> =>
        (await apiClient.post(`/shipping/orders/${orderId}/inflow-sync`, { expected_revision: revision }, { timeout: 100000 })).data,
    addressBook: async (search = ""): Promise<ShippingContact[]> => (await apiClient.get<{ contacts: ShippingContact[] }>("/shipping/contacts", { params: { search } })).data.contacts,
    products: async (): Promise<ShippingProduct[]> => (await apiClient.get<{ products: ShippingProduct[] }>("/shipping/products")).data.products,
    saveProduct: async (product: ShippingProduct) => apiClient.put(`/shipping/products/${encodeURIComponent(product.product_id)}`, {
        name: product.name, sku: product.sku || "", weight_lb: product.weight_lb,
    }),
    importProducts: async (): Promise<{ imported: number }> => (await apiClient.post("/shipping/products/import", {}, { timeout: 180000 })).data,
    previewWeights: async (file: File): Promise<WeightPreview> => {
        const body = new FormData();
        body.append("file", file);
        return (await apiClient.post("/shipping/products/weights/preview", body, weightUpload)).data;
    },
    applyWeights: async (file: File, previewId: string, rows: number[]): Promise<{ imported: number }> => {
        const body = new FormData();
        body.append("file", file);
        body.append("preview_id", previewId);
        body.append("rows", JSON.stringify(rows));
        return (await apiClient.post("/shipping/products/weights/apply", body, weightUpload)).data;
    },
    changeList: async (itemId: string, change: ShippingListChange): Promise<void> => {
        await apiClient.post(`/shipping/lists/${itemId}`, change);
    },
    history: async (page = 1, search = "", removed = false): Promise<ShipmentHistory> =>
        (await apiClient.get("/shipping/history", { params: { page, search, removed: removed ? 1 : undefined } })).data,
    reopen: async (orderId: string, shipmentId: string, revision: number, confirmedNoShipment: boolean): Promise<Shipment> =>
        (await apiClient.post(`/shipping/orders/${orderId}/reopen`, {
            shipment_id: shipmentId, expected_revision: revision, confirmed_no_shipment: confirmedNoShipment,
        })).data,
    releasePacking: async (orderId: string, shipmentId: string, revision: number): Promise<{ order_ids: string[] }> =>
        (await apiClient.post(`/shipping/orders/${orderId}/packing/release`, { shipment_id: shipmentId, expected_revision: revision })).data,
    handoff: async (orderId: string, shipmentId: string, revision: number, orderIds: string[]): Promise<Shipment> =>
        (await apiClient.post(`/shipping/orders/${orderId}/handoff`, {
            shipment_id: shipmentId, expected_revision: revision, order_ids: orderIds,
        }, { timeout: 100000 })).data,
    queue: async (removed = false): Promise<ShippingQueue> =>
        (await apiClient.get("/shipping/queue", { params: { removed: removed ? 1 : undefined } })).data,
    workspace: async (orderId: string, orders = "", contact = ""): Promise<ShippingWorkspace> =>
        (await apiClient.get(`/shipping/orders/${orderId}`, { params: { orders, contact } })).data,
    contacts: async (orderId: string, search = ""): Promise<ShippingContact[]> => (await apiClient.get<{ contacts: ShippingContact[] }>(`/shipping/orders/${orderId}/contacts`, { params: { search } })).data.contacts,
    importContacts: async (file: File): Promise<{ imported: number }> => {
        const body = new FormData(); body.append("file", file);
        return (await apiClient.post("/shipping/contacts/import", body, { headers: { "Content-Type": "multipart/form-data" } })).data;
    },
    save: async (orderId: string, plan: PackingPlan, revision: number): Promise<Shipment> =>
        (await apiClient.put(`/shipping/orders/${orderId}/packing`, { ...plan, expected_revision: revision })).data,
    create: async (orderId: string, revision: number, confirmHighShippingCost = false, confirmedProductionShipmentId?: string, serviceOverride?: string): Promise<Shipment> =>
        (await apiClient.post(`/shipping/orders/${orderId}/create`, { expected_revision: revision, confirm_high_shipping_cost: confirmHighShippingCost, confirmed_production_shipment_id: confirmedProductionShipmentId, service_override: serviceOverride }, { timeout: 100000 })).data,
    rates: async (orderId: string, revision: number): Promise<Shipment> =>
        (await apiClient.post(`/shipping/orders/${orderId}/rates`, { expected_revision: revision }, { timeout: 80000 })).data,
    print: async (orderId: string, index: number) => apiClient.post(`/shipping/orders/${orderId}/labels/${index}/print`),
    download: async (orderId: string, index: number, original = false) => {
        const response = await apiClient.get<Blob>(`/shipping/orders/${orderId}/labels/${index}`, { responseType: "blob", params: original ? { original: "1" } : undefined })
            .catch(async (error: unknown) => {
                throw new Error(await extractApiDownloadErrorMessage(error, "Label download failed. Try the carrier original."));
            });
        const url = URL.createObjectURL(response.data);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${original ? "fedex-carrier-original" : "fedex-4x6"}-${orderId}-box-${index + 1}.pdf`;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
};
