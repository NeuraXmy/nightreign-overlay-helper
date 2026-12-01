"""Shared presentation for Markdown rendered in the UI."""

from dataclasses import dataclass
from math import ceil

from PyQt6.QtCore import QEvent, QSize, Qt, QUrl
from PyQt6.QtGui import (
    QColor,
    QImage,
    QImageReader,
    QMouseEvent,
    QPalette,
    QPixmap,
    QResizeEvent,
    QTextBlockFormat,
    QTextCursor,
    QTextDocument,
)
from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout
from qfluentwidgets import TextBrowser, isDarkTheme, qconfig

MARKDOWN_STYLE_SHEET = """
body {
    line-height: 150%;
}
p {
    margin-top: 0;
    margin-bottom: 12px;
}
h1 {
    font-size: 1.8em;
    margin-top: 20px;
    margin-bottom: 14px;
}
h2 {
    font-size: 1.5em;
    margin-top: 20px;
    margin-bottom: 12px;
}
h3 {
    font-size: 1.25em;
    margin-top: 16px;
    margin-bottom: 10px;
}
h4, h5, h6 {
    margin-top: 14px;
    margin-bottom: 8px;
}
ul, ol {
    margin-top: 4px;
    margin-bottom: 12px;
}
li {
    margin-bottom: 5px;
}
blockquote {
    margin-top: 12px;
    margin-bottom: 12px;
}
"""


@dataclass
class _InlineImage:
    original_size: QSize
    thumbnail: QImage
    pixel_width: int


class _ThumbnailDocument(QTextDocument):
    """Own at most one decoded thumbnail per local image, independent of Qt's file cache."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.pixel_width = 128
        self._images: dict[str, _InlineImage] = {}

    def local_path(self, url: QUrl) -> str:
        return self.baseUrl().resolved(url).toLocalFile()

    def loadResource(self, type_: int, url: QUrl):
        if type_ == QTextDocument.ResourceType.ImageResource.value and (path := self.local_path(url)):
            # Returning our image directly bypasses QTextDocument's full-size local file loader.
            return self._image(path).thumbnail
        return super().loadResource(type_, url)

    def _image(self, path: str) -> _InlineImage:
        cached = self._images.get(path)
        if cached is not None:
            pixel_width = min(cached.original_size.width(), self.pixel_width)
            if cached.pixel_width == pixel_width:
                return cached
        reader = QImageReader(path)
        original = reader.size()
        pixel_width = min(original.width(), self.pixel_width)
        image = QImage()
        if original.isValid() and pixel_width > 0:
            scaled = QSize(pixel_width, max(1, round(pixel_width * original.height() / original.width())))
            if scaled != original:
                reader.setScaledSize(scaled)
            image = reader.read()
        cached = _InlineImage(original, image, pixel_width)
        self._images[path] = cached
        return cached

    def original_size(self, path: str) -> QSize:
        image = self._image(path)
        return image.original_size if not image.thumbnail.isNull() else QSize()

    def keep_images(self, paths: set[str]) -> None:
        for path in self._images.keys() - paths:
            del self._images[path]


class MarkdownTextBrowser(TextBrowser):
    """Text browser whose Markdown document follows the available viewport width."""

    def __init__(self, parent=None, *, inline_thumbnails: bool = False) -> None:
        super().__init__(parent)
        if inline_thumbnails:
            document = _ThumbnailDocument(self)
            document.setDefaultFont(self.document().defaultFont())
            self.setDocument(document)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setLineWrapMode(self.LineWrapMode.WidgetWidth)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.document().setTextWidth(max(0, self.viewport().width()))
        self._resize_images()

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and isinstance(
            self.document(), _ThumbnailDocument
        ):
            self._resize_images()
        return result

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            image = self._image_at(event.position().toPoint())
            if image is not None:
                self._show_image(image)
                event.accept()
                return
        super().mousePressEvent(event)

    def _image_at(self, position):
        cursor = self.cursorForPosition(position)
        if not cursor.charFormat().isImageFormat():
            return None
        name = cursor.charFormat().toImageFormat().name()
        return self._preview_image(QUrl(name))

    def _preview_image(self, url: QUrl) -> QImage | None:
        document = self.document()
        if isinstance(document, _ThumbnailDocument) and (path := document.local_path(url)):
            original = QImageReader(path).read()
            if not original.isNull():
                return original
        image = document.resource(QTextDocument.ResourceType.ImageResource, url)
        return image if isinstance(image, QImage) and not image.isNull() else None

    def _show_image(self, image: QImage) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Image")
        label = QLabel(dialog)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        screen = dialog.screen().availableGeometry() if dialog.screen() else None
        dpr = dialog.devicePixelRatioF()
        max_width = screen.width() * 0.9 * dpr if screen else image.width()
        max_height = screen.height() * 0.9 * dpr if screen else image.height()
        preview = image.scaled(
            int(max_width),
            int(max_height),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        pixmap = QPixmap.fromImage(preview)
        pixmap.setDevicePixelRatio(dpr)
        label.setPixmap(pixmap)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label)
        dialog.resize(pixmap.deviceIndependentSize().toSize())
        try:
            dialog.exec()
        finally:
            # Closing the preview must release its pixmap even while deferred deletion is pending.
            label.clear()
            dialog.deleteLater()

    def _refresh_markdown_theme(self) -> None:
        _refresh_markdown_theme(self)

    def resize_images(self) -> None:
        self._resize_images()

    def _resize_images(self) -> None:
        width = self.viewport().width()
        if width <= 0:
            return
        document = self.document()
        target_width = width * 0.75
        thumbnail_paths: set[str] = set()
        if isinstance(document, _ThumbnailDocument):
            # Bucket in physical pixels so small live window resizes don't repeatedly decode JPEGs.
            document.pixel_width = max(64, ceil(target_width * self.devicePixelRatioF() / 64) * 64)
        resized = False
        block = document.begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid() and fragment.charFormat().isImageFormat():
                    image_format = fragment.charFormat().toImageFormat()
                    url = QUrl(image_format.name())
                    original_size = QSize()
                    if isinstance(document, _ThumbnailDocument) and (path := document.local_path(url)):
                        thumbnail_paths.add(path)
                        original_size = document.original_size(path)
                    else:
                        resource = document.resource(QTextDocument.ResourceType.ImageResource, url)
                        if isinstance(resource, (QImage, QPixmap)) and not resource.isNull():
                            original_size = resource.size()
                    if original_size.isValid() and not original_size.isEmpty():
                        target_height = target_width * original_size.height() / original_size.width()
                        image_format.setWidth(target_width)
                        image_format.setHeight(target_height)
                        cursor = QTextCursor(document)
                        cursor.setPosition(fragment.position())
                        cursor.movePosition(
                            QTextCursor.MoveOperation.NextCharacter,
                            QTextCursor.MoveMode.KeepAnchor,
                            fragment.length(),
                        )
                        cursor.setCharFormat(image_format)
                        resized = True
                iterator += 1
            block = block.next()
        if isinstance(document, _ThumbnailDocument):
            document.keep_images(thumbnail_paths)
        if resized:
            # Image edits can leave later blocks without a layout in Qt's lazy
            # layout cache. Invalidate the whole document after resizing them.
            document.markContentsDirty(0, document.characterCount())


def configure_markdown_browser(browser: TextBrowser) -> None:
    """Apply readable spacing to a Markdown-capable text browser."""

    browser.document().setDefaultStyleSheet(_markdown_style_sheet())
    _refresh_markdown_theme(browser)
    if not getattr(browser, "_markdown_theme_connected", False):
        if isinstance(browser, MarkdownTextBrowser):
            # A bound QObject slot is disconnected on deletion; a closure would keep the
            # browser, its Python document, and its cached images alive after the page closes.
            qconfig.themeChangedFinished.connect(browser._refresh_markdown_theme)
        else:
            qconfig.themeChangedFinished.connect(lambda: _refresh_markdown_theme(browser))
        browser._markdown_theme_connected = True
    document = browser.document()
    block = document.begin()
    while block.isValid():
        format_ = QTextBlockFormat(block.blockFormat())
        format_.setLineHeight(150, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        contains_image = False
        fragment_iterator = block.begin()
        fragment_format = None
        while not fragment_iterator.atEnd():
            candidate = fragment_iterator.fragment()
            if candidate.isValid():
                fragment_format = candidate
                contains_image = candidate.charFormat().isImageFormat()
                break
            fragment_iterator += 1
        font = (
            fragment_format.charFormat().font() if fragment_format is not None else block.charFormat().font()
        )
        font_size = font.pointSizeF()
        if font_size <= 0:
            font_size = float(font.pixelSize())
        if contains_image:
            format_.setLineHeight(100, QTextBlockFormat.LineHeightTypes.SingleHeight.value)
            format_.setTopMargin(0)
            format_.setBottomMargin(10)
        elif font_size >= 26:
            format_.setTopMargin(20)
            format_.setBottomMargin(14)
        elif font_size >= 20:
            format_.setTopMargin(18)
            format_.setBottomMargin(12)
        elif font_size >= 16:
            format_.setTopMargin(14)
            format_.setBottomMargin(10)
        else:
            format_.setBottomMargin(max(format_.bottomMargin(), 10))
        cursor = QTextCursor(block)
        cursor.setBlockFormat(format_)
        block = block.next()
    if isinstance(browser, MarkdownTextBrowser):
        browser.resize_images()


def _markdown_style_sheet() -> str:
    link = "#b8ddff" if isDarkTheme() else "#0067c0"
    visited = "#d3b3ff" if isDarkTheme() else "#6f42c1"
    return MARKDOWN_STYLE_SHEET + (f"\na:link {{ color: {link}; }}\na:visited {{ color: {visited}; }}")


def _refresh_markdown_theme(browser: TextBrowser) -> None:
    palette = browser.palette()
    palette.setColor(QPalette.ColorRole.Link, QColor("#b8ddff" if isDarkTheme() else "#0067c0"))
    palette.setColor(QPalette.ColorRole.LinkVisited, QColor("#d3b3ff" if isDarkTheme() else "#6f42c1"))
    browser.setPalette(palette)
    browser.document().setDefaultStyleSheet(_markdown_style_sheet())
