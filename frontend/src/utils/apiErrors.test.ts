import { describe, it, expect } from "vitest";
import { extractApiErrorMessage, extractApiDownloadErrorMessage } from "./apiErrors";

describe("extractApiErrorMessage", () => {
  it("extracts message from Axios-like error response", () => {
    const error = {
      response: {
        data: {
          error: { message: "Order not found", code: "NOT_FOUND" },
        },
      },
    };
    expect(extractApiErrorMessage(error, "default")).toBe("Order not found");
  });

  it("extracts message from flat error string", () => {
    const error = { response: { data: { error: "Something broke" } } };
    expect(extractApiErrorMessage(error, "default")).toBe("Something broke");
  });

  it("returns fallback for non-Error objects", () => {
    expect(extractApiErrorMessage({ something: "weird" }, "fallback")).toBe("fallback");
  });

  it("extracts message from Error objects", () => {
    expect(extractApiErrorMessage(new Error("fail"), "fallback")).toBe("fail");
  });

  it("handles null/undefined gracefully", () => {
    expect(extractApiErrorMessage(null, "fallback")).toBe("fallback");
  });

  it("extracts nested error message", () => {
    const error = {
      response: {
        data: { error: { code: "VALIDATION_ERROR", message: "Validation failed" } },
      },
    };
    expect(extractApiErrorMessage(error, "default")).toBe("Validation failed");
  });
});


function errorBlob(text: string, type = "application/json") {
  return Object.assign(new Blob([text], { type }), { text: async () => text });
}

describe("download API errors", () => {
  it("decodes the real nested backend error from a file response", async () => {
    const error = { message: "Request failed with status code 400", response: { status: 400,
      data: errorBlob(JSON.stringify({ error: { code: "VALIDATION_ERROR", message: "Install the updated backend requirements to prepare 4 x 6 labels" } })) } };
    expect(await extractApiDownloadErrorMessage(error, "fallback")).toBe("Install the updated backend requirements to prepare 4 x 6 labels");
  });

  it.each([{ error: "Label is blank" }, { message: "Label does not fit" }, { detail: "Original is unavailable" }])("accepts flat backend errors: %j", async data => {
    expect(await extractApiDownloadErrorMessage({ response: { data: errorBlob(JSON.stringify(data)) } }, "fallback"))
      .toBe(Object.values(data)[0]);
  });

  it("does not show HTML or binary error bodies", async () => {
    for (const text of ["<html>Server error</html>", "%PDF-1.4 invalid error body", "", "null"]) {
      expect(await extractApiDownloadErrorMessage({ message: "Request failed with status code 400", response: { data: errorBlob(text) } }, "Safe download error"))
        .toBe("Safe download error");
    }
  });

  it("does not read an oversized response body", async () => {
    const body = new Blob(["x".repeat(65537)]);
    Object.defineProperty(body, "text", { value: () => { throw new Error("Must not read this body"); } });
    expect(await extractApiDownloadErrorMessage({ response: { data: body } }, "fallback")).toBe("fallback");
  });

  it("preserves ordinary JSON and network error handling", async () => {
    expect(await extractApiDownloadErrorMessage({ response: { data: { error: { message: "Not found" } } } }, "fallback")).toBe("Not found");
    expect(await extractApiDownloadErrorMessage(new Error("Network Error"), "fallback")).toBe("Network Error");
  });
});
