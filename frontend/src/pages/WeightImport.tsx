import { useRef, useState } from "react";
import { toast } from "sonner";
import { shippingApi, type WeightPreview } from "../api/shipping";
import { Button } from "../components/ui/button";
import { extractApiErrorMessage } from "../utils/apiErrors";

type Status = WeightPreview["rows"][number]["status"];
const filters = { ready: "Missing weights", kept: "Already saved", review: "Needs review" } as const;

interface Props {
    onSaved: () => void;
    onRefresh: () => void;
    refreshing: boolean;
    hasCatalog: boolean;
}

export default function WeightImport({ onSaved, onRefresh, refreshing, hasCatalog }: Props) {
    const input = useRef<HTMLInputElement>(null);
    const [preview, setPreview] = useState<{ file: File; data: WeightPreview } | null>(null);
    const [selected, setSelected] = useState(new Set<number>());
    const [filter, setFilter] = useState<Status>("ready");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const rows = preview?.data.rows ?? [];
    const groups = {
        ready: rows.filter(r => r.status === "ready"),
        kept: rows.filter(r => r.status === "kept"),
        review: rows.filter(r => r.status === "review"),
    };

    async function check(file: File) {
        setError("");
        setBusy(true);
        setPreview(null);
        try {
            const data = await shippingApi.previewWeights(file);
            setSelected(new Set(data.rows.filter(r => r.status === "ready").map(r => r.row)));
            setFilter("ready");
            setPreview({ file, data });
        } catch (err) {
            setError(extractApiErrorMessage(err, "Could not check this CSV."));
        } finally {
            setBusy(false);
        }
    }

    async function save() {
        if (!preview || !selected.size || busy) return;
        setBusy(true);
        setError("");
        try {
            const result = await shippingApi.applyWeights(preview.file, preview.data.preview_id, Array.from(selected));
            toast.success(`Saved ${result.imported} missing product weights`);
            setPreview(null);
            onSaved();
        } catch (err) {
            setError(extractApiErrorMessage(err, "Could not confirm the import. Check the CSV again."));
        } finally {
            setBusy(false);
        }
    }

    return <section aria-label="Import product weights" className="space-y-3 rounded-xl border border-border p-4 text-sm">
        <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" disabled={busy || refreshing} onClick={() => { setPreview(null); setError(""); onRefresh(); }}>
                {refreshing ? "Refreshing…" : "Refresh inFlow catalog"}
            </Button>
            <input hidden type="file" accept=".csv,text/csv" aria-label="Product weights CSV" ref={input}
                onChange={event => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (file) void check(file);
                }} />
            <Button disabled={busy || refreshing || !hasCatalog} onClick={() => input.current?.click()}>
                {busy && !preview ? "Checking…" : "Import weights CSV"}
            </Button>
        </div>
        <p className="text-muted-foreground">Refresh after catalog changes. A full BigCommerce CSV can fill missing weights for unique active SKUs. Saved weights stay unchanged.</p>
        {error && <p role="alert" className="text-destructive">{error}</p>}
        {preview && <div className="space-y-3 border-t border-border pt-3">
            <p className="break-words"><strong>{preview.file.name}</strong> · {preview.data.ignored} rows skipped without an active inFlow SKU match · {preview.data.images} images skipped</p>
            <div className="flex flex-wrap gap-2">
                {(Object.keys(filters) as Status[]).map(key =>
                    <Button key={key} size="sm" variant={filter === key ? "secondary" : "outline"}
                        aria-pressed={filter === key} disabled={busy} onClick={() => setFilter(key)}>
                        {filters[key]} ({groups[key].length})
                    </Button>)}
            </div>
            {groups[filter].length === 0 ? <p role="status">{filter === "ready"
                ? "No missing weights to fill from this file." : "No rows in this group."}</p> :
                <div className="max-h-96 overflow-auto rounded-md border border-border">
                    <table className="w-full text-left text-sm">
                        <thead className="sticky top-0 bg-muted"><tr>
                            {filter === "ready" && <th className="p-3"><input type="checkbox" aria-label="Select all missing weights"
                                checked={selected.size === groups.ready.length} disabled={busy}
                                onChange={e => setSelected(new Set(e.target.checked ? groups.ready.map(r => r.row) : []))} /></th>}
                            <th className="p-3">SKU</th><th className="p-3">inFlow product</th><th className="p-3">CSV product</th>
                            <th className="p-3">CSV lb</th>
                            {filter === "kept" && <th className="p-3">Saved lb</th>}
                            {filter !== "ready" && <th className="p-3">Reason</th>}
                        </tr></thead>
                        <tbody>{groups[filter].map(r => <tr key={r.row} className="border-t border-border">
                            {filter === "ready" && <td className="p-3"><input type="checkbox" aria-label={`Include ${r.sku}`}
                                checked={selected.has(r.row)} disabled={busy} onChange={e => {
                                    const next = new Set(selected);
                                    if (e.target.checked) next.add(r.row);
                                    else next.delete(r.row);
                                    setSelected(next);
                                }} /></td>}
                            <td className="p-3 font-medium">{r.sku || "—"}<div className="text-xs text-muted-foreground">Row {r.row}</div></td>
                            <td className="p-3">{r.inflow_name || "—"}</td><td className="p-3">{r.name || "—"}</td>
                            <td className="p-3">{r.weight_lb ?? "—"}
                                {r.parent_sku != null && <div className="text-xs text-muted-foreground">
                                    From {r.parent_sku || "parent product"}
                                </div>}
                            </td>
                            {filter === "kept" && <td className="p-3">{r.saved_lb}</td>}
                            {filter !== "ready" && <td className="p-3">{r.reason}</td>}
                        </tr>)}</tbody>
                    </table>
                </div>}
            <div className="flex flex-wrap items-center gap-3">
                {filter === "ready" && groups.ready.length > 0 && <>
                    <Button disabled={busy || !selected.size} onClick={() => void save()}>
                        {busy ? "Saving…" : `Save ${selected.size} missing ${selected.size === 1 ? "weight" : "weights"}`}
                    </Button>
                    <span>Confirm the CSV uses pounds per unit before saving.</span>
                </>}
                <Button variant="outline" disabled={busy} onClick={() => { setError(""); setPreview(null); }}>Close preview</Button>
            </div>
        </div>}
    </section>;
}
