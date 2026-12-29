#!/usr/bin/env python3
"""
1977 San Francisco Theater Street — 90-second Living Painting Renderer
1080x1920 @ 30 fps (2700 frames)

Base painting stays 100% locked-off and intact (no warp, zoom, pan, or shake).
All lighting, dusk-to-night progression, fog, windows, streetlamps, marquee bulbs,
passing 1977 SF Muni streetcar, drizzle, and Cadillac headlights are composited
cleanly in float32 light space with painterly texture preservation and wet reflections.
"""

import argparse
import math
import os
import subprocess
import sys
import time
import cv2
import numpy as np
from PIL import Image

W, H = 1080, 1920
FPS = 30
TOTAL_FRAMES = 90 * FPS  # 2700


def smoothstep(edge0, edge1, x):
    t = max(0.0, min(1.0, (x - edge0) / max(1e-6, edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def make_noise_tile(w, h, seed=1977):
    """Create a smooth multi-octave tileable 2D fBm noise field (float32 in [0,1])."""
    rng = np.random.default_rng(seed)
    acc = np.zeros((h, w), dtype=np.float32)
    amp = 0.5
    for scale in (4, 8, 16, 32):
        gh = max(2, h // scale)
        gw = max(2, w // scale)
        grid = rng.random((gh, gw), dtype=np.float32)
        pad = np.pad(grid, 2, mode="wrap")
        up = cv2.resize(pad, (w + 4 * scale, h + 4 * scale), interpolation=cv2.INTER_CUBIC)
        crop = up[2 * scale : 2 * scale + h, 2 * scale : 2 * scale + w]
        acc += amp * crop
        amp *= 0.5
    acc = (acc - acc.min()) / max(1e-6, acc.max() - acc.min())
    return acc.astype(np.float32)


def sample_tile_shift(tile, dx, dy):
    """Sub-pixel shift of a tileable noise array using integer roll + bilinear blend."""
    h, w = tile.shape
    ix = int(math.floor(dx)) % w
    iy = int(math.floor(dy)) % h
    fx = dx - math.floor(dx)
    fy = dy - math.floor(dy)
    t00 = np.roll(np.roll(tile, iy, axis=0), ix, axis=1)
    t10 = np.roll(t00, 1, axis=1)
    t01 = np.roll(t00, 1, axis=0)
    t11 = np.roll(t01, 1, axis=1)
    return (t00 * (1 - fx) + t10 * fx) * (1 - fy) + (t01 * (1 - fx) + t11 * fx) * fy


def poly_mask(pts, blur=0):
    m = np.zeros((H, W), dtype=np.float32)
    arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
    cv2.fillPoly(m, [arr], 1.0)
    if blur > 0:
        k = blur | 1
        m = cv2.GaussianBlur(m, (k, k), 0)
    return m


def add_radial_glow(canvas, cx, cy, radius, color, intensity, squash_y=1.0):
    """Add a smooth, physically soft radial glow (core + halo) to float32 RGB canvas."""
    if intensity <= 1e-4:
        return
    rx = int(radius * 2.6)
    ry = int(radius * 2.6 / max(0.25, squash_y))
    x0 = max(0, int(cx - rx))
    x1 = min(W, int(cx + rx + 1))
    y0 = max(0, int(cy - ry))
    y1 = min(H, int(cy + ry + 1))
    if x1 <= x0 or y1 <= y0:
        return
    xs = (np.arange(x0, x1, dtype=np.float32) - cx) / radius
    ys = (np.arange(y0, y1, dtype=np.float32) - cy) * squash_y / radius
    d2 = xs[None, :] ** 2 + ys[:, None] ** 2
    g = np.exp(-d2 * 1.8) * 0.65 + (1.0 / (1.0 + d2 * 1.4)) ** 2 * 0.35
    g = np.maximum(0.0, g - 0.015) * (intensity / 0.985)
    canvas[y0:y1, x0:x1, 0] += g * color[0]
    canvas[y0:y1, x0:x1, 1] += g * color[1]
    canvas[y0:y1, x0:x1, 2] += g * color[2]


def add_bulb(canvas, cx, cy, r, brightness, warm_shift=0.0):
    """Render a single vintage incandescent marquee bulb with filament core + warm halo."""
    if brightness <= 1e-3:
        return
    core_col = (1.0, 0.93 - 0.08 * warm_shift, 0.72 - 0.18 * warm_shift)
    halo_col = (1.0, 0.68 - 0.10 * warm_shift, 0.28 - 0.08 * warm_shift)
    rad = max(2.5, r)
    x0 = max(0, int(cx - rad * 4.5))
    x1 = min(W, int(cx + rad * 4.5 + 1))
    y0 = max(0, int(cy - rad * 4.5))
    y1 = min(H, int(cy + rad * 4.5 + 1))
    if x1 <= x0 or y1 <= y0:
        return
    xs = (np.arange(x0, x1, dtype=np.float32) - cx) / rad
    ys = (np.arange(y0, y1, dtype=np.float32) - cy) / rad
    d2 = xs[None, :] ** 2 + ys[:, None] ** 2
    core = np.exp(-d2 * 1.45) * brightness * 1.15
    halo = np.exp(-d2 * 0.14) * brightness * 0.34
    canvas[y0:y1, x0:x1, 0] += core * core_col[0] + halo * halo_col[0]
    canvas[y0:y1, x0:x1, 1] += core * core_col[1] + halo * halo_col[1]
    canvas[y0:y1, x0:x1, 2] += core * core_col[2] + halo * halo_col[2]


def add_wet_streak(canvas, wet_mask, cx, y_top, y_bot, half_w, color, intensity, shimmer_row=None):
    """Add a vertically stretched wet-asphalt light reflection masked to wet pavement."""
    if intensity <= 1e-4:
        return
    x0 = max(0, int(cx - half_w * 2.5))
    x1 = min(W, int(cx + half_w * 2.5 + 1))
    y0 = max(0, int(y_top))
    y1 = min(H, int(y_bot))
    if x1 <= x0 or y1 <= y0:
        return
    xs = (np.arange(x0, x1, dtype=np.float32) - cx) / max(1.0, half_w)
    ys = (np.arange(y0, y1, dtype=np.float32) - y_top) / max(1.0, y_bot - y_top)
    width_scale = 0.7 + 0.85 * ys[:, None]
    gx = np.exp(-((xs[None, :] / width_scale) ** 2) * 1.5)
    gy = np.sin(np.clip(ys, 0.0, 1.0) * math.pi) ** 0.7 * (1.0 - 0.35 * ys)
    mask = wet_mask[y0:y1, x0:x1]
    if shimmer_row is not None:
        sh = shimmer_row[y0:y1, x0:x1]
        g = gx * gy[:, None] * mask * sh * intensity
    else:
        g = gx * gy[:, None] * mask * intensity
    canvas[y0:y1, x0:x1, 0] += g * color[0]
    canvas[y0:y1, x0:x1, 1] += g * color[1]
    canvas[y0:y1, x0:x1, 2] += g * color[2]


def track_rails(y):
    """
    Exact pixel x-coordinates of left & right painted streetcar rails as a function of y.
    Measured directly from the 1080x1920 painting.
    """
    ys = np.array([1300.0, 1350.0, 1400.0, 1500.0, 1600.0, 1700.0, 1800.0, 1920.0, 2150.0, 2400.0])
    xl = np.array([1044.0, 1012.0, 982.0,  925.0,  874.0,  828.0,  785.0,  738.0,  645.0,  550.0])
    xr = np.array([1066.0, 1052.0, 1042.0, 1028.0, 1022.0, 1025.0, 1032.0, 1042.0, 1065.0, 1090.0])
    return float(np.interp(y, ys, xl)), float(np.interp(y, ys, xr))


class SF1977Scene:
    def __init__(self, image_path):
        im = Image.open(image_path).convert("RGB")
        assert im.size == (W, H), f"Expected 1080x1920, got {im.size}"
        self.base = np.asarray(im, dtype=np.float32) / 255.0
        self.luma = (
            0.299 * self.base[:, :, 0]
            + 0.587 * self.base[:, :, 1]
            + 0.114 * self.base[:, :, 2]
        )

        self.fog_tile1 = make_noise_tile(W // 4, H // 4, seed=1977)
        self.fog_tile2 = make_noise_tile(W // 4, H // 4, seed=1978)
        self.shimmer_tile = make_noise_tile(W // 4, H // 4, seed=1979)

        self._build_masks()
        self._build_bulbs()
        self._build_hillside_windows()
        self._build_drizzle()

    def _build_masks(self):
        b_excess = self.base[:, :, 2] - self.base[:, :, 0]
        sky_color = np.clip((b_excess - 0.05) / 0.14, 0.0, 1.0)
        y_grid = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
        sky_y = np.clip((0.72 - y_grid) / 0.25, 0.0, 1.0)
        self.sky_mask = cv2.GaussianBlur(sky_color * sky_y, (31, 31), 0)

        self.hill_fog_mask = poly_mask(
            [(665, 720), (1080, 680), (1080, 1360), (740, 1340), (675, 1180)], blur=65
        )

        self.cars_poly = poly_mask(
            [
                (575, 1495),
                (585, 1405),
                (645, 1345),
                (795, 1340),
                (855, 1330),
                (998, 1325),
                (1004, 1392),
                (945, 1438),
                (865, 1488),
                (785, 1508),
                (605, 1505),
            ],
            blur=7,
        )

        road_poly = poly_mask(
            [
                (0, 1540),
                (560, 1495),
                (615, 1495),
                (820, 1495),
                (940, 1390),
                (1080, 1310),
                (1080, 1920),
                (0, 1920),
            ],
            blur=19,
        )
        dark_pavement = np.clip((0.28 - self.luma) / 0.22, 0.15, 1.0)
        self.wet_mask = np.clip(road_poly * (1.0 - self.cars_poly) * dark_pavement, 0.0, 1.0)

        self.sidewalk_mask = poly_mask(
            [(0, 1470), (540, 1455), (520, 1560), (0, 1790)], blur=25
        )

        self.cadillac_gloss = poly_mask(
            [(615, 1418), (665, 1358), (792, 1358), (825, 1405), (775, 1435), (615, 1435)],
            blur=15,
        )

        self.blade_panel_mask = poly_mask(
            [(72, 20), (218, 20), (218, 665), (72, 665)], blur=21
        )
        self.front_panel_mask = poly_mask(
            [(14, 772), (324, 768), (324, 962), (14, 962)], blur=17
        )
        self.side_panel_mask = poly_mask(
            [(352, 774), (648, 1016), (648, 1118), (352, 964)], blur=15
        )
        self.soffit_mask = poly_mask(
            [(10, 1002), (340, 1002), (650, 1138), (520, 1152), (10, 1125)], blur=21
        )

        self.left_poster_mask = poly_mask(
            [(0, 1155), (86, 1158), (86, 1482), (0, 1485)], blur=13
        )
        self.right_poster_mask = poly_mask(
            [(430, 1218), (486, 1222), (486, 1425), (430, 1425)], blur=11
        )

        doors_m = np.zeros((H, W), dtype=np.float32)
        for (dx0, dx1) in [(103, 134), (142, 175), (183, 217)]:
            doors_m[1224:1505, dx0:dx1] = 1.0
        doors_m = cv2.GaussianBlur(doors_m, (9, 9), 0)
        door_grad = np.clip(1.0 - (np.arange(H, dtype=np.float32)[:, None] - 1220.0) / 360.0, 0.35, 1.0)
        glass_only = np.clip((0.17 - self.luma) / 0.11, 0.08, 1.0)
        self.lobby_doors_mask = doors_m * door_grad * glass_only

        booth_m = poly_mask([(250, 1218), (402, 1218), (402, 1388), (250, 1388)], blur=13)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        booth_rad = np.exp(-(((xx - 332.0) / 88.0) ** 2 + ((yy - 1318.0) / 82.0) ** 2))
        self.ticket_booth_mask = booth_m * (0.35 + 0.65 * booth_rad) * np.clip((0.26 - self.luma) / 0.18, 0.2, 1.0)

        shop_raw = poly_mask(
            [(595, 1262), (735, 1274), (735, 1370), (595, 1390)], blur=13
        )
        self.storefront_mask = shop_raw * (1.0 - self.cars_poly) * np.clip((0.18 - self.luma) / 0.12, 0.15, 1.0)

        win_rects = [
            ((600, 708, 622, 816), 20.5, (1.0, 0.78, 0.42)),
            ((633, 738, 650, 840), 26.8, (1.0, 0.84, 0.56)),
            ((659, 766, 674, 864), 34.0, (1.0, 0.74, 0.36)),
            ((629, 912, 648, 1004), 23.2, (1.0, 0.82, 0.50)),
            ((655, 936, 672, 1020), 41.5, (1.0, 0.76, 0.40)),
        ]
        self.apt_windows = []
        for (x0, y0, x1, y1), t0, col in win_rects:
            m = np.zeros((H, W), dtype=np.float32)
            m[y0:y1, x0:x1] = 1.0
            m = cv2.GaussianBlur(m, (9, 9), 0)
            pane = np.clip((0.15 - self.luma) / 0.10, 0.0, 1.0)
            self.apt_windows.append((m * pane, t0, col, (x0 + x1) * 0.5, (y0 + y1) * 0.5))

        rail_m = np.zeros((H, W), dtype=np.float32)
        for y in range(1310, 1920):
            xl, xr = track_rails(y)
            w_rail = max(2, int(2 + 4 * (y - 1310) / 610.0))
            cv2.circle(rail_m, (int(xl), y), w_rail, 1.0, -1)
            cv2.circle(rail_m, (int(xr), y), w_rail, 1.0, -1)
        self.rail_mask = cv2.GaussianBlur(rail_m, (9, 9), 0)

    def _build_bulbs(self):
        self.bulbs = []

        blade_pts = [
            (172, 706, 8.5),
            (198, 698, 9.0),
            (225, 686, 9.5),
            (244, 668, 10.0),
        ]
        for i in range(17):
            y = 640 - i * 32.0
            blade_pts.append((248.0, y, 10.0))
        for idx, (x, y, r) in enumerate(blade_pts):
            self.bulbs.append(
                {
                    "x": x,
                    "y": y,
                    "r": r,
                    "t_on": 32.0 + idx * 0.125,
                    "chase_idx": idx,
                    "group": "blade",
                }
            )

        for i in range(12):
            u = i / 11.0
            x = 334.0 - u * 322.0
            y = 983.5 + 1.0 * u
            self.bulbs.append(
                {
                    "x": x,
                    "y": y,
                    "r": 10.5,
                    "t_on": 34.8 + i * 0.14,
                    "chase_idx": i,
                    "group": "front_bot",
                }
            )

        front_top_pts = [
            (334, 744),
            (305, 740),
            (274, 738),
            (242, 738),
            (208, 742),
            (175, 745),
            (142, 748),
            (108, 752),
            (75, 756),
            (45, 760),
            (15, 760),
        ]
        for i, (x, y) in enumerate(front_top_pts):
            self.bulbs.append(
                {
                    "x": float(x),
                    "y": float(y),
                    "r": 10.0,
                    "t_on": 35.1 + i * 0.14,
                    "chase_idx": i + 1,
                    "group": "front_top",
                }
            )

        n_side = 22
        for i in range(n_side):
            u = (i / (n_side - 1)) ** 0.88
            x = 348.0 + u * (654.0 - 348.0)
            y = 983.0 + u * (1132.0 - 983.0)
            r = 10.0 * (1.0 - 0.56 * u)
            self.bulbs.append(
                {
                    "x": x,
                    "y": y,
                    "r": r,
                    "t_on": 36.0 + i * 0.145,
                    "chase_idx": i,
                    "group": "side_bot",
                }
            )

        for i in range(n_side):
            u = (i / (n_side - 1)) ** 0.88
            x = 348.0 + u * (654.0 - 348.0)
            y = 748.0 + u * (1005.0 - 748.0)
            r = 9.5 * (1.0 - 0.56 * u)
            self.bulbs.append(
                {
                    "x": x,
                    "y": y,
                    "r": r,
                    "t_on": 36.2 + i * 0.145,
                    "chase_idx": i + 1,
                    "group": "side_top",
                }
            )

        self.soffit_lights = [
            (95.0, 1045.0, 18.0),
            (195.0, 1042.0, 18.0),
            (295.0, 1042.0, 17.0),
            (385.0, 1066.0, 14.0),
            (470.0, 1094.0, 11.5),
            (545.0, 1118.0, 9.0),
            (608.0, 1136.0, 7.0),
        ]

    def _build_hillside_windows(self):
        rng = np.random.default_rng(197705)
        self.hill_wins = []
        attempts = 0
        while len(self.hill_wins) < 42 and attempts < 800:
            attempts += 1
            x = int(rng.integers(715, 1072))
            ridge_y = int(850 + (x - 715) * 0.15)
            y = int(rng.integers(ridge_y + 18, 1185))
            if self.luma[y, x] > 0.36:
                continue
            if any(abs(x - wx) < 14 and abs(y - wy) < 12 for wx, wy, *_ in self.hill_wins):
                continue
            t_on = float(rng.uniform(4.5, 46.0))
            w_px = int(rng.integers(2, 5))
            h_px = int(rng.integers(3, 6))
            warm = float(rng.uniform(0.0, 1.0))
            col = (1.0, 0.78 + 0.14 * warm, 0.42 + 0.20 * warm)
            self.hill_wins.append((x, y, w_px, h_px, t_on, col))

    def _build_drizzle(self):
        rng = np.random.default_rng(197709)
        n = 300
        self.rain_x = rng.uniform(0, W, n).astype(np.float32)
        self.rain_y = rng.uniform(0, H, n).astype(np.float32)
        self.rain_spd = rng.uniform(540.0, 880.0, n).astype(np.float32)
        self.rain_len = rng.uniform(14.0, 28.0, n).astype(np.float32)
        self.rain_alpha = rng.uniform(0.14, 0.34, n).astype(np.float32)

    def _render_streetcar(self, img, add_light, t, wet_shimmer):
        t_start, t_end = 51.0, 70.5
        if t < t_start or t > t_end:
            return

        p = (t - t_start) / (t_end - t_start)
        z_far, z_near = 1.0, 0.085
        z = z_far * (1.0 - p) + z_near * p
        inv_norm = (1.0 / z - 1.0 / z_far) / (1.0 / z_near - 1.0 / z_far)
        y_wheel = 1315.0 + (inv_norm ** 0.82) * (2380.0 - 1315.0)

        xl, xr = track_rails(min(2380.0, y_wheel))
        track_w = max(14.0, xr - xl)
        cx = 0.5 * (xl + xr)

        car_w = track_w * 1.30
        car_h = car_w * 1.32
        y_top = y_wheel - car_h

        # Correct monotonic fog veil: 1.0 far in distance (y<=1320), 0.0 close in foreground (y>=1680)!
        fog_veil = 1.0 - smoothstep(1320.0, 1680.0, y_wheel)
        appear = smoothstep(51.0, 53.0, t)

        lamp_x = cx - car_w * 0.03
        lamp_y = y_wheel - car_h * 0.23
        beam_strength = appear * (0.25 + 0.75 * (1.0 - 0.50 * fog_veil))
        if y_wheel < 2180.0:
            y_ahead = min(H - 1, y_wheel + car_h * 1.35)
            xl_a, xr_a = track_rails(min(2380.0, y_ahead))
            cx_a = 0.5 * (xl_a + xr_a) - car_w * 0.10
            cone_mask = np.zeros((H, W), dtype=np.float32)
            cone_pts = np.array(
                [
                    [lamp_x - car_w * 0.07, lamp_y],
                    [lamp_x + car_w * 0.07, lamp_y],
                    [cx_a + car_w * 1.05, y_ahead + car_h * 0.3],
                    [cx_a - car_w * 1.05, y_ahead + car_h * 0.3],
                ],
                dtype=np.int32,
            )
            cv2.fillPoly(cone_mask, [cone_pts], 1.0)
            k = min(151, max(15, int(car_w * 0.45)) | 1)
            cone_mask = cv2.GaussianBlur(cone_mask, (k, k), 0)
            y_idx = np.arange(H, dtype=np.float32)[:, None]
            fall = np.clip(1.0 - np.maximum(0.0, y_idx - lamp_y) / max(80.0, car_h * 1.5), 0.0, 1.0) ** 1.6
            beam = cone_mask * fall * beam_strength * 0.22
            add_light[:, :, 0] += beam * 1.0
            add_light[:, :, 1] += beam * 0.85
            add_light[:, :, 2] += beam * 0.52

            rail_glow = np.exp(-((y_idx - (y_wheel + car_h * 0.45)) / max(45.0, car_h * 0.58)) ** 2)
            rg = self.rail_mask * rail_glow * appear * 0.72
            add_light[:, :, 0] += rg * 1.0
            add_light[:, :, 1] += rg * 0.78
            add_light[:, :, 2] += rg * 0.38

            add_wet_streak(
                add_light,
                self.wet_mask,
                cx - car_w * 0.04,
                max(1320.0, y_wheel - 10),
                min(H, y_wheel + car_h * 1.15),
                car_w * 0.44,
                (1.0, 0.76, 0.36),
                0.30 * appear * (1.0 - 0.5 * fog_veil),
                wet_shimmer,
            )

        if y_wheel > 1325.0 and y_top < H + 40:
            pad = max(12, int(car_w * 0.22))
            bx0 = max(0, int(cx - car_w * 0.62 - pad))
            bx1 = min(W, int(cx + car_w * 0.82 + pad))
            by0 = max(0, int(y_top - car_h * 0.35))
            by1 = min(H, int(y_wheel + pad))
            if bx1 > bx0 and by1 > by0:
                bh, bw = by1 - by0, bx1 - bx0
                car_rgb = np.zeros((bh, bw, 3), dtype=np.float32)
                car_a = np.zeros((bh, bw), dtype=np.float32)

                def pt(px, py):
                    return (int(round(px - bx0)), int(round(py - by0)))

                sh_w = int(car_w * 0.52)
                sh_h = max(3, int(car_h * 0.07))
                sh_mask = np.zeros((bh, bw), dtype=np.float32)
                cv2.ellipse(sh_mask, pt(cx, y_wheel), (sh_w, sh_h), 0, 0, 360, 1.0, -1)
                sh_mask = cv2.GaussianBlur(
                    sh_mask,
                    (min(99, max(5, int(car_w * 0.14)) | 1), min(99, max(5, int(car_w * 0.08)) | 1)),
                    0,
                )
                img[by0:by1, bx0:bx1] *= (1.0 - 0.58 * appear * (1.0 - fog_veil * 0.8) * sh_mask[:, :, None])

                xL = cx - car_w * 0.48
                xR = cx + car_w * 0.42
                xSide = cx + car_w * 0.66
                yRoof = y_top
                yWindTop = y_top + car_h * 0.18
                yBelt = y_top + car_h * 0.50
                ySkirt = y_wheel - car_h * 0.07

                body_poly = np.array(
                    [
                        pt(xL + car_w * 0.12, yRoof),
                        pt(xR - car_w * 0.10, yRoof),
                        pt(xSide - car_w * 0.05, yRoof + car_h * 0.05),
                        pt(xSide, yWindTop + car_h * 0.04),
                        pt(xSide, ySkirt - car_h * 0.04),
                        pt(xR, ySkirt),
                        pt(xL + car_w * 0.04, ySkirt),
                        pt(xL, ySkirt - car_h * 0.04),
                        pt(xL, yWindTop + car_h * 0.03),
                        pt(xL + car_w * 0.05, yRoof + car_h * 0.06),
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(car_a, [body_poly], 1.0)
                cv2.fillPoly(car_rgb, [body_poly], (0.07, 0.12, 0.11))

                upper_poly = np.array(
                    [
                        pt(xL + car_w * 0.10, yRoof + car_h * 0.03),
                        pt(xR - car_w * 0.08, yRoof + car_h * 0.03),
                        pt(xSide, yRoof + car_h * 0.07),
                        pt(xSide, yBelt - car_h * 0.03),
                        pt(xR, yBelt),
                        pt(xL, yBelt),
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(car_rgb, [upper_poly], (0.24, 0.22, 0.19))

                roof_poly = np.array(
                    [
                        pt(xL + car_w * 0.12, yRoof),
                        pt(xR - car_w * 0.10, yRoof),
                        pt(xSide - car_w * 0.04, yRoof + car_h * 0.05),
                        pt(xR, yRoof + car_h * 0.08),
                        pt(xL + car_w * 0.03, yRoof + car_h * 0.08),
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(car_rgb, [roof_poly], (0.10, 0.12, 0.15))

                stripe_poly = np.array(
                    [
                        pt(xL, yBelt - car_h * 0.025),
                        pt(xR, yBelt - car_h * 0.025),
                        pt(xSide, yBelt - car_h * 0.045),
                        pt(xSide, yBelt + car_h * 0.02),
                        pt(xR, yBelt + car_h * 0.045),
                        pt(xL, yBelt + car_h * 0.045),
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(car_rgb, [stripe_poly], (0.34, 0.13, 0.08))

                cv2.line(
                    car_rgb,
                    pt(xL + car_w * 0.06, ySkirt - car_h * 0.02),
                    pt(xR - car_w * 0.06, ySkirt - car_h * 0.02),
                    (0.28, 0.30, 0.32),
                    max(1, int(car_h * 0.02)),
                )

                side_poly = np.array(
                    [
                        pt(xR, yRoof + car_h * 0.02),
                        pt(xSide, yRoof + car_h * 0.07),
                        pt(xSide, ySkirt - car_h * 0.04),
                        pt(xR, ySkirt),
                    ],
                    dtype=np.int32,
                )
                side_m = np.zeros((bh, bw), dtype=np.float32)
                cv2.fillPoly(side_m, [side_poly], 1.0)
                car_rgb *= (1.0 - 0.38 * side_m[:, :, None])

                yW0 = yWindTop + car_h * 0.04
                yW1 = yBelt - car_h * 0.045
                w_pad = car_w * 0.09
                mid_x = 0.5 * (xL + xR)
                for (wx0, wx1) in [
                    (xL + w_pad, mid_x - car_w * 0.03),
                    (mid_x + car_w * 0.03, xR - w_pad),
                ]:
                    wp = np.array(
                        [pt(wx0, yW0), pt(wx1, yW0), pt(wx1, yW1), pt(wx0, yW1)],
                        dtype=np.int32,
                    )
                    cv2.fillPoly(car_rgb, [wp], (0.64, 0.43, 0.18))
                    wp_top = np.array(
                        [pt(wx0, yW0), pt(wx1, yW0), pt(wx1, yW0 + (yW1 - yW0) * 0.40), pt(wx0, yW0 + (yW1 - yW0) * 0.40)],
                        dtype=np.int32,
                    )
                    cv2.fillPoly(car_rgb, [wp_top], (0.42, 0.28, 0.13))

                ds_poly = np.array(
                    [
                        pt(cx - car_w * 0.18, yRoof + car_h * 0.07),
                        pt(cx + car_w * 0.14, yRoof + car_h * 0.07),
                        pt(cx + car_w * 0.14, yRoof + car_h * 0.14),
                        pt(cx - car_w * 0.18, yRoof + car_h * 0.14),
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(car_rgb, [ds_poly], (0.78, 0.58, 0.24))

                for wi in range(3):
                    u0 = 0.12 + wi * 0.28
                    u1 = u0 + 0.19
                    sx0 = xR + (xSide - xR) * u0
                    sx1 = xR + (xSide - xR) * u1
                    sy0 = yW0 + (yRoof + car_h * 0.06 - yRoof) * u0
                    sy1 = yW1 - car_h * 0.03 * u0
                    sp = np.array(
                        [pt(sx0, sy0), pt(sx1, sy0), pt(sx1, sy1), pt(sx0, sy1)],
                        dtype=np.int32,
                    )
                    cv2.fillPoly(car_rgb, [sp], (0.68, 0.45, 0.17))

                pole_base = pt(cx + car_w * 0.08, yRoof + car_h * 0.02)
                pole_tip = pt(cx + car_w * 0.34, yRoof - car_h * 0.28)
                cv2.line(car_rgb, pole_base, pole_tip, (0.14, 0.16, 0.19), max(1, int(car_w * 0.016)))
                cv2.line(car_a, pole_base, pole_tip, 0.70, max(1, int(car_w * 0.018)))

                k_soft = min(7, max(3, int(car_w * 0.018)) | 1)
                car_rgb = cv2.GaussianBlur(car_rgb, (k_soft, k_soft), 0)
                car_a = cv2.GaussianBlur(car_a, (k_soft, k_soft), 0)

                fog_col = np.array([0.21, 0.27, 0.37], dtype=np.float32)
                car_rgb = car_rgb * (1.0 - fog_veil * 0.78) + fog_col * (fog_veil * 0.78)

                alpha = np.clip(car_a * appear * (1.0 - 0.22 * fog_veil), 0.0, 1.0)[:, :, None]
                img[by0:by1, bx0:bx1] = img[by0:by1, bx0:bx1] * (1.0 - alpha) + car_rgb * alpha

            if 0 <= lamp_y < H and 0 <= lamp_x < W:
                lamp_r = max(5.0, car_w * 0.10)
                add_radial_glow(
                    add_light, lamp_x, lamp_y, lamp_r * 3.8, (1.0, 0.84, 0.48), 0.68 * appear
                )
                add_radial_glow(
                    add_light, lamp_x, lamp_y, lamp_r * 0.9, (1.0, 0.96, 0.85), 1.15 * appear
                )
                add_radial_glow(
                    add_light,
                    cx - car_w * 0.02,
                    y_top + car_h * 0.32,
                    max(10.0, car_w * 0.32),
                    (1.0, 0.68, 0.24),
                    0.18 * appear * (1.0 - 0.5 * fog_veil),
                )

            if 61.0 <= t <= 61.55:
                spark_env = math.exp(-((t - 61.18) / 0.07) ** 2) + 0.55 * math.exp(-((t - 61.34) / 0.05) ** 2)
                sp_x = cx + car_w * 0.34
                sp_y = y_top - car_h * 0.28
                if 0 <= sp_y < H and 0 <= sp_x < W:
                    add_radial_glow(add_light, sp_x, sp_y, 18.0, (0.85, 0.96, 1.0), 1.35 * spark_env)
                    add_radial_glow(add_light, sp_x, sp_y, 95.0, (0.45, 0.78, 1.0), 0.38 * spark_env)

    def render_frame(self, frame_idx):
        t = frame_idx / float(FPS)

        img = self.base.copy()

        night = smoothstep(3.0, 82.0, t)
        sky_darken = 1.0 - 0.30 * night * self.sky_mask
        img[:, :, 0] *= sky_darken * (1.0 - 0.10 * night * self.sky_mask)
        img[:, :, 1] *= sky_darken * (1.0 - 0.04 * night * self.sky_mask)
        img[:, :, 2] *= sky_darken * (1.0 + 0.04 * night * self.sky_mask)
        env_settle = 1.0 - 0.14 * night * (1.0 - self.sky_mask)
        img *= env_settle[:, :, None]

        add_light = np.zeros_like(img)

        sh_q = sample_tile_shift(self.shimmer_tile, t * 2.2, t * 5.5)
        wet_shimmer = cv2.resize(sh_q, (W, H), interpolation=cv2.INTER_LINEAR)
        wet_shimmer = 0.72 + 0.45 * wet_shimmer

        f1_q = sample_tile_shift(self.fog_tile1, t * 4.2, -t * 0.4)
        f2_q = sample_tile_shift(self.fog_tile2, t * 2.3 + 40.0, t * 0.3)
        fog_pat = cv2.resize(0.60 * f1_q + 0.40 * f2_q, (W, H), interpolation=cv2.INTER_LINEAR)
        fog_amt = 0.12 + 0.09 * smoothstep(28.0, 58.0, t) - 0.04 * smoothstep(72.0, 88.0, t)
        hill_fog = np.clip((fog_pat - 0.28) * 1.4, 0.0, 1.0) * self.hill_fog_mask * fog_amt
        fog_col = np.array(
            [0.34 - 0.11 * night, 0.40 - 0.11 * night, 0.50 - 0.10 * night], dtype=np.float32
        )
        img = img * (1.0 - hill_fog[:, :, None]) + fog_col * hill_fog[:, :, None]

        for wx, wy, ww, wh, t_on, col in self.hill_wins:
            on = smoothstep(t_on, t_on + 0.8, t)
            if on > 1e-3:
                twinkle = 0.92 + 0.08 * math.sin(t * 1.7 + wx * 0.3)
                val = on * twinkle * 0.58
                add_light[wy : wy + wh, wx : wx + ww, 0] += val * col[0]
                add_light[wy : wy + wh, wx : wx + ww, 1] += val * col[1]
                add_light[wy : wy + wh, wx : wx + ww, 2] += val * col[2]
                add_radial_glow(add_light, wx + ww * 0.5, wy + wh * 0.5, 7.0, col, 0.12 * on)

        lamps = [
            (760.0, 1044.0, 18.0, 14.5, 1.00, 1480, 1900, 62.0),
            (869.0, 1173.0, 10.5, 16.8, 0.78, 1420, 1740, 38.0),
            (926.0, 1230.0, 6.8,  18.8, 0.58, 1380, 1620, 24.0),
            (956.0, 1265.0, 4.8,  20.4, 0.42, 1355, 1520, 16.0),
            (978.0, 1290.0, 3.6,  21.8, 0.30, 1340, 1460, 12.0),
        ]
        lamp1_on = 0.0
        for idx, (lx, ly, lr, t0, power, ry0, ry1, rw) in enumerate(lamps):
            on = smoothstep(t0, t0 + 0.65, t)
            if idx == 0 and t0 < t < t0 + 0.85:
                dt = t - t0
                if 0.16 < dt < 0.28 or 0.42 < dt < 0.49:
                    on *= 0.22
            if idx == 0:
                lamp1_on = on
            if on > 1e-3:
                add_radial_glow(add_light, lx, ly, lr * 1.15, (1.0, 0.94, 0.78), 1.15 * on * power)
                add_radial_glow(add_light, lx, ly, lr * 4.2, (1.0, 0.78, 0.42), 0.42 * on * power)
                add_radial_glow(add_light, lx, ly, lr * 11.5, (0.95, 0.76, 0.46), 0.15 * on * power)
                add_wet_streak(
                    add_light,
                    self.wet_mask,
                    lx - 12.0 * (1.0 if idx == 0 else 0.5),
                    ry0,
                    ry1,
                    rw,
                    (1.0, 0.76, 0.38),
                    0.26 * on * power,
                    wet_shimmer,
                )

        if lamp1_on > 1e-3:
            gl = self.cadillac_gloss * lamp1_on * 0.12
            add_light[:, :, 0] += gl * 1.0
            add_light[:, :, 1] += gl * 0.80
            add_light[:, :, 2] += gl * 0.46

        for wmask, t0, col, wcx, wcy in self.apt_windows:
            on = smoothstep(t0, t0 + 0.45, t)
            if on > 1e-3:
                add_light[:, :, 0] += wmask * col[0] * 0.52 * on
                add_light[:, :, 1] += wmask * col[1] * 0.52 * on
                add_light[:, :, 2] += wmask * col[2] * 0.52 * on
                add_radial_glow(add_light, wcx, wcy, 44.0, col, 0.08 * on)

        shop_on = smoothstep(24.5, 25.8, t)
        if shop_on > 1e-3:
            img[:, :, 0] *= (1.0 + 0.55 * self.storefront_mask * shop_on)
            img[:, :, 1] *= (1.0 + 0.35 * self.storefront_mask * shop_on)
            add_light[:, :, 0] += self.storefront_mask * 0.10 * shop_on
            add_light[:, :, 1] += self.storefront_mask * 0.06 * shop_on
            add_light[:, :, 2] += self.storefront_mask * 0.025 * shop_on

        booth_on = smoothstep(25.5, 26.8, t)
        if booth_on > 1e-3:
            img[:, :, 0] *= (1.0 + 0.85 * self.ticket_booth_mask * booth_on)
            img[:, :, 1] *= (1.0 + 0.58 * self.ticket_booth_mask * booth_on)
            img[:, :, 2] *= (1.0 + 0.22 * self.ticket_booth_mask * booth_on)
            add_light[:, :, 0] += self.ticket_booth_mask * 0.24 * booth_on
            add_light[:, :, 1] += self.ticket_booth_mask * 0.15 * booth_on
            add_light[:, :, 2] += self.ticket_booth_mask * 0.05 * booth_on
            add_radial_glow(add_light, 342.0, 1335.0, 56.0, (1.0, 0.72, 0.26), 0.36 * booth_on)

        lobby_on = smoothstep(27.5, 29.0, t)
        if lobby_on > 1e-3:
            img[:, :, 0] *= (1.0 + 0.90 * self.lobby_doors_mask * lobby_on)
            img[:, :, 1] *= (1.0 + 0.60 * self.lobby_doors_mask * lobby_on)
            img[:, :, 2] *= (1.0 + 0.22 * self.lobby_doors_mask * lobby_on)
            add_light[:, :, 0] += self.lobby_doors_mask * 0.22 * lobby_on
            add_light[:, :, 1] += self.lobby_doors_mask * 0.13 * lobby_on
            add_light[:, :, 2] += self.lobby_doors_mask * 0.04 * lobby_on
            add_wet_streak(
                add_light,
                self.sidewalk_mask,
                175.0,
                1480.0,
                1740.0,
                95.0,
                (1.0, 0.68, 0.26),
                0.20 * lobby_on,
                wet_shimmer,
            )

        poster_on = smoothstep(29.5, 30.8, t)
        if poster_on > 1e-3:
            pm = (self.left_poster_mask + self.right_poster_mask) * poster_on
            img[:, :, 0] *= (1.0 + 0.65 * pm)
            img[:, :, 1] *= (1.0 + 0.48 * pm)
            img[:, :, 2] *= (1.0 + 0.24 * pm)
            add_light[:, :, 0] += pm * 0.08
            add_light[:, :, 1] += pm * 0.05
            add_light[:, :, 2] += pm * 0.02

        chase_blend = smoothstep(41.5, 44.5, t)
        lit_sum = 0.0
        for b in self.bulbs:
            t_on = b["t_on"]
            if t < t_on:
                continue
            dt = t - t_on
            ramp = smoothstep(0.0, 0.22, dt)
            flare = 0.38 * math.exp(-((dt - 0.14) / 0.11) ** 2)
            chase_wave = 0.78 + 0.24 * math.sin(t * 5.2 - b["chase_idx"] * (2.0 * math.pi / 3.0))
            steady = 0.96 + 0.04 * math.sin(t * 2.1 + b["chase_idx"])
            level = ramp * (steady * (1.0 - chase_blend) + chase_wave * chase_blend) + flare
            add_bulb(add_light, b["x"], b["y"], b["r"], level, warm_shift=0.12 * (1.0 - level))
            lit_sum += ramp

        marquee_frac = lit_sum / max(1, len(self.bulbs))

        if marquee_frac > 1e-3:
            blade_on = smoothstep(32.5, 35.5, t)
            canopy_on = smoothstep(35.0, 39.5, t)
            bp = self.blade_panel_mask * blade_on
            cp = (self.front_panel_mask + self.side_panel_mask) * canopy_on
            pan = bp * 0.48 + cp * 0.55
            img[:, :, 0] *= (1.0 + pan * 0.85)
            img[:, :, 1] *= (1.0 + pan * 0.62)
            img[:, :, 2] *= (1.0 + pan * 0.28)

        soffit_on = smoothstep(39.5, 41.2, t)
        if soffit_on > 1e-3:
            img[:, :, 0] *= (1.0 + 1.15 * self.soffit_mask * soffit_on)
            img[:, :, 1] *= (1.0 + 0.82 * self.soffit_mask * soffit_on)
            img[:, :, 2] *= (1.0 + 0.35 * self.soffit_mask * soffit_on)
            add_light[:, :, 0] += self.soffit_mask * 0.12 * soffit_on
            add_light[:, :, 1] += self.soffit_mask * 0.08 * soffit_on
            add_light[:, :, 2] += self.soffit_mask * 0.03 * soffit_on
            for sx, sy, sr in self.soffit_lights:
                add_radial_glow(
                    add_light, sx, sy, sr * 1.4, (1.0, 0.90, 0.64), 0.62 * soffit_on, squash_y=1.7
                )
                add_radial_glow(
                    add_light, sx, sy, sr * 4.5, (1.0, 0.70, 0.28), 0.16 * soffit_on, squash_y=1.4
                )
            add_radial_glow(
                add_light, 270.0, 1300.0, 250.0, (1.0, 0.70, 0.28), 0.16 * soffit_on, squash_y=0.75
            )

        marq_refl = smoothstep(34.8, 41.5, t)
        if marq_refl > 1e-3:
            chase_pulse = 0.94 + 0.06 * math.sin(t * 5.2)
            add_wet_streak(
                add_light,
                self.wet_mask,
                210.0,
                1560.0,
                1920.0,
                165.0,
                (1.0, 0.62, 0.22),
                0.26 * marq_refl * chase_pulse,
                wet_shimmer,
            )
            add_wet_streak(
                add_light,
                self.wet_mask,
                475.0,
                1510.0,
                1890.0,
                135.0,
                (0.95, 0.52, 0.18),
                0.22 * marq_refl * chase_pulse,
                wet_shimmer,
            )
            cg = self.cadillac_gloss * marq_refl * 0.07
            add_light[:, :, 0] += cg * 1.0
            add_light[:, :, 1] += cg * 0.62
            add_light[:, :, 2] += cg * 0.22

        self._render_streetcar(img, add_light, t, wet_shimmer)

        park_on = smoothstep(72.0, 72.4, t)
        head_on = smoothstep(73.8, 74.3, t)
        if park_on > 1e-3:
            for px, py in [(604.0, 1465.0), (776.0, 1465.0)]:
                add_radial_glow(add_light, px, py, 10.0, (1.0, 0.52, 0.08), 0.95 * park_on)
                add_radial_glow(add_light, px, py, 32.0, (1.0, 0.48, 0.06), 0.22 * park_on)

        if head_on > 1e-3:
            for hx, hy in [(607.0, 1445.0), (625.0, 1445.0), (744.0, 1445.0), (768.0, 1445.0)]:
                add_radial_glow(add_light, hx, hy, 12.0, (1.0, 0.95, 0.80), 1.25 * head_on)
                add_radial_glow(add_light, hx, hy, 42.0, (1.0, 0.84, 0.54), 0.30 * head_on)
            beam_m = np.zeros((H, W), dtype=np.float32)
            for bx, tx0, tx1 in [(616.0, 210.0, 500.0), (756.0, 360.0, 710.0)]:
                pts = np.array(
                    [[bx - 10, 1452], [bx + 10, 1452], [tx1, 1880], [tx0, 1880]],
                    dtype=np.int32,
                )
                cv2.fillPoly(beam_m, [pts], 1.0)
            beam_m = cv2.GaussianBlur(beam_m, (65, 65), 0)
            y_idx = np.arange(H, dtype=np.float32)[:, None]
            fall = np.clip((y_idx - 1448.0) / 70.0, 0.0, 1.0) * np.clip(
                1.0 - np.maximum(0.0, y_idx - 1500.0) / 380.0, 0.0, 1.0
            )
            cb = beam_m * fall * (0.14 + 0.86 * self.wet_mask) * head_on * 0.20
            add_light[:, :, 0] += cb * 1.0
            add_light[:, :, 1] += cb * 0.88
            add_light[:, :, 2] += cb * 0.62
            add_wet_streak(
                add_light, self.wet_mask, 595.0, 1495.0, 1830.0, 44.0, (1.0, 0.90, 0.66), 0.34 * head_on, wet_shimmer
            )
            add_wet_streak(
                add_light, self.wet_mask, 735.0, 1495.0, 1850.0, 52.0, (1.0, 0.90, 0.66), 0.36 * head_on, wet_shimmer
            )

        out = 1.0 - (1.0 - np.clip(img, 0.0, 1.0)) * np.exp(-add_light * 1.15)

        drizzle_env = smoothstep(56.0, 64.0, t)
        if drizzle_env > 1e-3:
            light_luma = np.clip(
                (add_light[:, :, 0] * 0.5 + add_light[:, :, 1] * 0.4 + add_light[:, :, 2] * 0.1) * 2.0,
                0.0,
                1.0,
            )
            light_luma *= (1.0 - self.soffit_mask)
            rain_layer = np.zeros((H, W), dtype=np.float32)
            ys = (self.rain_y + t * self.rain_spd) % H
            xs = (self.rain_x + t * self.rain_spd * 0.11) % W
            for i in range(len(xs)):
                x0 = int(xs[i])
                y0 = int(ys[i])
                l = self.rain_len[i]
                x1 = int(x0 + l * 0.11)
                y1 = int(y0 + l)
                if 0 <= y0 < H and 0 <= x0 < W and light_luma[y0, x0] > 0.08:
                    cv2.line(rain_layer, (x0, y0), (x1, y1), float(self.rain_alpha[i]), 1, cv2.LINE_AA)
            rain_vis = rain_layer * light_luma * drizzle_env * 0.42
            out[:, :, 0] = np.clip(out[:, :, 0] + rain_vis * 1.0, 0.0, 1.0)
            out[:, :, 1] = np.clip(out[:, :, 1] + rain_vis * 0.90, 0.0, 1.0)
            out[:, :, 2] = np.clip(out[:, :, 2] + rain_vis * 0.72, 0.0, 1.0)

        return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="work/image.png")
    ap.add_argument("--preview", action="store_true", help="Render keyframe preview PNGs")
    ap.add_argument("--preview-dir", default="work/previews_v2")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=12)
    ap.add_argument("--out", default="shard_00.mp4")
    args = ap.parse_args()

    scene = SF1977Scene(args.image)

    if args.preview:
        os.makedirs(args.preview_dir, exist_ok=True)
        times = [0.0, 37.5, 61.2, 65.5, 84.0]
        t0 = time.time()
        for ts in times:
            fidx = min(TOTAL_FRAMES - 1, int(round(ts * FPS)))
            frame = scene.render_frame(fidx)
            out_p = os.path.join(args.preview_dir, f"t{ts:05.1f}.png")
            Image.fromarray(frame).save(out_p)
            print(f"Saved {out_p} (frame {fidx})")
        print(f"Rendered {len(times)} previews in {time.time() - t0:.2f}s")
        return

    per = math.ceil(TOTAL_FRAMES / args.shards)
    start = args.shard * per
    end = min(TOTAL_FRAMES, start + per)
    if start >= TOTAL_FRAMES:
        print(f"Shard {args.shard} empty")
        return

    print(f"Shard {args.shard}/{args.shards}: frames {start}..{end - 1} ({end - start} frames) -> {args.out}")
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{W}x{H}",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "12",
        "-pix_fmt",
        "yuv420p",
        "-video_track_timescale",
        "30000",
        args.out,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    t0 = time.time()
    for fidx in range(start, end):
        frame = scene.render_frame(fidx)
        proc.stdin.write(frame.tobytes())
        if (fidx - start + 1) % 50 == 0 or fidx == end - 1:
            dt = time.time() - t0
            fps_eff = (fidx - start + 1) / max(1e-3, dt)
            print(f"  shard {args.shard}: {fidx - start + 1}/{end - start} ({fps_eff:.1f} fps)", flush=True)
    proc.stdin.close()
    ret = proc.wait()
    if ret != 0:
        sys.exit(ret)
    print(f"Shard {args.shard} done in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
