"""High-contrast production QR generator (PNG + SVG) for the permanent customer URL."""

from __future__ import annotations

import io

import qrcode
import qrcode.image.svg


def render_qr_png(target_url: str, *, box_size: int = 22, border: int = 4) -> bytes:
    """Render high-error-correction PNG bytes in deep emerald green on crisp white."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=box_size,
        border=border,
    )
    qr.add_data(target_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#123C2D", back_color="#FFFFFF")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_qr_svg(target_url: str, *, box_size: int = 20, border: int = 4) -> bytes:
    """Render scalable vector SVG QR code bytes."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=box_size,
        border=border,
    )
    qr.add_data(target_url)
    qr.make(fit=True)
    img = qr.make_image(
        image_factory=qrcode.image.svg.SvgPathImage,
        fill_color="#123C2D",
        back_color="#FFFFFF",
    )
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()
