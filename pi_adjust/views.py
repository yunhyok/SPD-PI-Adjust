"""Interactive impedance plot and physical XY view."""

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import QToolTip, QWidget

COLORS = ("#72b6ff", "#48d3bb", "#ffba71", "#ce9bff", "#fc879c", "#dbdb7a", "#9fbcff", "#9bd684")
CENTER = Qt.AlignmentFlag.AlignCenter
BG = "#15181d"


def ticks(lo, hi, pixels):
    if hi - lo < 1.2:
        low, high = 10**lo, 10**hi
        raw = (high - low) / max(2, pixels / 68)
        factor = 10 ** math.floor(math.log10(raw))
        step = next(s for s in (1, 2, 2.5, 5, 10) if s * factor >= raw) * factor
        last = -1000
        for value in np.arange(math.ceil(low / step) * step, high, step):
            x = math.log10(value)
            if (x - last) * pixels / (hi - lo) > 40:
                yield x, f"{value:.4g}"
                last = x
        return
    prev = -1000
    for power in range(math.floor(lo), math.ceil(hi) + 1):
        for base in (1, 2, 5):
            x = power + math.log10(base)
            if lo <= x <= hi and (x - prev) * pixels / (hi - lo) > 46:
                yield x, f"{10**x:.4g}"
                prev = x


class Sweep(QWidget):
    channel = None
    selected = -1
    actual = None
    focus = True
    index = 0

    def set_data(self, network, channel, targets, actual=None):
        self.network, self.channel, self.targets, self.actual = network, channel, targets, actual
        self.setMouseTracking(True)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG))
        if not self.channel or self.width() < 170 or self.height() < 110:
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(67, 32, self.width() - 91, self.height() - 74)
        hz = self.network.hz
        lines = []
        target = self.targets[self.index].mhz
        indices = [self.index] if self.focus else list(range(len(self.targets)))
        xs = [self.targets[j].mhz for j in indices]
        ys = list(self.channel.after[:, indices].flatten() * 1000)
        for i, r in enumerate(self.channel.rails):
            sweeps = [(hz, self.network.z[:, r.port.index])]
            if self.actual:
                net, idx = self.actual
                sweeps.append((net.hz, net.z[:, idx[r.port.net]]))
            for j, (freq, z) in enumerate(sweeps):
                valid = (freq > 0) & (abs(z) > 0)
                if self.focus:
                    hits = valid & (freq >= target * 1e6 / 1.45) & (freq <= target * 1e6 * 1.45)
                    if hits.sum() >= 2:
                        valid = hits
                    else:
                        middle = freq.searchsorted(target * 1e6)
                        valid[: max(0, middle - 1)] = False
                        valid[middle + 2 :] = False
                x, y = freq[valid] / 1e6, abs(z[valid]) * 1000
                if len(x):
                    lines.append((i, j, x, y))
                    xs.extend((min(x), max(x)))
                    ys.extend((min(y), max(y)))
        ys = [v for v in ys if v > 0]
        if not ys:
            return
        xmin, xmax = math.log10(min(xs)), math.log10(max(xs))
        ymin, ymax = math.log10(min(ys)), math.log10(max(ys))
        if xmax - xmin < 0.05:
            xmin, xmax = xmin - 0.2, xmax + 0.2
        pad = max(0.07, (ymax - ymin) * 0.08)
        ymin, ymax = ymin - pad, ymax + pad
        self.scale_info = (area, xmin, xmax)

        def X(x):
            return area.left() + (x - xmin) * area.width() / (xmax - xmin)

        def Y(y):
            return area.bottom() - (y - ymin) * area.height() / (ymax - ymin)

        p.setFont(QFont(self.font().family(), 9))
        for x, label in ticks(xmin, xmax, area.width()):
            a = X(x)
            p.setPen(QColor("#333c47"))
            p.drawLine(QPointF(a, area.top()), QPointF(a, area.bottom()))
            p.setPen(QColor("#bbc8d7"))
            p.drawText(QRectF(a - 25, area.bottom() + 3, 50, 18), CENTER, label)
        for y, label in ticks(ymin, ymax, area.height()):
            a = Y(y)
            p.setPen(QColor("#333c47"))
            p.drawLine(QPointF(area.left(), a), QPointF(area.right(), a))
            p.setPen(QColor("#bbc8d7"))
            p.drawText(
                QRectF(1, a - 9, 60, 18),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        p.drawText(QRectF(4, 4, 80, 20), CENTER, "|Zii|  mΩ")
        p.drawText(QRectF(area.left(), self.height() - 21, area.width(), 18), CENTER, "주파수  (MHz)")
        for j in indices:
            t = self.targets[j]
            a = X(math.log10(t.mhz))
            p.setPen(QPen(QColor("#8c96a7"), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(a, area.top()), QPointF(a, area.bottom()))
        for i, j, x, y in lines:
            color = QColor(COLORS[i % len(COLORS)])
            if self.selected not in (-1, i):
                color.setAlpha(95)
            pen = QPen(color, 2.5 if i == self.selected else 1.7)
            if j:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            points = QPolygonF([QPointF(a, b) for a, b in zip(X(np.log10(x)), Y(np.log10(y)))])
            p.drawPolyline(points)
            if len(points) == 1:
                p.drawEllipse(points[0], 2, 2)
        for i, r in enumerate(self.channel.rails):
            color = QColor(COLORS[i % len(COLORS)])
            p.setPen(QPen(color, 2))
            p.setBrush(QColor(BG))
            for j in indices:
                t, v = self.targets[j], self.channel.after[i, j]
                if v <= 0:
                    continue
                a, b = X(math.log10(t.mhz)), Y(math.log10(v * 1000))
                y0 = self.channel.before[i, j]
                if y0 > 0:
                    start = Y(math.log10(y0 * 1000))
                    p.drawEllipse(QPointF(a, start), 2.4, 2.4)
                    p.drawLine(QPointF(a, start), QPointF(a, b))
                p.drawPolygon(
                    QPolygonF(
                        [QPointF(a - 5, b), QPointF(a, b - 5), QPointF(a + 5, b), QPointF(a, b + 5)]
                    )
                )
        p.setPen(QColor("#c8d2e2"))
        caption = "실선  원본     ◇  제거 후 예상" + ("     파선  재해석" if self.actual else "")
        p.drawText(
            QRectF(88, 3, self.width() - 100, 21),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            caption,
        )

    def mouseMoveEvent(self, event):
        if not self.channel or not hasattr(self, "scale_info"):
            return
        area, xmin, xmax = self.scale_info
        if not area.contains(event.position()):
            return
        freq = 1e6 * 10 ** (xmin + (event.position().x() - area.left()) * (xmax - xmin) / area.width())
        k = np.argmin(abs(self.network.hz - freq))
        lines = [f"{self.network.hz[k] / 1e6:.6g} MHz"]
        for rail in self.channel.rails:
            v = abs(self.network.z[k, rail.port.index]) * 1000
            lines.append(f"SITE {rail.port.site}   {v:.4f} mΩ")
        QToolTip.showText(event.globalPosition().toPoint(), "\n".join(lines), self)


class LayoutView(QWidget):
    picked = Signal(str)
    toggle = Signal(str)
    origin = None
    selected = ""
    channel = None
    layer = ""
    zoom = 1.0
    start = None

    def set_data(self, board, channel, site=""):
        self.channel = channel
        self.caps = []
        self.pads = []
        self.paths = {}
        self.selected = ""
        for i, rail in enumerate(channel.rails):
            if site and site != rail.port.site:
                continue
            self.caps.extend((c, i) for c in rail.caps)
            self.pads.extend((QPointF(x, y), i) for x, y in board.pads.get(rail.port.net, ()))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.fit()

    def set_artwork(self, artwork):
        self.paths = {}
        for s in artwork.shapes:
            key = (s.layer, s.negative, s.width if s.kind == "trace" else 0.0)
            if key not in self.paths:
                self.paths[key] = QPainterPath()
                self.paths[key].setFillRule(Qt.FillRule.WindingFill)
            path = self.paths[key]
            if s.kind == "circle":
                path.addEllipse(QPointF(*s.points[0]), s.width / 2, s.width / 2)
            elif s.kind == "trace":
                path.moveTo(*s.points[0])
                path.lineTo(*s.points[1])
            else:
                path.addPolygon(QPolygonF([QPointF(x, y) for x, y in s.points]))
                path.closeSubpath()
        self.fit()

    def fit(self):
        xy = [(c.x, c.y) for c, _ in self.caps] + [(pt.x(), pt.y()) for pt, _ in self.pads]
        for path in self.paths.values():
            r = path.boundingRect()
            xy.extend([(r.left(), r.top()), (r.right(), r.bottom())])
        if xy:
            (l, b), (r, t) = np.min(xy, axis=0), np.max(xy, axis=0)
            self.bounds = QRectF(l - 0.5, b - 0.5, r - l + 1, t - b + 1)
        else:
            self.bounds = QRectF(-1, -1, 2, 2)
        self.origin = self.bounds.center()
        self.zoom = 1
        self.update()

    def transform(self):
        s = (
            max(
                1,
                min(
                    (self.width() - 38) / self.bounds.width(),
                    (self.height() - 38) / self.bounds.height(),
                ),
            )
            * self.zoom
        )
        t = QTransform()
        t.translate(self.width() / 2, self.height() / 2)
        t.scale(s, -s)
        t.translate(-self.origin.x(), -self.origin.y())
        return t

    def focus_ref(self, ref, center=False):
        self.selected = ref
        if center:
            for c, _ in self.caps:
                if c.ref == ref:
                    self.origin = QPointF(c.x, c.y)
                    self.zoom = max(self.zoom, min(100, self.bounds.width() / 4))
                    break
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG))
        if not self.channel:
            return
        if not self.pads and not self.caps and not self.paths:
            p.setPen(QColor("#cad3de"))
            p.drawText(self.rect(), CENTER, "이 NET의 좌표를 확인할 수 없습니다.")
            return
        tf = self.transform()
        s = tf.m11()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setTransform(tf)
        step = 10 ** math.floor(math.log10(90 / s))
        if step * s < 28:
            step *= 5
        color = QColor("#242c35")
        p.setPen(QPen(color, 0))
        world = tf.inverted()[0].mapRect(QRectF(self.rect()))
        for x in np.arange(math.floor(world.left() / step) * step, world.right(), step):
            p.drawLine(QPointF(x, world.top()), QPointF(x, world.bottom()))
        for y in np.arange(math.floor(world.top() / step) * step, world.bottom(), step):
            p.drawLine(QPointF(world.left(), y), QPointF(world.right(), y))
        for (layer, negative, width), path in sorted(self.paths.items()):
            if self.layer and layer != self.layer:
                continue
            fill = QColor(BG if negative else ("#42727f" if width else "#294250"))
            p.setPen(QPen(fill, width) if width else Qt.PenStyle.NoPen)
            p.setBrush(Qt.BrushStyle.NoBrush if width else fill)
            p.drawPath(path)
        p.resetTransform()
        p.setFont(QFont(self.font().family(), 9))
        for pt, i in self.pads:
            a = tf.map(pt)
            p.setBrush(QColor(COLORS[i % len(COLORS)]))
            p.setPen(QPen(QColor("#e2efff"), 1))
            w = max(3, min(10, s * 0.058))
            p.drawRect(QRectF(a.x() - w, a.y() - w, w * 2, w * 2))
        for c, i in self.caps:
            a = tf.map(QPointF(c.x, c.y))
            b = tf.map(QPointF(c.gx, c.gy)) if c.gx is not None and c.gy is not None else a
            rad = max(2.6, min(7, s * 0.075))
            changed = c.ref in self.channel.removed
            color = QColor("#ff8585" if changed else ("#5fdaa9" if c.active else "#929bad"))
            p.setPen(QPen(color, max(2, rad), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(a, b)
            p.setPen(QPen(color, 1.5))
            p.setBrush(QColor(BG))
            p.drawEllipse(b, rad, rad)
            p.setBrush(color if c.active else QColor(BG))
            p.drawEllipse(a, rad, rad)
            center = (a + b) / 2
            if changed or not c.active:
                for d in (-1, 1):
                    p.setPen(QPen(QColor(BG), 4))
                    p.drawLine(center + QPointF(-5, -5 * d), center + QPointF(5, 5 * d))
                    p.setPen(QPen(color, 2))
                    p.drawLine(center + QPointF(-5, -5 * d), center + QPointF(5, 5 * d))
            if c.ref == self.selected:
                p.setPen(QPen(QColor("#fce279"), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(a, rad + 5, rad + 5)
                p.drawText(a + QPointF(11, -11), c.ref)
        if self.selected:
            for c, i in self.caps:
                if self.selected == c.ref:
                    a = tf.map(QPointF(c.x, c.y))
                    pads = [tf.map(pt) for pt, idx in self.pads if idx == i]
                    if pads:
                        p.setPen(QPen(QColor("#ffdc79"), 1.5, Qt.PenStyle.DashLine))
                        p.drawLine(
                            a, min(pads, key=lambda pt: math.hypot(pt.x() - a.x(), pt.y() - a.y()))
                        )
                    break
        p.fillRect(QRectF(8, self.height() - 32, 147, 26), QColor("#d615181d"))
        p.setPen(QPen(QColor("#e7edf5"), 2))
        p.drawLine(QPointF(14, self.height() - 18), QPointF(14 + step * s, self.height() - 18))
        p.drawText(QPointF(20 + step * s, self.height() - 13), f"{step:g} mm")

    def hit(self, pos):
        best = None
        distance = 11
        t = self.transform()
        for c, _ in self.caps:
            a = t.map(QPointF(c.x, c.y))
            b = t.map(QPointF(c.gx, c.gy)) if c.gx is not None else a
            v = b - a
            q = max(0, min(1, QPointF.dotProduct(pos - a, v) / max(1e-9, QPointF.dotProduct(v, v))))
            diff = pos - a - q * v
            d = math.hypot(diff.x(), diff.y())
            if d < distance:
                distance, best = d, c
        return best

    def wheelEvent(self, e):
        if not self.origin:
            return
        before = self.transform().inverted()[0].map(e.position())
        self.zoom = min(300, max(0.2, self.zoom * (1.25 if e.angleDelta().y() > 0 else 0.8)))
        self.origin += before - self.transform().inverted()[0].map(e.position())
        self.update()

    def mousePressEvent(self, e):
        if self.origin is not None:
            self.start = self.prev = e.position()

    def mouseMoveEvent(self, e):
        if self.start is not None:
            inv = self.transform().inverted()[0]
            self.origin += inv.map(self.prev) - inv.map(e.position())
            self.prev = e.position()
            self.update()
        elif self.channel:
            c = self.hit(e.position())
            if c:
                state = (
                    "제거 예정" if c.ref in self.channel.removed else ("장착" if c.active else "비활성")
                )
                QToolTip.showText(
                    e.globalPosition().toPoint(),
                    f"{c.ref}   {state}\n{c.net}   {c.part}\nX {c.x:.4f}  Y {c.y:.4f} mm",
                    self,
                )
            else:
                QToolTip.hideText()

    def mouseReleaseEvent(self, e):
        if self.start is not None and (self.start - e.position()).manhattanLength() < 4:
            c = self.hit(e.position())
            if c:
                self.picked.emit(c.ref)
        self.start = None

    def mouseDoubleClickEvent(self, e):
        if self.channel:
            c = self.hit(e.position())
            if c:
                self.toggle.emit(c.ref)
            else:
                self.fit()
