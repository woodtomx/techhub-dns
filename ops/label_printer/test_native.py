"""Run from ops/label_printer with pytest, without a Windows queue."""
from unittest.mock import Mock

import pytest
import pymupdf
from PIL import Image

import label_agent
import native_printer


def test_test_page_prints_at_actual_size_with_different_x_and_y_dpi():
    data = native_printer.test_page()
    image = native_printer.render(data, (300, 600))
    assert image.size == (1200, 3600)
    assert native_printer.placement(image, (1220, 3840), (15, 42), (1185, 3700)) == (-5, 78, 1195, 3678)


def test_do_not_clip_ink_or_print_wrong_stock():
    with pytest.raises(RuntimeError, match="clipped"):
        native_printer.placement(Image.new("L", (1200, 1800), 0), (1200, 1800), (25, 0), (1150, 1800))
    dc = Mock()
    dc.GetDeviceCaps.side_effect = [300, 300, 2550, 3300]
    with pytest.raises(RuntimeError, match="portrait"):
        native_printer.stock(dc, Mock())
    with pymupdf.open() as document:
        document.new_page(width=612, height=792)
        with pytest.raises(RuntimeError, match="prepared"):
            native_printer.render(document.tobytes(), (300, 300))


def test_never_print_a_picklist(monkeypatch):
    output = Mock()
    monkeypatch.setattr(native_printer, "print_pdf", output)
    with pytest.raises(RuntimeError, match="unexpected job"):
        label_agent.process(Mock(), "Brother", {"document_type": "picklist"})
    output.assert_not_called()


def test_interrupted_windows_submission_stops_without_claiming_again(tmp_path, monkeypatch):
    monkeypatch.setattr(label_agent, "RECEIPT", tmp_path / "receipt.json")

    def interrupt(printer, content, name, before):
        before()
        raise OSError("Interrupted")

    monkeypatch.setattr(native_printer, "print_pdf", interrupt)
    session = Mock()
    with pytest.raises(OSError):
        label_agent.process(session, "Brother", {
            "id": str(label_agent.uuid.uuid4()), "document_type": "shipping_label", "pdf": "YWJj",
        })
    with pytest.raises(RuntimeError, match="physical output"):
        label_agent.resume(session)
    session.post.assert_not_called()


def test_only_brother_label_queue_is_offered(monkeypatch):
    import sys

    module = Mock(PRINTER_ENUM_LOCAL=2, PRINTER_ENUM_CONNECTIONS=4)
    module.EnumPrinters.return_value = [
        {"pPrinterName": "Office", "pDriverName": "Brother MFC-L2750DW series"},
        {"pPrinterName": "Labels", "pDriverName": "Brother QL-1110NWB"},
    ]
    monkeypatch.setitem(sys.modules, "win32print", module)
    assert native_printer.installed_printers() == ["Labels"]
