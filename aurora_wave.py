"""Pure soft-glow Aurora backdrop using stretched and round RadialGradients."""

from __future__ import annotations

import random
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from models import Theme  # noqa: E402


def _hex_rgb(h: str) -> tuple[float, float, float]:
    s = h.lstrip("#")
    if len(s) != 6:
        return (0.3, 1.0, 0.76)
    return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)


class _GlowWisp:
    """Elliptical or circular RadialGradient glow drifting on a damped random walk."""

    def __init__(
        self,
        color: tuple[float, float, float],
        alpha: float,
        radius_ratio: float,
        stretch_x: float = 1.0,
        stretch_y: float = 1.0,
        home_x: float = 0.5,
        home_y: float = 0.5,
    ) -> None:
        self.color = color
        self.base_alpha = alpha
        self.alpha = alpha
        self.radius_ratio = radius_ratio
        self.stretch_x = stretch_x
        self.stretch_y = stretch_y
        self.home_x = home_x
        self.home_y = home_y
        self.x = max(0.05, min(0.95, home_x + random.uniform(-0.1, 0.1)))
        self.y = max(0.05, min(0.95, home_y + random.uniform(-0.1, 0.1)))
        self.vx = random.uniform(-0.004, 0.004)
        self.vy = random.uniform(-0.004, 0.004)
        self.va = 0.0

    def step(self) -> None:
        ax = random.uniform(-0.0014, 0.0014) - 0.0018 * (self.x - self.home_x)
        ay = random.uniform(-0.0014, 0.0014) - 0.0018 * (self.y - self.home_y)
        self.vx = (self.vx + ax) * 0.97
        self.vy = (self.vy + ay) * 0.97
        self.x = max(0.05, min(0.95, self.x + self.vx))
        self.y = max(0.05, min(0.95, self.y + self.vy))

        aa = random.uniform(-0.0015, 0.0015) - 0.015 * (self.alpha - self.base_alpha)
        self.va = (self.va + aa) * 0.93
        self.alpha = max(self.base_alpha * 0.45, min(self.base_alpha * 1.4, self.alpha + self.va))

    def draw(self, cr: cairo.Context, w: int, h: int) -> None:
        cx, cy = self.x * w, self.y * h
        rad = max(w, h) * self.radius_ratio
        r, g, b = self.color

        cr.save()
        cr.translate(cx, cy)
        cr.scale(self.stretch_x, self.stretch_y)
        pat = cairo.RadialGradient(0.0, 0.0, 0.0, 0.0, 0.0, rad)
        pat.add_color_stop_rgba(0.0, r, g, b, self.alpha)
        pat.add_color_stop_rgba(0.35, r, g, b, self.alpha * 0.52)
        pat.add_color_stop_rgba(0.7, r, g, b, self.alpha * 0.14)
        pat.add_color_stop_rgba(1.0, r, g, b, 0.0)
        cr.set_source(pat)
        cr.rectangle(-rad * 1.1, -rad * 1.1, rad * 2.2, rad * 2.2)
        cr.fill()
        cr.restore()


WAVE_W = 480
WAVE_H = 270


class AuroraWaveBackdrop(Gtk.DrawingArea):
    """Pure soft-glow Aurora backdrop behind dark frosted glass."""

    def __init__(self, theme: Theme) -> None:
        super().__init__()
        self._bg = _hex_rgb(theme.main)
        c_violet = _hex_rgb(theme.button_active)
        c_deep_violet = (0.64, 0.30, 0.96)
        c_cyan = _hex_rgb(theme.notification)
        c_mint = _hex_rgb(theme.button)

        self._wisps = [
            _GlowWisp(c_violet, 0.34, 0.56, 1.3, 0.85, 0.25, 0.30),
            _GlowWisp(c_deep_violet, 0.28, 0.50, 0.9, 1.3, 0.72, 0.65),
            _GlowWisp(c_cyan, 0.24, 0.46, 0.85, 1.35, 0.62, 0.32),
            _GlowWisp(c_mint, 0.24, 0.44, 1.2, 0.9, 0.34, 0.72),
            _GlowWisp(c_violet, 0.22, 0.38, 0.75, 1.5, 0.50, 0.55),
            _GlowWisp(c_mint, 0.18, 0.38, 1.4, 0.75, 0.80, 0.28),
        ]
        self._front_surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, WAVE_W, WAVE_H)
        self._back_surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, WAVE_W, WAVE_H)
        self._surf_lock = threading.Lock()
        self._dither_pat = self._make_dither_pattern()
        self.enabled = True
        self.paused_until = 0.0
        self._stop_event = threading.Event()
        self._render_into(self._front_surf)
        self.connect("draw", self._on_draw)
        threading.Thread(target=self._render_worker, daemon=True).start()

    @staticmethod
    def _make_dither_pattern() -> cairo.SurfacePattern:
        """Pre-baked 128x128 subtle noise tile to break up 8-bit gradient banding."""
        size = 128
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        buf = surf.get_data()
        # Subtle +/- 3 luminance grain in ARGB32 (BGRA byte order on little-endian)
        for i in range(0, len(buf), 4):
            v = random.randint(0, 6)
            buf[i] = v
            buf[i + 1] = v
            buf[i + 2] = v
            buf[i + 3] = 6
        surf.mark_dirty()
        pat = cairo.SurfacePattern(surf)
        pat.set_extend(cairo.EXTEND_REPEAT)
        return pat

    def stop(self) -> None:
        self._stop_event.set()

    def pause_briefly(self, seconds: float = 0.3) -> None:
        self.paused_until = max(self.paused_until, time.monotonic() + seconds)

    def _render_into(self, surf: cairo.ImageSurface) -> None:
        cr = cairo.Context(surf)
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgb(*self._bg)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_ADD)
        for wisp in self._wisps:
            wisp.draw(cr, WAVE_W, WAVE_H)

    def _render_worker(self) -> None:
        while not self._stop_event.is_set():
            if self.enabled and time.monotonic() >= self.paused_until:
                top = self.get_toplevel()
                active = isinstance(top, Gtk.Window) and top.is_active()
                if self.get_mapped() and active:
                    for wisp in self._wisps:
                        wisp.step()
                    self._render_into(self._back_surf)
                    with self._surf_lock:
                        self._front_surf, self._back_surf = self._back_surf, self._front_surf
                    GLib.idle_add(self.queue_draw)
            self._stop_event.wait(0.11)

    def _on_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = self.get_allocation()
        w, h = alloc.width, alloc.height
        if w <= 0 or h <= 0:
            return False
        if not self.enabled:
            cr.set_source_rgb(*self._bg)
            cr.paint()
            return False
        cr.save()
        cr.scale(w / WAVE_W, h / WAVE_H)
        with self._surf_lock:
            cr.set_source_surface(self._front_surf, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_BILINEAR)
            cr.paint()
        cr.restore()
        cr.save()
        cr.set_operator(cairo.OPERATOR_ADD)
        cr.set_source(self._dither_pat)
        cr.paint()
        cr.restore()
        return False


def _run_preview() -> None:
    win = Gtk.Window(title="Aurora Soft Glows — Dark Glass Preview")
    win.set_default_size(960, 540)

    overlay = Gtk.Overlay()
    win.add(overlay)

    backdrop = AuroraWaveBackdrop(Theme())
    overlay.add(backdrop)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_valign(Gtk.Align.CENTER)
    box.set_halign(Gtk.Align.CENTER)
    lbl = Gtk.Label(label="Pure Aurora Radial Glows (No Bars, No Pixelation)")
    box.pack_start(lbl, False, False, 0)
    overlay.add_overlay(box)

    win.connect("destroy", lambda *_: (backdrop.stop(), Gtk.main_quit()))
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    _run_preview()
