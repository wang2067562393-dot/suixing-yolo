"""生成训练集与测试集（程序合成的示意图）。

用法：
    python -m tools.make_dataset                  # 生成 train + test，并刷新 testset.json
    python -m tools.make_dataset --split train    # 只生成训练集
    python -m tools.make_dataset --per-class 20   # 训练集每类张数
    python -m tools.make_dataset --list           # 只看当前分布，不重新生成

产出：
    data/dataset/train/   训练集图片 + manifest.json
    data/dataset/test/    测试集图片 + manifest.json
    data/dataset/README.md
    data/testset.json     由测试集刷新（tools/eval.py 直接读它）

**这些图是画的，不是拍的。**
本项目不训练模型权重，所以"训练集"的实际用途是**开发集**：迭代提示词、
校准置信度阈值时拿它反复看，测试集留到最后只跑一次。两边的图都由本脚本
按固定随机种子绘制，构图上严格对应标注（画的是井盖缺失，标注就是井盖缺失），
所以它可以用来验证**链路是否跑通、指标口径是否算对**。

但它不能用来宣称真实场景准确率：示意图没有真实照片的光照、遮挡、角度变化，
模型在它上面的表现会明显偏好。要出真实指标，必须用实拍照片替换本目录并重新标注
（`python -m tools.make_testset --dir <你的图片目录>` 可以生成标注模板）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
KB_PATH = ROOT / "data" / "issues.json"
DATASET_DIR = ROOT / "data" / "dataset"
TESTSET_PATH = ROOT / "data" / "testset.json"

W, H = 1024, 768

# 每类生成张数。训练集要覆盖昼夜/远近/轻重各种变体，测试集只做留出验证。
TRAIN_PER_CLASS = 10
TEST_PER_CLASS = 4
TRAIN_NORMAL = 10       # "无问题"样本，用于测误报率
TEST_NORMAL = 8

NORMAL_ID = "NONE"

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
]


@lru_cache(maxsize=None)
def _font(size: int):
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _lerp(a, b, t: float):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


# --------------------------------------------------------------------------
# 画布与透视
# --------------------------------------------------------------------------
#
# 所有物体都按"路面透视"摆位：先选一个深度 t∈[0,1]（0=地平线，1=画面底边），
# 由 t 反算该处的 y、道路半宽和缩放系数。这样不管地平线抬多高、灭点偏多远，
# 灯杆、井盖、护栏都会自动跟着近大远小，不会出现"远处的井盖和近处一样大"。


class Scene:
    def __init__(self, seed: int, night: bool):
        self.rng = random.Random(seed)
        self.night = night
        self.horizon = self.rng.randint(276, 344)
        self.vpx = W // 2 + self.rng.randint(-96, 96)
        self.img = Image.new("RGB", (W, H))
        self.d = ImageDraw.Draw(self.img, "RGBA")

    # --- 透视换算 ---
    def road_y(self, t: float) -> float:
        return self.horizon + t * (H - self.horizon)

    def half_width(self, y: float) -> float:
        # 近处半宽不能太大：早先用 500，画面底边整条都是路面、两侧人行道被挤出画外，
        # 于是"立在人行道上的灯杆/标牌"必然贴着画面边缘甚至跑出去。
        # 370 留出各约 140px 的人行道，物体才摆得下。
        t = min(1.0, max(0.0, (y - self.horizon) / (H - self.horizon)))
        return 40 + t * 330

    def road_x(self, y: float, u: float) -> float:
        """u ∈ [-1,1]，-1 是路左缘，+1 是路右缘。"""
        return self.vpx + u * self.half_width(y)

    def at(self, u: float, t: float):
        """按 (横向, 纵深) 取屏幕坐标与缩放系数——摆物体的统一入口。"""
        y = self.road_y(t)
        return self.road_x(y, u), y, 0.30 + 0.70 * t

    def rgba_draw(self):
        return ImageDraw.Draw(self.img, "RGBA")


def _vgrad(top, bottom) -> Image.Image:
    t = np.linspace(0.0, 1.0, H)[:, None, None]
    arr = np.array(top, float)[None, None, :] * (1 - t) + np.array(bottom, float)[None, None, :] * t
    return Image.fromarray(np.repeat(arr, W, axis=1).astype(np.uint8), "RGB")


def _band(s: Scene, y0: int, y1: int, color, a0: float, a1: float):
    """叠一层竖直渐变（空气透视/雾）。"""
    h = max(1, y1 - y0)
    t = np.linspace(0.0, 1.0, h)[:, None]
    arr = np.zeros((h, W, 4), np.float32)
    arr[:, :, 0:3] = color
    arr[:, :, 3] = (a0 * (1 - t) + a1 * t) * 255
    band = Image.fromarray(arr.astype(np.uint8), "RGBA")
    s.img.paste(band, (0, y0), band)


def _glow(s: Scene, cx: float, cy: float, rx: float, ry: float,
          color, alpha: int = 165, blur: int = 16):
    """局部光晕。只在物体外接矩形上做模糊——整幅模糊一次要几十毫秒，一张图十几个光源就废了。"""
    x0, y0 = int(cx - rx), int(cy - ry)
    x1, y1 = int(cx + rx), int(cy + ry)
    lw, lh = max(2, x1 - x0), max(2, y1 - y0)
    g = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    gd = ImageDraw.Draw(g)
    steps = 12
    for i in range(steps, 0, -1):
        f = i / steps
        a = int(alpha * (1 - f) ** 1.5)
        gd.ellipse([lw / 2 - f * lw / 2, lh / 2 - f * lh / 2,
                    lw / 2 + f * lw / 2, lh / 2 + f * lh / 2], fill=tuple(color) + (a,))
    g = g.filter(ImageFilter.GaussianBlur(max(1, blur)))
    s.img.paste(g, (x0, y0), g)


# --------------------------------------------------------------------------
# 场景底板
# --------------------------------------------------------------------------

def paint_background(s: Scene) -> None:
    rng = s.rng
    if s.night:
        s.img.paste(_vgrad((12, 17, 34), (44, 58, 90)), (0, 0))
        far, near = (30, 36, 54), (72, 74, 82)
        asphalt = (46, 47, 53)
        walk = (78, 79, 84)
    else:
        s.img.paste(_vgrad((126, 174, 224), (224, 237, 247)), (0, 0))
        far, near = (146, 156, 172), (198, 200, 204)
        asphalt = (108, 108, 112)
        walk = (166, 167, 168)

    d = s.d

    # 远景楼群
    x = -60
    while x < W + 60:
        bw = rng.randint(72, 176)
        bh = rng.randint(58, 214)
        top = s.horizon - bh
        col = _lerp(far, near, rng.uniform(0.0, 1.0))
        d.rectangle([x, top, x + bw, s.horizon + 2], fill=col)
        if s.night:
            # 零星亮窗，纯色块太死
            for wy in range(int(top) + 12, s.horizon - 10, 22):
                for wx in range(int(x) + 10, int(x + bw) - 12, 20):
                    if rng.random() < 0.22:
                        d.rectangle([wx, wy, wx + 9, wy + 12], fill=(238, 214, 152, 190))
        x += bw + rng.randint(6, 20)

    # 空气透视：越靠近地平线越糊成天色
    _band(s, s.horizon - 130, s.horizon + 4,
          (206, 216, 230) if not s.night else (58, 70, 100), 0.0, 0.72)

    # 人行道（路面之外的两侧）
    fh = s.half_width(s.horizon)
    nh = s.half_width(H)
    d.polygon([(0, s.horizon), (s.vpx - fh, s.horizon), (s.vpx - nh, H), (0, H)], fill=walk)
    d.polygon([(s.vpx + fh, s.horizon), (W, s.horizon), (W, H), (s.vpx + nh, H)], fill=walk)

    # 路面
    d.polygon([(s.vpx - fh, s.horizon), (s.vpx + fh, s.horizon),
               (s.vpx + nh, H), (s.vpx - nh, H)], fill=asphalt)

    # 人行道铺装分缝。没有这几条线，两侧就是两块纯色板，
    # 物体"立在人行道上"这件事在画面上读不出来。
    seam = _lerp(walk, (0, 0, 0), 0.16) if not s.night else _lerp(walk, (0, 0, 0), 0.30)
    for u in (-1.30, -1.72, 1.30, 1.72):
        y0 = s.road_y(0.02)
        d.line([(s.road_x(y0, u), y0), (s.road_x(H, u), H)], fill=seam, width=2)
    for tt in (0.25, 0.45, 0.68, 0.95):  # 横向分缝
        yy = s.road_y(tt)
        for sgn in (-1, 1):
            d.line([(s.road_x(yy, sgn * 1.02), yy), (s.road_x(yy, sgn * 2.2), yy)],
                   fill=seam, width=2)

    # 路缘石
    curb = _lerp(walk, (255, 255, 255), 0.35) if not s.night else _lerp(walk, (255, 255, 255), 0.18)
    for sign in (-1, 1):
        d.line([(s.vpx + sign * fh, s.horizon), (s.vpx + sign * nh, H)],
               fill=curb, width=5)

    # 车道线：虚线中心线 + 两侧实线
    lane = (216, 216, 210) if not s.night else (188, 188, 182)
    t = 0.02
    while t < 0.96:
        t2 = min(0.96, t + 0.034)
        y1, y2 = s.road_y(t), s.road_y(t2)
        d.polygon([(s.road_x(y1, -0.013), y1), (s.road_x(y1, 0.013), y1),
                   (s.road_x(y2, 0.013), y2), (s.road_x(y2, -0.013), y2)], fill=lane)
        t += 0.086
    for sign in (-1, 1):
        d.polygon([(s.road_x(s.road_y(0.02), sign * 0.938), s.road_y(0.02)),
                   (s.road_x(s.road_y(0.02), sign * 0.966), s.road_y(0.02)),
                   (s.road_x(H, sign * 0.966), H),
                   (s.road_x(H, sign * 0.938), H)], fill=lane)

    # 沥青颗粒
    a = np.asarray(s.img).astype(np.float32)
    grain = np.random.default_rng(rng.randrange(1 << 31)).normal(0, 5.5, (H, W, 1))
    s.img.paste(Image.fromarray(np.clip(a + grain, 0, 255).astype(np.uint8), "RGB"), (0, 0))


# --------------------------------------------------------------------------
# 部件绘制
# --------------------------------------------------------------------------

POLE = (92, 96, 100)


def street_lamp(s: Scene, u: float, t: float, lit: bool,
                label: str | None = None, arm: int = -1, broken: bool = False) -> None:
    """路灯。arm=-1 灯臂向左（伸向路面）。broken 时灯头歪斜、灯罩破损。"""
    x, y, sc = s.at(u, t)
    d = s.d
    h = 430 * sc
    w = max(3, int(13 * sc))
    top = y - h

    d.rectangle([x - w / 2, top, x + w / 2, y], fill=POLE)

    arm_len = 92 * sc
    ax = x + arm * arm_len
    d.line([(x, top + 8 * sc), (ax, top + (18 if broken else 2) * sc)],
           fill=POLE, width=max(3, int(8 * sc)))

    hw, hh = 48 * sc, 16 * sc
    hy = top + (18 if broken else 2) * sc
    if broken:
        # 灯罩脱落、灯头下垂：不用画得很细，歪一下就够辨识
        d.polygon([(ax - hw / 2, hy), (ax + hw / 2, hy - 6 * sc),
                   (ax + hw / 2 - 6 * sc, hy + hh * 1.6), (ax - hw / 2 + 4 * sc, hy + hh * 1.5)],
                  fill=(74, 76, 80))
    else:
        d.rounded_rectangle([ax - hw / 2, hy, ax + hw / 2, hy + hh],
                            radius=max(2, int(6 * sc)),
                            fill=(214, 214, 206) if lit else (86, 88, 92))

    if lit:
        _glow(s, ax, hy + hh, 132 * sc, 96 * sc, (255, 224, 146), 170, int(20 * sc + 6))
        # 地面光斑
        py = s.road_y(min(0.99, t + 0.10))
        _glow(s, s.road_x(py, u + arm * 0.10), py, 168 * sc, 44 * sc,
              (250, 226, 168), 92, int(22 * sc + 6))
        d.ellipse([ax - hw / 2 + 4, hy + hh - 4, ax + hw / 2 - 4, hy + hh + 2],
                  fill=(255, 240, 196))

    if label:
        fs = max(9, int(16 * sc))
        f = _font(fs)
        tw = d.textlength(label, font=f)
        # 铭牌挂在灯臂那一侧（也就是朝路面的一侧）。挂外侧的话，
        # 近处灯杆本来就贴着画面边，牌子会直接被裁掉。
        px = x + (arm * (w / 2 + 5 * sc)) - (tw + 9 if arm < 0 else 0)
        py = y - h * 0.40
        d.rectangle([px, py, px + tw + 9, py + fs + 7], fill=(236, 236, 228))
        d.text((px + 4, py + 3), label, font=f, fill=(38, 38, 38))


def manhole(s: Scene, u: float, t: float, kind: str, label: str | None = None) -> None:
    """井盖。kind: missing 缺失 / broken 破损 / shifted 移位。"""
    x, y, sc = s.at(u, t)
    d = s.d
    rx = 82 * sc
    ry = rx * 0.42
    seat = (150, 148, 142)

    # 井座圈
    d.ellipse([x - rx - 7 * sc, y - ry - 4 * sc, x + rx + 7 * sc, y + ry + 4 * sc],
              fill=(118, 116, 110))
    d.ellipse([x - rx, y - ry, x + rx, y + ry], fill=(96, 94, 90))

    if kind == "missing":
        # 洞口。内壁下半圈受一点环境光，全黑会像贴了张椭圆贴纸
        d.ellipse([x - rx, y - ry, x + rx, y + ry], fill=(16, 16, 19))
        d.arc([x - rx * 0.86, y - ry * 0.7, x + rx * 0.86, y + ry * 1.5],
              200, 340, fill=(84, 80, 74), width=max(2, int(8 * sc)))
        for _ in range(7):  # 破损边缘
            a = s.rng.uniform(0, 2 * math.pi)
            d.line([(x + rx * 0.92 * math.cos(a), y + ry * 0.92 * math.sin(a)),
                    (x + rx * 1.12 * math.cos(a), y + ry * 1.12 * math.sin(a))],
                   fill=(60, 58, 55), width=max(2, int(5 * sc)))
    elif kind == "ok":
        # 完好的井盖。必须单独画：早先它落到下面的 else 分支里被当成破损，
        # 于是"旁边放一个完好的做对比"反而变成两个都坏了。
        d.ellipse([x - rx, y - ry, x + rx, y + ry],
                  fill=(112, 110, 106), outline=(70, 68, 66), width=max(1, int(3 * sc)))
        d.ellipse([x - rx * 0.76, y - ry * 0.76, x + rx * 0.76, y + ry * 0.76],
                  outline=(90, 88, 84), width=max(1, int(2 * sc)))
        for i in range(8):  # 放射状肋条
            a = 2 * math.pi * i / 8
            d.line([(x + rx * 0.28 * math.cos(a), y + ry * 0.28 * math.sin(a)),
                    (x + rx * 0.94 * math.cos(a), y + ry * 0.94 * math.sin(a))],
                   fill=(90, 88, 84), width=max(1, int(2 * sc)))
    elif kind == "shifted":
        # 井盖被顶起、错开井座
        ox, oy = rx * 0.34, ry * 0.46
        d.ellipse([x - rx + ox, y - ry + oy, x + rx + ox, y + ry + oy],
                  fill=(104, 102, 98), outline=(64, 62, 60), width=max(1, int(2 * sc)))
        d.ellipse([x - rx * 0.7 + ox, y - ry * 0.7 + oy, x - rx * 0.1 + ox, y - ry * 0.1 + oy],
                  fill=(126, 124, 118))
    else:  # broken
        d.ellipse([x - rx, y - ry, x + rx, y + ry],
                  fill=(104, 102, 98), outline=(62, 60, 58), width=max(1, int(3 * sc)))
        # 放射状裂纹
        for i in range(6):
            a = 2 * math.pi * i / 6 + s.rng.uniform(-0.3, 0.3)
            pts = [(x, y)]
            for k in range(1, 4):
                f = k / 3
                pts.append((x + rx * f * math.cos(a) + s.rng.uniform(-6, 6) * sc,
                            y + ry * f * math.sin(a) + s.rng.uniform(-4, 4) * sc))
            d.line(pts, fill=(30, 30, 33), width=max(1, int(3 * sc)))
        # 缺口
        g = [(x + rx * 0.15, y - ry * 0.5), (x + rx * 0.8, y - ry * 0.75),
             (x + rx * 1.0, y + ry * 0.1), (x + rx * 0.45, y + ry * 0.4)]
        d.polygon(g, fill=(20, 20, 22))

    if label and kind != "missing":
        fs = max(8, int(15 * sc))
        f = _font(fs)
        tw = d.textlength(label, font=f)
        d.text((x - tw / 2, y - fs * 0.62), label, font=f, fill=(198, 196, 188))


def pothole(s: Scene, u: float, t: float, severity: float = 1.0) -> None:
    x, y, sc = s.at(u, t)
    d = s.d
    rng = s.rng
    pts = []
    n = 13
    for i in range(n):
        a = 2 * math.pi * i / n
        rr = (58 + rng.uniform(-15, 22)) * sc * severity
        pts.append((x + rr * math.cos(a), y + rr * 0.48 * math.sin(a)))
    d.polygon(pts, fill=(34, 34, 37))
    d.line(pts + [pts[0]], fill=(128, 126, 120), width=max(2, int(4 * sc)))
    # 坑底碎石与积水反光，避免死黑一片
    for _ in range(14):
        px = x + rng.uniform(-1, 1) * 56 * sc * severity
        py = y + rng.uniform(-1, 1) * 26 * sc * severity
        r = rng.uniform(1.5, 4.5) * sc
        d.ellipse([px - r, py - r * 0.6, px + r, py + r * 0.6],
                  fill=rng.choice([(70, 68, 64), (52, 51, 50), (92, 90, 84)]))
    if s.night:
        d.ellipse([x - 30 * sc, y - 8 * sc, x + 6 * sc, y + 6 * sc], fill=(58, 62, 74, 190))
    # 周边龟裂
    for _ in range(8):
        a = rng.uniform(0, 2 * math.pi)
        p0 = (x + 60 * sc * severity * math.cos(a), y + 29 * sc * severity * math.sin(a))
        pts2 = [p0]
        for k in range(3):
            p0 = (p0[0] + rng.uniform(8, 26) * sc * math.cos(a + rng.uniform(-0.5, 0.5)),
                  p0[1] + rng.uniform(8, 26) * sc * math.sin(a + rng.uniform(-0.5, 0.5)))
            pts2.append(p0)
        d.line(pts2, fill=(74, 73, 70), width=max(1, int(2 * sc)))


def _box3d(d, x: float, y: float, w: float, h: float, dep: float, base) -> None:
    """一个简易立方体：正面 + 顶面 + 侧面。"""
    top = y - h
    d.rectangle([x, top, x + w, y], fill=base)
    d.polygon([(x, top), (x + dep, top - dep * 0.62), (x + w + dep, top - dep * 0.62),
               (x + w, top)], fill=_lerp(base, (255, 255, 255), 0.22))
    d.polygon([(x + w, top), (x + w + dep, top - dep * 0.62), (x + w + dep, y - dep * 0.62),
               (x + w, y)], fill=_lerp(base, (0, 0, 0), 0.28))


def obstacle(s: Scene, u: float, t: float, kind: str = "pile") -> None:
    x, y, sc = s.at(u, t)
    d = s.d
    rng = s.rng
    if kind == "cone":
        for i in range(rng.randint(3, 5)):
            cx = x + (i - 1.5) * 62 * sc
            cy = y + i * 9 * sc
            h = 62 * sc
            d.polygon([(cx, cy - h), (cx - 17 * sc, cy), (cx + 17 * sc, cy)], fill=(226, 108, 34))
            d.rectangle([cx - 12 * sc, cy - h * 0.62, cx + 12 * sc, cy - h * 0.44],
                        fill=(238, 238, 234))
            d.ellipse([cx - 24 * sc, cy - 7 * sc, cx + 24 * sc, cy + 7 * sc], fill=(196, 92, 28))
    else:
        # 一堆物料/纸箱占道
        base = rng.choice([(178, 150, 108), (150, 132, 110), (120, 126, 134), (166, 118, 92)])
        _box3d(d, x - 66 * sc, y + 6 * sc, 84 * sc, 74 * sc, 30 * sc, base)
        _box3d(d, x + 24 * sc, y - 2 * sc, 62 * sc, 54 * sc, 24 * sc,
               _lerp(base, (255, 255, 255), 0.12))
        for _ in range(9):  # 散落碎块
            px = x + rng.uniform(-1, 1) * 110 * sc
            py = y + rng.uniform(0, 1) * 30 * sc
            r = rng.uniform(4, 11) * sc
            d.ellipse([px - r, py - r * 0.7, px + r, py + r * 0.7],
                      fill=rng.choice([(96, 92, 86), (134, 128, 118), (72, 70, 68)]))
    # 警示锥/反光带
    if kind != "cone" and rng.random() < 0.7:
        for i, off in enumerate((-96, 104)):
            cx = x + off * sc
            d.polygon([(cx, y - 58 * sc), (cx - 16 * sc, y), (cx + 16 * sc, y)], fill=(226, 108, 34))
            d.rectangle([cx - 11 * sc, y - 38 * sc, cx + 11 * sc, y - 25 * sc], fill=(238, 238, 234))


def guardrail(s: Scene, t_from: float, t_to: float, broken: bool, u: float = 0.86) -> None:
    """沿路纵深方向的护栏。broken 时抽掉中间几根立柱并让横杆断开下垂。"""
    posts = 9
    d = s.d
    rng = s.rng
    coords = []
    for i in range(posts + 1):
        t = t_from + (t_to - t_from) * i / posts
        x, y, sc = s.at(u, t)
        h = 118 * sc
        coords.append((x, y, h, sc, i))

    broken_idx = {4, 5} if broken else set()
    rail = (200, 202, 206) if not s.night else (148, 150, 156)
    for x, y, h, sc, i in coords:
        if i in broken_idx:
            continue  # 立柱缺失
        # 只有断口两侧的柱子歪——整排都歪的话看上是"这段护栏本来就潦草"，
        # 而不是"中间被撞坏了一节"
        lean = rng.uniform(-0.30, 0.30) * (1 if i % 2 else -1) if any(
            abs(i - b) <= 1 for b in broken_idx
        ) else 0.0
        d.line([(x, y), (x + lean * h, y - h)], fill=(124, 126, 132),
               width=max(2, int(9 * sc)))

    # 横杆按"连贯段"画：立柱缺失的地方横杆也跟着断开，
    # 断口那一端往下坠一截，比一根笔直贯通的杆子更像撞坏的。
    runs: list[list] = []
    cur: list = []
    for post in coords:
        if post[4] in broken_idx:
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append(post)
    if cur:
        runs.append(cur)

    for run in runs:
        # 断口在 run 的哪一头：断口编号比段首编号小就是左端断
        broken_left = broken and run[0][4] != coords[0][4]
        broken_right = broken and run[-1][4] != coords[-1][4]
        for frac in (0.62, 0.90):
            pts = [(x, y - h * frac) for x, y, h, sc, _ in run]
            if broken_left:
                pts[0] = (pts[0][0], pts[0][1] + run[0][2] * 0.34)
            if broken_right:
                pts[-1] = (pts[-1][0], pts[-1][1] + run[-1][2] * 0.34)
            d.line(pts, fill=rail, width=max(3, int(13 * run[0][3])))


def road_sign(s: Scene, u: float, t: float, kind: str) -> None:
    """交通标牌。kind: tilted 倾斜 / broken 破损 / missing 缺失（只剩杆）。"""
    x, y, sc = s.at(u, t)
    d = s.d
    h = 330 * sc
    top = y - h
    lean = {"tilted": 0.20, "broken": 0.05, "missing": 0.0}[kind]
    px = x + lean * h
    d.line([(x, y), (px, top)], fill=(120, 122, 126), width=max(3, int(11 * sc)))

    if kind == "missing":
        # 只剩杆和一道空抱箍。不画抱箍的话，一根光杆看不出"牌子被拆了"
        d.ellipse([x - 26 * sc, y - 8 * sc, x + 26 * sc, y + 8 * sc], fill=(96, 96, 100))
        d.rectangle([px - 44 * sc, top + 26 * sc, px + 44 * sc, top + 40 * sc],
                    fill=(104, 106, 110))
        d.rectangle([px - 44 * sc, top + 74 * sc, px + 44 * sc, top + 88 * sc],
                    fill=(104, 106, 110))
        for sx in (-40, 40):
            d.line([(px + sx * sc, top + 20 * sc), (px + sx * sc, top + 94 * sc)],
                   fill=(88, 90, 94), width=max(1, int(3 * sc)))
        return

    pw, ph = 132 * sc, 96 * sc
    box = [px - pw / 2, top, px + pw / 2, top + ph]
    d.rounded_rectangle(box, radius=max(2, int(6 * sc)),
                        fill=(34, 90, 186), outline=(232, 234, 238), width=max(2, int(5 * sc)))
    # 牌面图案：箭头 + 文字条，不画具体字，靠形状表达"这是标牌"
    d.line([(box[0] + 18 * sc, box[1] + ph * 0.5), (box[2] - 18 * sc, box[1] + ph * 0.5)],
           fill=(238, 240, 244), width=max(2, int(7 * sc)))
    d.polygon([(box[2] - 18 * sc, box[1] + ph * 0.5 - 11 * sc),
               (box[2] - 2 * sc, box[1] + ph * 0.5),
               (box[2] - 18 * sc, box[1] + ph * 0.5 + 11 * sc)], fill=(238, 240, 244))

    if kind == "broken":
        # 裂开一角的牌面
        d.polygon([(box[0] + pw * 0.42, box[3]), (box[2], box[3] - ph * 0.18),
                   (box[2], box[3]), ], fill=(22, 24, 28))
        for i in range(4):
            a = 0.4 + i * 0.35
            d.line([(box[0] + pw * a, box[1] + ph * 0.1),
                    (box[0] + pw * (a + 0.1), box[1] + ph * 0.85)],
                   fill=(18, 22, 30), width=max(1, int(3 * sc)))


def puddle(s: Scene, u: float, t: float, size: float = 1.0) -> None:
    """路面积水。带天空反光和夜间灯光倒影。"""
    x, y, sc = s.at(u, t)
    rng = s.rng
    rx, ry = 200 * sc * size, 62 * sc * size

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    pts = []
    n = 16
    for i in range(n):
        a = 2 * math.pi * i / n
        f = 0.78 + rng.uniform(0, 0.36)
        pts.append((x + rx * f * math.cos(a), y + ry * f * math.sin(a)))
    water = (58, 72, 92) if s.night else (86, 104, 124)
    ld.polygon(pts, fill=water + (232,))

    # 反光条纹：水面越平，倒影越成条
    if s.night:
        for _ in range(5):
            lx = x + rng.uniform(-0.8, 0.8) * rx
            lw2 = rng.uniform(10, 30) * sc
            ld.line([(lx, y - ry * 0.72), (lx + rng.uniform(-8, 8), y + ry * 0.72)],
                    fill=(246, 220, 150, 130), width=max(2, int(lw2 * 0.3)))
    else:
        ld.ellipse([x - rx * 0.86, y - ry * 0.7, x + rx * 0.86, y + ry * 0.72],
                   fill=(168, 196, 220, 118))
        ld.ellipse([x - rx * 0.4, y - ry * 0.42, x + rx * 0.44, y + ry * 0.5],
                   fill=(206, 224, 240, 92))

    # 涟漪
    for _ in range(4):
        cx = x + rng.uniform(-0.7, 0.7) * rx
        cy = y + rng.uniform(-0.6, 0.6) * ry
        rr = rng.uniform(12, 40) * sc
        ld.ellipse([cx - rr, cy - rr * 0.34, cx + rr, cy + rr * 0.34],
                   outline=(226, 236, 246, 96), width=max(1, int(2 * sc)))

    layer = layer.filter(ImageFilter.GaussianBlur(max(2, int(7 * sc))))
    s.img.paste(layer, (0, 0), layer)


def fallen_tree(s: Scene, side: int, t: float, cross: float) -> None:
    """倒伏行道树：根在人行道上，树身横倒在路面。

    端点用 road_x 按"人行道 → 路面另一侧"算，而不是从根部加一个固定像素长度。
    固定长度在近处会直接冲出画面（早先整棵树有一半在画外，只剩个树桩）。
    """
    d = s.d
    rng = s.rng
    x, y, sc = s.at(side * 1.06, t)
    # 树梢落在路面偏另一侧，且比根部稍近——倒下来是斜着压过马路的
    tx, ty, tsc = s.at(-side * cross, min(0.97, t + 0.09))

    # 断根处翻起的土盘
    d.ellipse([x - 44 * sc, y - 18 * sc, x + 44 * sc, y + 18 * sc], fill=(58, 44, 34))
    d.ellipse([x - 30 * sc, y - 34 * sc, x + 62 * sc, y + 6 * sc], fill=(48, 48, 46))

    # 树干：根部粗、梢部细
    steps = 18
    pts = []
    for i in range(steps + 1):
        f = i / steps
        pts.append((x + (tx - x) * f,
                    y + (ty - y) * f - math.sin(f * math.pi) * 26 * sc))
    thickness = [34 * sc * (1 - i / steps) + 6 * min(sc, tsc) for i in range(steps + 1)]
    d.polygon(pts + [(px, py + thickness[i]) for i, (px, py) in reversed(list(enumerate(pts)))],
              fill=(78, 58, 42))
    for i in range(0, steps, 2):  # 树皮纹理
        px, py = pts[i]
        d.line([(px, py), (px, py + thickness[i])], fill=(60, 44, 32), width=max(1, int(2 * sc)))

    # 树冠：压在路面上的枝叶
    hx, hy = pts[-1]
    for _ in range(17):
        ox = hx + rng.uniform(-1, 1) * 118 * tsc
        oy = hy + rng.uniform(-1, 0.35) * 62 * tsc
        r = rng.uniform(24, 54) * tsc
        d.ellipse([ox - r, oy - r * 0.78, ox + r, oy + r * 0.78],
                  fill=rng.choice([(46, 82, 48), (38, 70, 42), (56, 94, 52)]))
    # 沿途散落的断枝
    for _ in range(11):
        f = rng.uniform(0.15, 1.0)
        px = x + (tx - x) * f + rng.uniform(-40, 40) * sc
        py = y + (ty - y) * f + rng.uniform(0, 40) * sc
        d.line([(px, py), (px + rng.uniform(-34, 34) * sc, py + rng.uniform(-10, 10) * sc)],
               fill=(72, 54, 40), width=max(1, int(4 * sc)))


def sagging_cable(s: Scene, t: float, dropped: bool) -> None:
    """架空线缆。dropped 时其中一根断落、垂到接近路面。

    线杆必须站在人行道上、且够高够粗——早先按 t 和 ±1.05 直接算屏幕坐标，
    近处路宽 500 多像素，杆子被推到画面最外侧，只剩两条几乎看不见的细线，
    整张图完全读不出"线缆脱落"。
    """
    d = s.d
    # 挑一侧有空间的人行道立杆，另一侧在画面外的部分不管
    side = 1 if s.vpx < W // 2 else -1
    u_far, u_near = side * 1.04, -side * 1.04

    def pole(u: float, t_pole: float):
        px, py, psc = s.at(u, t_pole)
        h = 340 * psc
        d.rectangle([px - 7 * psc, py - h, px + 7 * psc, py + 5], fill=(88, 90, 94))
        d.rectangle([px - 11 * psc, py - 6, px + 11 * psc, py + 5], fill=(70, 72, 76))
        # 横担
        d.line([(px - 34 * psc, py - h + 22 * psc), (px + 34 * psc, py - h + 22 * psc)],
               fill=(78, 80, 84), width=max(2, int(7 * psc)))
        return px, py - h + 22 * psc, psc

    x1, y1, sc1 = pole(u_far, t)
    x2, y2, sc2 = pole(u_near, t + 0.12)   # 近处那根更靠前，画面才有纵深

    def curve(ax, ay, bx, by, sag, n=48):
        out = []
        for i in range(n + 1):
            f = i / n
            out.append((ax + (bx - ax) * f, ay + (by - ay) * f + sag * 4 * f * (1 - f)))
        return out

    wire = (40, 42, 46)
    # 完好的一根：只带自然弧垂。笔直的线看着像假的
    for off, sag, wd in ((-12 * sc1, 14, 4), (6 * sc1, 22, 3)):
        d.line(curve(x1, y1 + off, x2, y2 + off, sag), fill=wire, width=wd)

    if not dropped:
        return

    # 断落的一根：弧垂大到最低点接近那一段的路面，末端再垂下一截
    road_here = s.road_y(min(0.97, t + 0.06))
    sag = max(60.0, (road_here - 34) - y1)
    pts = curve(x1, y1, x2, y2, sag)
    d.line(pts, fill=(30, 32, 36), width=6)
    # 断头：从最低点附近垂下来，带一点弯，别画成一根竖线。
    # 长度按画面剩余高度截断——否则尾巴直接捅出画外，看着像被裁掉了一截。
    mx, my = pts[int(len(pts) * 0.5)]
    room = max(30.0, H - my - 24)
    tail = [(mx, my),
            (mx + 16 * sc1, my + room * 0.36),
            (mx + 6 * sc1, my + room * 0.70),
            (mx + 20 * sc1, my + room)]
    d.line(tail, fill=(30, 32, 36), width=5)

    # 夜里的反光。线缆本身很暗，没有高光就糊进路面了
    if s.night:
        d.line(pts[: len(pts) // 2], fill=(96, 98, 104), width=2)
        d.line(tail[:3], fill=(96, 98, 104), width=2)


def garbage_pile(s: Scene, u: float, t: float) -> None:
    """垃圾杂物堆放。"""
    x, y, sc = s.at(u, t)
    d = s.d
    rng = s.rng
    bag_colors = [(38, 42, 48), (52, 56, 62), (86, 84, 78), (60, 74, 58), (150, 146, 138)]
    for _ in range(rng.randint(9, 15)):
        bx = x + rng.uniform(-1, 1) * 150 * sc
        by = y + rng.uniform(-0.5, 0.6) * 46 * sc
        r = rng.uniform(20, 40) * sc
        d.ellipse([bx - r, by - r * 0.82, bx + r, by + r * 0.82],
                  fill=rng.choice(bag_colors))
        d.arc([bx - r, by - r * 0.82, bx + r, by + r * 0.82], 200, 340,
              fill=(120, 118, 112), width=max(1, int(2 * sc)))
    # 纸箱与散件
    _box3d(d, x - 120 * sc, y + 4 * sc, 56 * sc, 44 * sc, 20 * sc, (168, 146, 112))
    for _ in range(12):
        px = x + rng.uniform(-1, 1) * 210 * sc
        py = y + rng.uniform(-0.2, 1) * 58 * sc
        d.rectangle([px, py, px + rng.uniform(6, 20) * sc, py + rng.uniform(3, 9) * sc],
                    fill=rng.choice([(196, 190, 176), (128, 122, 112), (92, 100, 90)]))


# --------------------------------------------------------------------------
# 每类问题的构图
# --------------------------------------------------------------------------

LAMP_LABELS = ["0731-1024", "0731-1187", "0731-2053", "0731-0876", "0731-1342", "0731-3091"]
MANHOLE_LABELS = ["雨 0731", "污 1102", "通 0731", "电 0731", "讯 0731"]


def compose(scene: Scene, issue_id: str):
    """按问题类型摆场景。返回 (facility_id 或 None)。"""
    rng = scene.rng
    t = rng.uniform(0.62, 0.92)     # 主体纵深
    u = rng.uniform(-0.45, 0.45)    # 主体横向（路面内）
    # 灭点偏左就在右侧人行道摆东西，反之亦然：近处路面半宽 500 多像素，
    # 往灭点同侧摆会直接被推到画面外。
    side = 1 if scene.vpx < W // 2 else -1

    if issue_id == "C01":  # 路灯故障
        label = rng.choice(LAMP_LABELS)
        # 三根灯沿同一侧人行道依次排开：旁边亮着，才看得出"这根不亮"。
        # 坏的那根放最近、最大、最显眼。
        # 必须由远及近画——反过来近处的杆会被远处的盖住，铭牌上会横穿一根别人的杆子。
        for k, t_off in reversed(list(enumerate((0.0, 0.20, 0.38)))):
            broken = k == 0
            lit = scene.night and not broken      # 白天灯本来就都灭着
            dmg = broken and not scene.night      # 所以白天改用"灯头破损"表达故障
            street_lamp(scene, side * rng.uniform(1.03, 1.10), t - t_off,
                        lit=lit, label=label if broken else None,
                        arm=-side, broken=dmg)
        return label
    if issue_id == "C02":  # 井盖
        kind = rng.choice(["missing", "broken", "shifted"])
        label = rng.choice(MANHOLE_LABELS)
        manhole(scene, u, t, kind, label)
        if rng.random() < 0.6:  # 旁边再放一个完好的，做对比
            manhole(scene, u + rng.choice([-0.5, 0.55]), t - 0.18, "ok", None)
        return label if kind != "missing" else None
    if issue_id == "C03":  # 路面破损
        pothole(scene, u, t, rng.uniform(0.8, 1.5))
        if rng.random() < 0.5:
            pothole(scene, u + rng.uniform(-0.5, 0.5), t - rng.uniform(0.1, 0.25),
                    rng.uniform(0.5, 0.9))
        return None
    if issue_id == "C04":  # 障碍物占道
        obstacle(scene, u, t, rng.choice(["pile", "cone"]))
        return None
    if issue_id == "C05":  # 护栏损坏
        guardrail(scene, 0.30, 0.98, broken=True, u=side * rng.uniform(0.88, 0.96))
        return None
    if issue_id == "C06":  # 标牌损毁
        road_sign(scene, side * rng.uniform(1.04, 1.14), t,
                  rng.choice(["tilted", "broken", "missing"]))
        return None
    if issue_id == "C07":  # 道路积水
        puddle(scene, u, t, rng.uniform(0.85, 1.4))
        return None
    if issue_id == "C08":  # 树木倒伏
        fallen_tree(scene, side, t, cross=rng.uniform(0.35, 0.85))
        return None
    if issue_id == "C09":  # 线缆脱落
        sagging_cable(scene, t, dropped=True)
        return None
    if issue_id == "C10":  # 垃圾堆放
        garbage_pile(scene, side * rng.uniform(0.72, 0.95), t)
        if rng.random() < 0.5:
            garbage_pile(scene, side * rng.uniform(0.45, 0.7), t - rng.uniform(0.08, 0.2))
        return None

    if issue_id == NORMAL_ID:  # 正常场景，用于测误报
        if scene.night:
            for k, t_off in reversed(list(enumerate((0.0, 0.20, 0.38)))):
                street_lamp(scene, side * rng.uniform(1.03, 1.10), t - t_off, lit=True,
                            label=rng.choice(LAMP_LABELS) if k == 0 else None, arm=-side)
        else:
            if rng.random() < 0.5:
                manhole(scene, u, t, "ok", rng.choice(MANHOLE_LABELS))
            if rng.random() < 0.5:
                guardrail(scene, 0.30, 0.98, broken=False, u=side * rng.uniform(0.88, 0.96))
        return None

    raise ValueError(f"未知问题类型：{issue_id}")


def apply_post(img: Image.Image, rng: random.Random) -> Image.Image:
    """收尾：暗角 + 轻微色偏，避免整批图看起来像同一张换了个零件。"""
    a = np.asarray(img).astype(np.float32)
    yy, xx = np.mgrid[0:H, 0:W]
    r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
    a *= (1.0 - 0.32 * np.clip(r - 0.42, 0, 1.6) ** 1.5)[:, :, None]
    a *= np.array([1.0 + rng.uniform(-0.03, 0.03),
                   1.0 + rng.uniform(-0.03, 0.03),
                   1.0 + rng.uniform(-0.03, 0.03)])[None, None, :]
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), "RGB")


# --------------------------------------------------------------------------
# 生成
# --------------------------------------------------------------------------

def render_one(issue_id: str, seed: int) -> tuple[Image.Image, str | None, bool]:
    roll = random.Random(seed * 7 + 1).random()
    night = roll < 0.5
    if issue_id == "C01":
        # 路灯故障白天很难体现"不亮"，按 evidence_hint 偏向夜间
        night = roll < 0.75
    elif issue_id == "C07":
        night = roll < 0.3

    scene = Scene(seed, night)
    paint_background(scene)
    facility_id = compose(scene, issue_id)
    return apply_post(scene.img, scene.rng), facility_id, night


def load_kb() -> tuple[list[dict], dict[str, dict]]:
    data = json.loads(KB_PATH.read_text(encoding="utf-8"))
    issues = data["issues"]
    return issues, {it["id"]: it for it in issues}


def build_split(split: str, per_class: int, n_normal: int, kb: dict[str, dict]) -> list[dict]:
    out_dir = DATASET_DIR / split
    out_dir.mkdir(parents=True, exist_ok=True)

    # 种子由 split 决定：同一个 split 每次生成结果完全一致，换 split 则图不同，
    # 训练集和测试集之间不会出现重复图。
    salt = 1000 if split == "train" else 7000
    plan = [(iid, per_class) for iid in kb]
    plan.append((NORMAL_ID, n_normal))

    items: list[dict] = []
    for issue_id, n in plan:
        for i in range(n):
            # 种子必须走 hashlib：Python 的字符串 hash() 每个进程加盐，
            # 用它算种子会导致每次运行生成不同的图，"可复现"就成了空话。
            key = hashlib.md5(f"{split}:{issue_id}:{i}".encode()).hexdigest()
            seed = salt + int(key[:8], 16) % 100000
            img, facility_id, night = render_one(issue_id, seed)
            name = f"{issue_id}_{i + 1:03d}.jpg"
            img.save(out_dir / name, "JPEG", quality=86, optimize=True)

            entry = kb.get(issue_id)
            items.append({
                "image": f"data/dataset/{split}/{name}",
                "gt_is_issue": issue_id != NORMAL_ID,
                "gt_issue_id": "" if issue_id == NORMAL_ID else issue_id,
                "gt_issue_name": "" if issue_id == NORMAL_ID else entry["name"],
                "gt_facility_id": facility_id,
                "night": night,
                "note": "无问题场景（测误报）" if issue_id == NORMAL_ID else "",
            })
    return items


def write_manifest(split: str, items: list[dict], kb: dict[str, dict]) -> Path:
    by_issue: dict[str, int] = {}
    for it in items:
        key = it["gt_issue_id"] or "无问题"
        by_issue[key] = by_issue.get(key, 0) + 1

    payload = {
        "split": split,
        "synthetic": True,
        "version": "1.0",
        "created": datetime.now().isoformat(timespec="seconds"),
        "image_size": [W, H],
        "total": len(items),
        "by_issue": by_issue,
        "labels": {iid: e["name"] for iid, e in kb.items()},
        "disclaimer": (
            "图片由 tools/make_dataset.py 程序绘制，不是实拍照片。"
            "构图与标注一一对应，可用于跑通评测链路与核对指标口径；"
            "不能据此宣称真实场景准确率。"
        ),
        "items": items,
    }
    path = DATASET_DIR / split / "manifest.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_testset(test_items: list[dict]) -> Path:
    """把测试集同步成 tools/eval.py 直接可读的格式，省掉手工标注。"""
    payload = {
        "version": "2.0",
        "synthetic": True,
        "created": datetime.now().isoformat(timespec="seconds"),
        "total": len(test_items),
        "items": test_items,
        "_comment": (
            "由 python -m tools.make_dataset 从 data/dataset/test/ 自动生成，"
            "标注与图片构图一一对应，可放心用于跑通 tools/eval.py 与 tools/ablation.py。"
            "**但图片是程序绘制的示意图，不是实拍照片**——在它上面得到的准确率会明显高于真实场景，"
            "不能作为真实性能对外宣称。正式测评请用实拍照片替换后重新标注。"
        ),
    }
    TESTSET_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return TESTSET_PATH


def write_readme(kb: dict[str, dict], splits: dict[str, list[dict]]) -> Path:
    lines = [
        "# 数据集说明",
        "",
        "> ⚠️ **本目录所有图片均由 `tools/make_dataset.py` 程序绘制，不是实拍照片。**",
        "> 构图与标注严格一一对应（画的是井盖缺失，标注就是井盖缺失），因此可以用来",
        "> 跑通评测链路、核对指标口径、做提示词迭代的回归。但示意图缺少真实照片的",
        "> 光照、遮挡、拍摄角度与背景干扰，模型在它上面的表现会明显偏好——**不能据此",
        "> 对外宣称真实场景准确率**。正式测评请用实拍照片替换本目录并重新标注。",
        "",
        "## 目录",
        "",
        "| 目录 | 用途 | 张数 |",
        "|---|---|---|",
    ]
    for split, items in splits.items():
        use = "开发集：迭代提示词、校准置信度阈值时反复看" if split == "train" \
            else "留出集：最后只跑一次，产出指标表"
        lines.append(f"| `data/dataset/{split}/` | {use} | {len(items)} |")

    lines += [
        "",
        "每个 split 下的 `manifest.json` 是机读标注，字段与 `data/testset.json` 一致：",
        "",
        "```json",
        '{',
        '  "image": "data/dataset/test/C01_001.jpg",',
        '  "gt_is_issue": true,',
        '  "gt_issue_id": "C01",',
        '  "gt_issue_name": "路灯故障",',
        '  "gt_facility_id": "0731-1024"',
        '}',
        "```",
        "",
        "`gt_facility_id` 是画面里真实画出来的设施编号（灯杆铭牌 / 井盖铭文）。这条标注存在的",
        "意义是：设施编号提取是「上报要素完整率」的一项，而只有画面里真的有编号、且标注知道",
        "它是什么，才能判断模型是**读出来了**还是**编了一个**。",
        "",
        "## 类别分布",
        "",
    ]

    header = "| 编号 | 问题类型 | " + " | ".join(splits) + " |"
    lines += [header, "|---|---|" + "---|" * len(splits)]
    for iid, entry in kb.items():
        counts = [str(sum(1 for it in items if it["gt_issue_id"] == iid)) for items in splits.values()]
        lines.append(f"| {iid} | {entry['name']} | " + " | ".join(counts) + " |")
    normal = [str(sum(1 for it in items if not it["gt_is_issue"])) for items in splits.values()]
    lines.append("| — | 无问题（测误报） | " + " | ".join(normal) + " |")

    lines += [
        "",
        "## 复现",
        "",
        "```bash",
        "python -m tools.make_dataset                 # 重新生成两个 split",
        "python -m tools.make_dataset --per-class 20  # 加量",
        "python -m tools.make_dataset --list          # 只看分布",
        "```",
        "",
        "随机种子由 split 名派生，同一 split 重复生成结果完全一致；两个 split 用不同种子，",
        "因此不会出现训练集和测试集里同一张图的情况。",
        "",
        "## 换成实拍照片",
        "",
        "1. 把照片放进 `data/dataset/test/`；",
        "2. `python -m tools.make_testset --dir data/dataset/test` 生成标注模板并填写；",
        "3. `python -m tools.eval` 重新测评。",
        "",
    ]
    path = DATASET_DIR / "README.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="生成训练集/测试集（程序合成的示意图）")
    parser.add_argument("--split", choices=["train", "test", "both"], default="both")
    parser.add_argument("--per-class", type=int, default=None, help="每个问题类型生成几张")
    parser.add_argument("--normal", type=int, default=None, help="额外生成几张无问题图")
    parser.add_argument("--list", action="store_true", help="只打印现有分布，不重新生成")
    args = parser.parse_args()

    issues, kb = load_kb()
    print(f"知识库：{len(issues)} 类问题（{KB_PATH.relative_to(ROOT)}）")

    if args.list:
        for split in ("train", "test"):
            path = DATASET_DIR / split / "manifest.json"
            if not path.exists():
                print(f"  {split}: 尚未生成")
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            print(f"  {split}: {data['total']} 张  {data['by_issue']}")
        return 0

    per_class = args.per_class
    n_normal = args.normal

    print("=" * 62)
    print("  随行上报 · 数据集生成")
    print("=" * 62)
    print("  注意：生成的是**程序绘制的示意图**，不是实拍照片。")
    print("=" * 62)

    splits: dict[str, list[dict]] = {}
    todo = ["train", "test"] if args.split == "both" else [args.split]
    for split in todo:
        pc = per_class if per_class is not None else (TRAIN_PER_CLASS if split == "train" else TEST_PER_CLASS)
        nn = n_normal if n_normal is not None else (TRAIN_NORMAL if split == "train" else TEST_NORMAL)
        items = build_split(split, pc, nn, kb)
        manifest = write_manifest(split, items, kb)
        splits[split] = items
        print(f"\n  [{split}] 生成 {len(items)} 张 -> {DATASET_DIR.relative_to(ROOT) / split}")
        for iid, cnt in sorted(json.loads(manifest.read_text(encoding='utf-8'))["by_issue"].items()):
            print(f"        {iid:<8} {cnt:>3} 张")

    # 只生成了单个 split 时，另一个 split 的 README 表要读已有 manifest
    if len(splits) < 2:
        for split in ("train", "test"):
            if split in splits:
                continue
            path = DATASET_DIR / split / "manifest.json"
            splits[split] = json.loads(path.read_text(encoding="utf-8"))["items"] if path.exists() else []
    ordered = {s: splits[s] for s in ("train", "test") if s in splits}

    readme = write_readme(kb, ordered)
    print(f"\n  数据集说明 -> {readme.relative_to(ROOT)}")

    if "test" in splits:
        ts = write_testset(splits["test"])
        print(f"  测试集标注 -> {ts.relative_to(ROOT)}（{len(splits['test'])} 条）")

    print("\n  下一步：python -m tools.eval")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
