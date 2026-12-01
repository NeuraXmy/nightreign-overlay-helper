"""Crystal sprites preserve the layout and share small graphics across candidates."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QWidget

from nightreign_overlay.plugins.map_detect.crystal_layout import CrystalLayoutLayer
from tests.support.qt import delete_qobjects


def _render(layer):
    image = QImage(layer.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    layer.render(image, flags=QWidget.RenderFlag.DrawChildren)
    return image


def test_crystals_render_at_scaled_positions_and_only_load_small_sprites(qapp):
    host = QWidget()
    layer = CrystalLayoutLayer(lambda key: key.rsplit(".", 1)[-1], host)
    try:
        assert layer.count == 5
        assert not layer._sprites and layer.isHidden()
        layer.resize(990, 600)
        layer.set_layout(0)
        image = _render(layer)
        # Point 21 is present in layout 0 and absent in layout 2, far from other points and the legend.
        x, y = round(0.8252 * layer.width()), round(0.4614 * layer.height())
        assert image.pixelColor(x, y).alpha() > 0
        assert image.pixelColor(0, 0).alpha() == 0
        layer.set_layout(2)
        assert _render(layer).pixelColor(x, y).alpha() == 0
        legend = layer._legends[37]
        layer.set_layout(3)
        assert layer._legends[37] is legend
        for _pos, pixmap in layer._legends.values():
            assert 0 < pixmap.height() < 110 and pixmap.width() < 750
        layer.set_layout(None)
        assert layer.isHidden()
    finally:
        delete_qobjects(host)
