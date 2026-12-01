"""Tutorial image decoding follows display size without sacrificing the original preview."""

import gc
import weakref

import pytest
from PyQt6.QtCore import QEvent, QUrl
from PyQt6.QtGui import QImage, QTextDocument
from PyQt6.QtWidgets import QDialog, QLabel

from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.ui.tutorial import create_tutorial_browser
from tests.support.qt import delete_qobjects, process_events


def _save_image(path, width, height):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(0x204060)
    assert image.save(str(path))
    return image.size()


def _inline(browser, url):
    return browser.document().resource(QTextDocument.ResourceType.ImageResource, url)


@pytest.mark.parametrize("dpr", [1.0, 1.75])
def test_tutorial_keeps_only_display_size_pixels_and_resizes_from_source(qapp, tmp_path, monkeypatch, dpr):
    original_size = _save_image(tmp_path / "picture.jpg", 1600, 900)
    path = tmp_path / "zh_CN.md"
    path.write_text("![test](picture.jpg)\n", encoding="utf-8")
    browser = create_tutorial_browser(ServiceRegistry(), path)
    url = QUrl("picture.jpg")
    try:
        monkeypatch.setattr(browser, "devicePixelRatioF", lambda: dpr)
        browser.resize(700, 550)
        browser.show()
        process_events(5)
        inline = _inline(browser, url)
        expected = browser.viewport().width() * 0.75 * dpr
        assert expected <= inline.width() < expected + 64
        assert abs(inline.height() - inline.width() * 900 / 1600) < 1
        assert inline.size() != original_size
        absolute = browser.document().baseUrl().resolved(url)
        assert _inline(browser, absolute).cacheKey() == inline.cacheKey()
        previous_width = inline.width()

        browser.resize(420, 550)
        process_events(5)
        inline = _inline(browser, url)
        assert inline.width() < previous_width
        assert len(browser.document()._images) == 1

        preview = browser._preview_image(url)
        assert preview.size() == original_size
        assert _inline(browser, url).cacheKey() == inline.cacheKey()
        previews = []

        def preview_exec(dialog):
            label = dialog.findChild(QLabel)
            assert not label.pixmap().isNull()
            previews.append(label)
            return 0

        monkeypatch.setattr(QDialog, "exec", preview_exec)
        browser._show_image(preview)
        assert len(previews) == 1 and previews[0].pixmap().isNull()
        assert _inline(browser, url).cacheKey() == inline.cacheKey()
    finally:
        delete_qobjects(browser)


def test_tutorial_reloads_on_dpi_change_and_discards_collapsed_images(qapp, tmp_path, monkeypatch):
    original_size = _save_image(tmp_path / "small.png", 40, 30)
    _save_image(tmp_path / "detail.jpg", 1600, 900)
    path = tmp_path / "zh_CN.md"
    path.write_text(
        "![small](small.png)\n\n:::collapse details\n![detail](detail.jpg)\n:::\n", encoding="utf-8"
    )
    browser = create_tutorial_browser(ServiceRegistry(), path)
    try:
        browser.resize(700, 550)
        browser.show()
        process_events(5)
        doc = browser.document()
        assert _inline(browser, QUrl("small.png")).size() == original_size  # No decoder upscaling.
        assert len(doc._images) == 1
        browser._link_clicked(QUrl("app://collapse/1"))
        process_events(5)
        assert len(doc._images) == 2
        url = QUrl("detail.jpg")
        monkeypatch.setattr(browser, "devicePixelRatioF", lambda: 1.0)
        browser.resize_images()
        narrow = _inline(browser, url).width()
        monkeypatch.setattr(browser, "devicePixelRatioF", lambda: 2.0)
        browser.event(QEvent(QEvent.Type.DevicePixelRatioChange))
        assert _inline(browser, url).width() > narrow
        browser._link_clicked(QUrl("app://collapse/1"))
        assert len(doc._images) == 1
    finally:
        delete_qobjects(browser)


def test_closing_tutorial_releases_cached_images(qapp, tmp_path):
    _save_image(tmp_path / "picture.jpg", 1000, 700)
    path = tmp_path / "zh_CN.md"
    path.write_text("![test](picture.jpg)\n", encoding="utf-8")

    def create_and_close():
        browser = create_tutorial_browser(ServiceRegistry(), path)
        document = browser.document()
        image = next(iter(document._images.values())).thumbnail
        references = tuple(map(weakref.ref, (browser, document, image)))
        delete_qobjects(browser)
        return references

    references = create_and_close()
    process_events(5)
    gc.collect()
    assert all(reference() is None for reference in references)
