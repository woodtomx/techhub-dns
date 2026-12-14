import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

import apiClient from "./client";
import { shippingApi } from "./shipping";

vi.mock("./client", () => ({ default: { get: vi.fn() } }));

function blob(text: string, type = "application/json") {
  return Object.assign(new Blob([text], { type }), { text: async () => text });
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal("URL", { createObjectURL: vi.fn(() => "blob:example-label"), revokeObjectURL: vi.fn() });
  vi.useFakeTimers();
});
afterEach(() => { vi.runOnlyPendingTimers(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("shipping label downloads", () => {
  it("shows the backend's PDF preparation error instead of Axios's generic status", async () => {
    const message = "Label content does not fit 4 x 6 without cutting or shrinking it; review the carrier original";
    vi.mocked(apiClient.get).mockRejectedValue({ message: "Request failed with status code 400", response: { status: 400,
      data: blob(JSON.stringify({ error: { message } })) } });
    await expect(shippingApi.download("order-1", 0)).rejects.toThrow(message);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it("uses a safe fallback for an HTML response", async () => {
    vi.mocked(apiClient.get).mockRejectedValue({ message: "Request failed with status code 400", response: { data: blob("<html>private diagnostic</html>", "text/html") } });
    await expect(shippingApi.download("order-1", 0)).rejects.toThrow("Label download failed. Try the carrier original.");
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it.each([false, true])("downloads the saved label (original=%s) and releases its object URL", async original => {
    const pdf = blob("%PDF-example", "application/pdf");
    vi.mocked(apiClient.get).mockResolvedValue({ data: pdf });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    await shippingApi.download("order-1", 0, original);
    expect(apiClient.get).toHaveBeenCalledWith("/shipping/orders/order-1/labels/0", {
      responseType: "blob", params: original ? { original: "1" } : undefined,
    });
    expect(URL.createObjectURL).toHaveBeenCalledWith(pdf);
    expect(click).toHaveBeenCalledOnce();
    vi.runAllTimers();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:example-label");
  });
});
