import { useQuery } from "@tanstack/react-query";
import { Printer, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";

import { settingsApi, type PrinterPairingCode } from "../../api/settings";
import { extractApiErrorMessage } from "../../utils/apiErrors";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../ui/card";
import { formatTimestamp } from "./utils";

export function LabelPrinterCard() {
    const [code, setCode] = useState<PrinterPairingCode | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const { data, isError, error: statusError, isFetching, refetch } = useQuery({
        queryKey: ["settings", "label-printer"],
        queryFn: settingsApi.getLabelPrinter,
        refetchInterval: code ? 5000 : 15000,
        retry: false,
    });

    useEffect(() => {
        if (!code) return;
        const timer = window.setTimeout(() => setCode(null), Math.max(0, Date.parse(code.expires_at) - Date.now()));
        return () => window.clearTimeout(timer);
    }, [code]);

    const changePairing = async (disconnect: boolean) => {
        if (disconnect && data?.paired && !window.confirm("Disconnect this PC? A label already sent to Windows may still print.")) return;
        setBusy(true);
        setError("");
        setCode(null);
        try {
            if (disconnect && data?.pairing_id) {
                await settingsApi.disconnectPrinter(data.pairing_id);
            } else {
                // Keep the single-use code out of persistent storage and query caches.
                setCode(await settingsApi.issuePrinterCode());
            }
            await refetch();
        } catch (reason) {
            setError(extractApiErrorMessage(reason, "Printer setup failed. Refresh and try again."));
            await refetch();
        } finally {
            setBusy(false);
        }
    };

    const visibleCode = code && data?.pairing_id === code.pairing_id && data.expires_at && !data.paired;
    return (
        <Card className="border-border/70 bg-card/80">
            <CardHeader className="flex flex-row items-start justify-between gap-3 space-y-0">
                <div>
                    <CardTitle className="flex items-center gap-2 text-base"><Printer className="h-4 w-4" />FedEx label printer</CardTitle>
                    <CardDescription>{window.location.hostname === "techhub.pythonanywhere.com" ? "Production" : "Dev sandbox"} · Brother QL-1110NWB</CardDescription>
                </div>
                <Button size="sm" variant="outline" aria-label="Refresh label printer" disabled={busy || isFetching} onClick={() => void refetch()}>
                    <RefreshCw className="h-4 w-4" />
                </Button>
            </CardHeader>
            <CardContent className="space-y-4 text-sm">
                {isError ? <p role="alert">{extractApiErrorMessage(statusError, "Could not check printer status. Refresh to try again.")}</p> : !data ? <p>Checking printer…</p> : <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <Badge variant={data.online ? "success" : "secondary"}>
                            {data.online ? "Agent online" : data.paired ? "Paired · offline" : "No PC paired"}
                        </Badge>
                        <span>{data.pending} {data.pending === 1 ? "label" : "labels"} waiting</span>
                    </div>
                    {data.paired ? <div className="space-y-1 break-words rounded-lg border p-3">
                        <p className="font-medium">{data.pc}</p>
                        <p>{data.printer}</p>
                        <p className="text-muted-foreground">Last check-in · {formatTimestamp(data.last_seen)}</p>
                        {!data.online && <p>Open START-LABEL-AGENT.cmd on the print PC.</p>}
                    </div> : <>
                        <p>Generate the code here. On the print PC, extract the ZIP, run SETUP.cmd and PRINT-TEST-LABEL.cmd, then enter the code in START-LABEL-AGENT.cmd.</p>
                        {visibleCode ? <div role="status" className="space-y-1 rounded-lg border bg-muted/30 p-3">
                            <p className="select-all break-all font-mono text-lg font-semibold">{code.code}</p>
                            <p>Single use · Expires at {new Date(code.expires_at).toLocaleTimeString()}</p>
                        </div> : data.expires_at && <p>A code is active. Generating another will cancel the previous code.</p>}
                        <p className="text-muted-foreground">Starting the agent prints all waiting labels for this site.</p>
                    </>}
                    <div className="flex flex-wrap gap-2">
                        {!data.paired && <Button disabled={busy} onClick={() => void changePairing(false)}>
                            {data.expires_at ? "Generate new code" : "Generate pairing code"}
                        </Button>}
                        <Button asChild variant="outline"><a href="/api/system/label-printer/download" download>Download Windows agent</a></Button>
                        {(data.paired || data.expires_at) && <Button disabled={busy} variant="outline" onClick={() => void changePairing(true)}>
                            {data.paired ? "Disconnect PC" : "Cancel code"}
                        </Button>}
                    </div>
                </>}
                {error && <p role="alert" className="text-destructive">{error}</p>}
            </CardContent>
        </Card>
    );
}
