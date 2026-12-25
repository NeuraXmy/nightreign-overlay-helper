"""Public contract for the shared frame-capture plugin."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QImage

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QWidget


class CaptureSetupApi:
    """Explicit, user-initiated capture setup, available before capture streams start."""

    def prompt_initial_setup(self, parent: QWidget) -> None:
        raise NotImplementedError


_HDR_GAMMA = 2.2
# Precompute the exact 256-entry uint8 gamma LUT once to avoid per-frame float32 allocations.
_HDR_LUT: np.ndarray = (np.power(np.arange(256, dtype=np.float32) / 255.0, 1.0 / _HDR_GAMMA) * 255).astype(
    np.uint8
)
_IS_LITTLE_ENDIAN = sys.byteorder == "little"
# Per-thread CLAHE instances because cv2.CLAHE.apply() is not guaranteed thread-safe across workers.
_CLAHE_LOCAL = threading.local()

# Direct QImage buffer formats -> (bytes_per_pixel, OpenCV conversion code or None for RGB copy).
_FAST_QIMAGE_FORMATS: dict[QImage.Format, tuple[int, int | None]] = {
    QImage.Format.Format_BGR888: (3, cv2.COLOR_BGR2RGB),
    QImage.Format.Format_RGB888: (3, None),
    QImage.Format.Format_RGBA8888: (4, cv2.COLOR_RGBA2RGB),
    QImage.Format.Format_RGBX8888: (4, cv2.COLOR_RGBA2RGB),
}
if _IS_LITTLE_ENDIAN:
    # On little-endian CPUs Qt stores 0xAARRGGBB / 0xFFRRGGBB in memory as [B, G, R, A/X].
    _FAST_QIMAGE_FORMATS[QImage.Format.Format_RGB32] = (4, cv2.COLOR_BGRA2RGB)
    _FAST_QIMAGE_FORMATS[QImage.Format.Format_ARGB32] = (4, cv2.COLOR_BGRA2RGB)
    _FAST_QIMAGE_FORMATS[QImage.Format.Format_ARGB32_Premultiplied] = (4, cv2.COLOR_BGRA2RGB)


@dataclass(frozen=True)
class FrameCaptured:
    """One shared snapshot published once for a capture tick.

    Treat ``image`` as read-only despite QImage's mutable API: the same object is delivered
    to multiple subscribers and exposed by ``latest_frame()``. For editing, use ``crop_rgb``
    or make a private ``QImage.copy()``. Publishers must own the backing pixels.

    ``hdr`` mirrors the shared "HDR image processing" setting at capture time. The image itself is left
    untouched: like the legacy app, each detector chooses its own processing (e.g. :func:`hdr_to_sdr`
    for template matching, raw pixels for colour sampling).
    """

    image: QImage
    captured_at: float
    hdr: bool = False
    capture_method: str | None = None


class CaptureApi:
    """Read the latest game frame or request a fresh capture.

    Consumers should normally subscribe to :class:`FrameCaptured`; this avoids every detector capturing and
    converting the same frame independently.
    """

    def latest_frame(self) -> FrameCaptured | None:
        raise NotImplementedError

    def collection_enabled(self) -> bool:
        """Whether the user has enabled shared screenshot collection."""
        return True

    def request_frame(self, callback: Callable[[FrameCaptured | None], None]) -> None:
        """Invoke ``callback`` on the GUI thread with a fresh frame or ``None`` if unavailable."""
        raise NotImplementedError

    def acquire_stream(self, owner: str) -> None:
        """Request periodic shared frames under ``owner`` until :meth:`release_stream` is called."""
        raise NotImplementedError

    def release_stream(self, owner: str) -> None:
        """Release one periodic-frame request made under ``owner``."""
        raise NotImplementedError

    def hdr_enabled(self) -> bool:
        """Current shared "HDR image processing" setting, for features that keep separate HDR settings."""
        raise NotImplementedError

    def game_client_rect(self) -> QRect | None:
        """Current visible game client in global physical pixels, independent of capture mode.

        Unavailable games, minimized windows and unsupported platforms return ``None``. This query
        does not acquire a stream or capture the screen; it is also usable before the first frame.
        """
        return None

    def capture_status(self) -> str:
        """Return ``inactive``, ``waiting`` or ``running`` for the shared capture stream."""
        return "inactive"

    def capture_method(self) -> str | None:
        """Name of the selected capture method while a frame is being captured."""
        return None


def make_frame(image: QImage, *, hdr: bool = False, capture_method: str | None = None) -> FrameCaptured:
    """Detach the image from any native capture buffer before sharing it."""
    return FrameCaptured(image.copy(), time.monotonic(), hdr, capture_method)


def _get_clahe() -> cv2.CLAHE:
    """Return a reusable per-thread CLAHE operator matching the legacy parameters."""
    clahe = getattr(_CLAHE_LOCAL, "clahe", None)
    if clahe is None:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        _CLAHE_LOCAL.clahe = clahe
    return clahe


def _crop_rgb_qt_fallback(frame: QImage, region: QRect) -> np.ndarray:
    """Fallback crop via Qt format conversion for uncommon or translucent premultiplied formats."""
    crop = frame.copy(region).convertToFormat(QImage.Format.Format_RGB888)
    ptr = crop.constBits()
    ptr.setsize(crop.sizeInBytes())
    # Rows are padded to 4-byte boundaries, so slice each scanline before splitting channels.
    rows = np.frombuffer(ptr, np.uint8).reshape(crop.height(), crop.bytesPerLine())
    return rows[:, : crop.width() * 3].reshape(crop.height(), crop.width(), 3).copy()


def _qimage_roi_view(frame: QImage, region: QRect, channels: int) -> np.ndarray | None:
    """Return a zero-copy ``(h, w, channels)`` view into ``frame``, or ``None`` if unsafe.

    Uses ``constBits()`` so implicitly shared ``FrameCaptured.image`` snapshots never trigger
    a full-frame copy-on-write detach. The returned array borrows ``frame``'s buffer and must
    be copied or colour-converted before returning to callers.
    """
    stride = frame.bytesPerLine()
    size = frame.sizeInBytes()
    ptr = frame.constBits()
    if ptr is None or stride < frame.width() * channels or size < frame.height() * stride:
        return None
    ptr.setsize(size)
    # QImage scanlines are padded to 4-byte boundaries; slice within the full stride first.
    rows = np.frombuffer(ptr, dtype=np.uint8, count=frame.height() * stride).reshape(frame.height(), stride)
    x, y, width, height = region.x(), region.y(), region.width(), region.height()
    return rows[y : y + height, x * channels : (x + width) * channels].reshape(height, width, channels)


def crop_rgb(frame: QImage, region: QRect | None = None) -> np.ndarray | None:
    """Copy ``region`` (default: the whole image) of ``frame`` into an ``(h, w, 3)`` uint8 RGB array.

    The part outside the frame is dropped; ``None`` is returned when nothing remains.
    """
    # Capture images carry their physical desktop origin, including negative monitor coordinates.
    region = frame.rect() if region is None else region.translated(-frame.offset()).intersected(frame.rect())
    if region.isEmpty():
        return None
    fmt = frame.format()
    spec = _FAST_QIMAGE_FORMATS.get(fmt)
    if spec is None:
        return _crop_rgb_qt_fallback(frame, region)
    channels, cv_code = spec
    roi = _qimage_roi_view(frame, region, channels)
    if roi is None:
        return _crop_rgb_qt_fallback(frame, region)
    if fmt == QImage.Format.Format_ARGB32_Premultiplied and int(roi[:, :, 3].min()) < 255:
        # Translucent premultiplied pixels require Qt's un-premultiplication to match RGB888 output.
        return _crop_rgb_qt_fallback(frame, region)
    if cv_code is None:
        # Always detach an owned C-contiguous copy so callers may mutate freely after returning.
        return np.array(roi, copy=True, order="C")
    # OpenCV accepts non-contiguous strided views directly and writes a fresh contiguous RGB array.
    return cv2.cvtColor(roi, cv_code)


def hdr_to_sdr(image: np.ndarray) -> np.ndarray:
    """Legacy gamma tone mapping for uint8 RGB/BGR pixels captured in an HDR colour space."""
    if image.dtype == np.uint8:
        if image.size == 0:
            return image.copy()
        # cv2.LUT is SIMD-accelerated and bit-exact with the float32 formula for 0..255,
        # but drops a trailing singleton axis on (H, W, 1) arrays; fall back to NumPy indexing there.
        if image.ndim == 2 or (image.ndim == 3 and 2 <= image.shape[2] <= 4):
            return cv2.LUT(image, _HDR_LUT)
        return _HDR_LUT[image]
    return (np.power(image.astype(np.float32) / 255.0, 1.0 / _HDR_GAMMA) * 255).astype(np.uint8)


def resize_to_height(image: np.ndarray, height: int) -> np.ndarray:
    """Scale to ``height`` keeping the aspect ratio, like the legacy ``resize_by_height_keep_aspect_ratio``.

    Downscaling uses area averaging, the closest OpenCV match to the legacy anti-aliased PIL LANCZOS filter.
    """
    width = max(1, int(image.shape[1] * height / image.shape[0]))
    interpolation = cv2.INTER_AREA if image.shape[0] > height else cv2.INTER_LANCZOS4
    return cv2.resize(image, (width, height), interpolation=interpolation)


def normalize_image(image: np.ndarray) -> np.ndarray:
    """Legacy map HDR normalization: LAB luminance CLAHE, without altering the shared frame."""
    if image.size == 0:
        return image.copy()
    # cvtColor allocates a fresh local LAB buffer; mutating ``lab`` in-place never touches ``image``.
    lab = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
    luminance = cv2.extractChannel(lab, 0)
    cv2.insertChannel(_get_clahe().apply(luminance), lab, 0)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB, dst=lab)
