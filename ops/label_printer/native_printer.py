"""Brother 4 x 6 output via Windows GDI, adapted from the workstation's native agent."""
from contextlib import contextmanager, suppress
import re

import pymupdf
from PIL import Image, ImageOps


def installed_printers():
    import win32print

    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    queues = win32print.EnumPrinters(flags, None, 2)
    return sorted({
        q["pPrinterName"] for q in queues
        if re.search(r"QL[- ]?1110NWB", f"{q['pPrinterName']} {q['pDriverName']}", re.I)
    })


def stock(dc, caps):
    dpi = (dc.GetDeviceCaps(caps.LOGPIXELSX), dc.GetDeviceCaps(caps.LOGPIXELSY))
    physical = (dc.GetDeviceCaps(caps.PHYSICALWIDTH), dc.GetDeviceCaps(caps.PHYSICALHEIGHT))
    if min(dpi) <= 0:
        raise RuntimeError("The Brother driver reported an invalid resolution.")
    width, height = (pixels / resolution for pixels, resolution in zip(physical, dpi))
    if not (3.85 <= width <= 4.4 and 5.85 <= height <= 6.75):
        raise RuntimeError(
            f"Windows reports {width:.2f} x {height:.2f} inches. Select the loaded 4 x 6 "
            "portrait stock in the Brother printing preferences."
        )
    return dpi, physical


@contextmanager
def printer_dc(printer):
    import win32con
    import win32ui

    if printer not in installed_printers():
        raise RuntimeError("The selected Brother QL-1110NWB is unavailable. Check Windows or run SETUP.cmd.")
    dc = win32ui.CreateDC()
    dc.CreatePrinterDC(printer)
    try:
        dpi, physical = stock(dc, win32con)
        yield dc, win32con, dpi, physical
    finally:
        dc.DeleteDC()


def check_printer(printer):
    with printer_dc(printer):
        pass


def render(content, dpi):
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        if pdf.is_encrypted or len(pdf) != 1 or not pdf.is_pdf:
            raise RuntimeError("Expected a single, unlocked label page.")
        page = pdf[0]
        if abs(page.rect.width - 288) > 0.1 or abs(page.rect.height - 432) > 0.1:
            raise RuntimeError("Expected a prepared 4 x 6 label PDF.")
        # Rasterize once at true printer resolution, including asymmetric DPI.
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(dpi[0] / 72, dpi[1] / 72),
            colorspace=pymupdf.csRGB, alpha=False,
        )
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def placement(image, physical, offset, printable):
    ink = ImageOps.invert(image.convert("L")).getbbox()
    if not ink:
        raise RuntimeError("The label is blank.")
    # GDI draws relative to the printable area. Preserve scale and shift only
    # within the PDF's white margins if the driver has asymmetric offsets.
    origin = []
    for i in range(2):
        if ink[i + 2] - ink[i] > printable[i]:
            raise RuntimeError("The artwork would be clipped. Check the Brother driver and stock size.")
        centered = round((physical[i] - image.size[i]) / 2) - offset[i]
        origin.append(max(-ink[i], min(centered, printable[i] - ink[i + 2])))
    x, y = origin
    return x, y, x + image.width, y + image.height


def print_pdf(printer, content, title, before_spool):
    from PIL import ImageWin

    with printer_dc(printer) as (dc, caps, dpi, physical):
        offset = (dc.GetDeviceCaps(caps.PHYSICALOFFSETX), dc.GetDeviceCaps(caps.PHYSICALOFFSETY))
        size = (dc.GetDeviceCaps(caps.HORZRES), dc.GetDeviceCaps(caps.VERTRES))
        image = render(content, dpi)
        rect = placement(image, physical, offset, size)
        dib = ImageWin.Dib(image)
        before_spool()
        dc.StartDoc(title)
        try:
            dc.StartPage()
            dib.draw(dc.GetHandleOutput(), rect)
            dc.EndPage()
            dc.EndDoc()
        except BaseException:
            with suppress(Exception):
                dc.AbortDoc()
            raise


def test_page():
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=288, height=432)
        page.draw_rect((14, 14, 274, 418))
        page.insert_text((30, 65), "TECHHUB PRINT TEST", fontsize=19)
        page.insert_text((30, 101), "4 x 6 inches   /   Portrait", fontsize=13)
        page.insert_text((30, 132), "All four borders should be visible.", fontsize=12)
        page.draw_line((30, 192), (102, 192), width=2)
        page.insert_text((30, 213), "This line should measure one inch.", fontsize=12)
        return pdf.tobytes()
