"""Dev shipping labels only. Windows printing works independently of the picklist agent."""
import base64
from contextlib import contextmanager
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import time
import uuid

import requests

import native_printer

PRODUCTION = False
MODE = "PRODUCTION" if PRODUCTION else "dev sandbox"
SITE = "https://techhub.pythonanywhere.com" if PRODUCTION else "https://dev-techhub.pythonanywhere.com"
BASE = SITE + "/api/system/print-agent/labels"
PREFIX = "production-" if PRODUCTION else ""
ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / (PREFIX + "brother.json")
KEY = ROOT / (PREFIX + "device.dpapi")
RECEIPT = ROOT / (PREFIX + "print-receipt.json")


class NotPaired(RuntimeError):
    pass


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def device_key(*, rotate=False):
    import win32crypt

    if KEY.exists() and not rotate:
        try:
            return win32crypt.CryptUnprotectData(KEY.read_bytes(), None, None, None, 1)[1].decode("ascii")
        except Exception as exc:
            raise RuntimeError("Use the Windows account that paired this printer. See READ-ME-FIRST.txt to move PCs.") from exc
    key = "ql1_" + secrets.token_hex(32)
    save(KEY, win32crypt.CryptProtectData(key.encode("ascii"), "TechHub label printer", None, None, None, 1))
    return key


@contextmanager
def single_instance():
    import msvcrt

    with (ROOT / "printer.lock").open("a+b") as lock:
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("This agent is already open. Use the existing window.") from exc
        yield


def setup():
    queues = native_printer.installed_printers()
    if not queues:
        raise RuntimeError("Windows has no QL-1110NWB queue. Install the Brother driver and run SETUP.cmd again.")
    selected = queues[0]
    if len(queues) > 1:
        for index, queue in enumerate(queues, 1):
            print(f"{index}. {queue}")
        number = input("Enter the number of the Brother label printer > ").strip()
        if not number.isdigit() or not 1 <= int(number) <= len(queues):
            raise RuntimeError("Select a listed printer number.")
        selected = queues[int(number) - 1]
    print("Using", selected)
    native_printer.check_printer(selected)
    if CONFIG.exists() and json.loads(CONFIG.read_text()).get("printer") != selected and KEY.exists():
        raise RuntimeError("Disconnect the old printer in TechHub Settings before using a fresh folder for another printer.")
    save(CONFIG, json.dumps({"printer": selected}).encode())
    print("Ready. Run PRINT-TEST-LABEL.cmd to check the roll before pairing.")


def post(session, path, payload=None):
    response = session.post(f"{BASE}/{path}", json=payload or {}, timeout=(10, 60), allow_redirects=False)
    if response.status_code in (401, 403):
        raise NotPaired("Pairing was declined. Generate a new pairing code in TechHub Settings.")
    if response.status_code == 404:
        raise RuntimeError("Printer pairing is unavailable. Check that the deployment finished.")
    if response.status_code == 409:
        raise RuntimeError("Print status needs review. Check Shipping and the Brother output before reprinting.")
    if response.status_code != 200 or not response.headers.get("Content-Type", "").startswith("application/json"):
        raise RuntimeError(f"Dev returned an unexpected reply (HTTP {response.status_code}). Check the deployment and network.")
    return response.json()


def pair(session, printer):
    print("In TechHub Settings > Overview > FedEx label printer, select Generate pairing code.")
    code = getpass.getpass("Enter the single-use code here (hidden) > ").strip().replace("-", "").upper()
    if not re.fullmatch(r"[A-F0-9]{20}", code):
        raise RuntimeError("Enter all five groups from the pairing code.")
    # Persist before the first request in case its response is lost. A new
    # pairing never reactivates an earlier, revoked device credential.
    session.headers["Authorization"] = "Bearer " + device_key(rotate=True)
    result = post(session, "pair", {"code": code, "pc": socket.gethostname(), "printer": printer})
    if result.get("paired") is not True:
        raise RuntimeError("Could not confirm pairing. Check TechHub Settings.")
    print("Paired. Waiting for FedEx labels.")


def record(job_id, stage):
    save(RECEIPT, json.dumps({"id": job_id, "stage": stage}).encode())


def finish_sent(session, job_id):
    # The server accepts repeat acknowledgements but never resends the PDF.
    if post(session, f"jobs/{job_id}/complete").get("success") is not True:
        raise RuntimeError("Check the label status in Shipping.")
    RECEIPT.unlink()
    print("Sent to the Windows queue and confirmed with TechHub. Check the Brother output.")


def process(session, printer, job):
    if job.get("document_type") != "shipping_label":
        raise RuntimeError("Received an unexpected job type. Nothing was printed.")
    job_id = str(uuid.UUID(job["id"]))
    if RECEIPT.exists():
        raise RuntimeError("Check the previous print before starting another label.")
    try:
        content = base64.b64decode(job["pdf"], validate=True)
        native_printer.print_pdf(
            printer, content, f"TechHub {MODE} " + job_id,
            lambda: record(job_id, "submitting"),
        )
    except Exception:
        if not RECEIPT.exists():  # A preflight failure never reached Windows.
            post(session, f"jobs/{job_id}/fail")
        else:
            print("Uncertain print. Check the Brother and Windows queue before any reprint.")
        raise
    record(job_id, "sent")
    finish_sent(session, job_id)


def resume(session):
    if not RECEIPT.exists():
        return
    receipt = json.loads(RECEIPT.read_text())
    job_id = str(uuid.UUID(receipt["id"]))
    if receipt["stage"] == "sent":
        print("Retrying the receipt only. The PDF will not be printed again.")
        finish_sent(session, job_id)
        return
    raise RuntimeError(f"Check the physical output for job {job_id} before restarting. See READ-ME-FIRST.txt.")


def run(printer):
    native_printer.check_printer(printer)
    print(f"TechHub {MODE} - FedEx labels only ({SITE})")
    print("PC", socket.gethostname(), " / Printer", printer)
    print(f"This prints ALL waiting {MODE} labels. Leave this window open. Ctrl+C stops it.")
    with requests.Session() as session:
        first = KEY.exists()
        if first:
            session.headers["Authorization"] = "Bearer " + device_key()
            resume(session)
        elif RECEIPT.exists():
            raise RuntimeError("Check the previous print in Shipping before pairing. See READ-ME-FIRST.txt.")
        else:
            pair(session, printer)
        while True:
            try:
                result = post(session, "claim-next")
            except NotPaired:
                if not first:
                    raise
                pair(session, printer)
                first = False
                continue
            except (requests.Timeout, requests.ConnectionError):
                print("Dev is unreachable. Retrying in 15 seconds.")
                time.sleep(15)
                continue
            if first:
                print("Connected to TechHub. Listening for FedEx labels.")
            first = False
            if result.get("failed_job_id"):
                print("A saved label could not be prepared. Review Download 4 x 6 label PDF in Shipping.")
            if result.get("waiting_for_confirmation"):
                print("The last label is awaiting confirmation. Check the printer and Shipping.")
            if result.get("job"):
                process(session, printer, result["job"])
            else:
                time.sleep(15)


def main(mode):
    if os.name != "nt":
        raise RuntimeError("Open the command files on the Windows print PC.")
    with single_instance():
        if mode == "setup":
            setup()
            return
        if not CONFIG.exists():
            raise RuntimeError("Run SETUP.cmd first.")
        printer = json.loads(CONFIG.read_text())["printer"]
        if mode == "test":
            native_printer.print_pdf(printer, native_printer.test_page(), "TechHub local test", lambda: None)
            print("Test sent to", printer, "- check all four borders and the one-inch line.")
        elif mode == "run":
            run(printer)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except KeyboardInterrupt:
        print("Stopped.")
    except Exception as exc:
        # Never log credentials, server payloads, or PDFs.
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__ + ". Check Windows, TechHub and READ-ME-FIRST.txt."
        print("Stopped.", message, file=sys.stderr)
        sys.exit(1)
