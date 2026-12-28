"""図の破綻を機械可読に検出する（Qt 非依存の純関数）。

**なぜスナップショット経由なのか**: 判定そのものは座標と色の計算でしかないが、
文字の実レイアウト採寸だけは Qt（`text_outline.measure_text` の QTextLayout エンジン）が要る。そこで
「GUI スレッドで採寸込みのスナップショットを作る」（`app/agent/diagnose.py`）と
「スナップショットを解析する」（本モジュール）に割り、後者を Qt にも
`Document` にも触らない純関数にしてある。この形なので、

- 解析はワーカースレッドへそのまま出せる（`Document` を触らないので競合しない）、
- 検査項目を絞れば絞った分だけ計算が減る（遅延評価）、
- テストが fixture なしで書ける、

の 3 つが同時に成り立つ。

検出するもの（`CHECK_NAMES`）:

| code | 意味 |
|---|---|
| `offscreen` | アートボードの外にあり描画されない |
| `clipped` | 一部がアートボードからはみ出しており、書き出すと切れる |
| `degenerate` | 幅か高さが 0 で見えない |
| `overlap` | オブジェクト同士、線のラベルと図形、ラベルと他の線・ラベルが重なっている |
| `occluded` | 不透明なオブジェクトに完全に覆われている／線が自分のラベルに隠れている |
| `text_overflow` | 文字が自分の箱／ラベル先の図形からあふれている |
| `low_contrast` | 文字色と背景色のコントラストが WCAG AA を下回る |
| `small_text` | 出力実寸で小さすぎる |
| `invisible` | rect/ellipse/curve/grid が塗りも線も持たず完全に不可視 |

**誤警告を出さないことを、検出漏れより優先する。** エージェントは警告を信じて
修正呼び出しを送るので、嘘の警告は嘘の修正を生む。判断に足る情報が無い場合
（画像の上の文字色など）は黙る。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.graphics import boxes as bx
from app.graphics import legibility
from app.graphics.grid import cell_color_at, has_filled_cell, hides_box, is_cell_color, spans
from app.graphics.polyline import length_outside_box, polyline_length
from app.graphics.strokes import FILL_TYPES, is_stroked, is_unfilled

Box = tuple[float, float, float, float]

#: 検査項目の全名称。`collect` / `critique` の `checks` で絞れる。
CHECK_NAMES: tuple[str, ...] = (
    "offscreen",
    "clipped",
    "degenerate",
    "overlap",
    "occluded",
    "text_overflow",
    "low_contrast",
    "small_text",
    "invisible",
)

#: 重なり面積がこの比（小さい方の面積に対する比）を下回るなら黙る。
#: 隣り合わせに置いた図形が線幅ぶん触れている程度で警告しないための下限。
OVERLAP_MIN_RATIO = 0.10
#: 出力実寸でこれを下回る文字を警告する（pt）。
MIN_EFFECTIVE_PT = 6.0
#: 下限をこの pt 未満だけ下回るなら黙る（表示は小数 1 桁なので「6.0pt が 6.0pt を下回る」になる）。
SMALL_TEXT_TOLERANCE_PT = 0.05
#: 不透明とみなす opacity の下限。
OPAQUE_THRESHOLD = 0.99
#: 文字あふれをこの px 未満なら黙る（採寸の丸め誤差を警告にしない）。
OVERFLOW_TOLERANCE_PX = 1.0
#: アートボード境界からのはみ出しをこの px 未満なら黙る
#: （端にぴったり合わせた配置を「切れている」と言わないため）。
CLIP_TOLERANCE_PX = 0.5

#: 線のラベルが線を隠しているとみなすのは、箱の外に残る線が矢じりサイズのこの倍
#: （最小 `LABEL_MIN_VISIBLE_PX`）を下回り、かつ線の半分以上が箱の下にあるとき。
LABEL_MIN_VISIBLE_ARROWS = 2.0
LABEL_MIN_VISIBLE_PX = 16.0
#: ラベルと図形・線・他のラベルの重なりをこの px 以下なら黙る（縁が触れているだけ）。
LABEL_OVERLAP_TOLERANCE_PX = 1.0
#: ラベルの下に入る線が、持ち主の経路からこの px 以内なら「同じ経路」とみなす。
LABEL_SAME_PATH_PX = 1.0
#: 下が透けるラベルで「同じ経路」とみなす、相手の線幅が自分の線幅を超えてよい量。
LABEL_SAME_PATH_WIDTH_PX = 2.0
#: `segments_inside` の長さがこれを超えれば掛かっているとみなす（丸め誤差を除くだけ）。
_CROSS_EPSILON_PX = 1e-6
#: 上の距離を測るために線分を刻む間隔(px)。
_PATH_SAMPLE_PX = 0.5
#: 楕円 1 周・角丸 1 隅の輪郭線を近似する線分の数（下限）。大きい半径では弦と弧の
#: ずれが `_ARC_SAG_PX` に収まる数まで増やす。
_ELLIPSE_SEGMENTS = 32
_CORNER_SEGMENTS = 8
_ARC_SAG_PX = 0.25
_MAX_ARC_SEGMENTS = 512
#: 塗りなしの図形の線が、奥の図形の箱をこの割合以上覆うなら「隠している」とする。
_HIDDEN_SHARE = 0.5
#: 線の太さが奥の箱の短辺のこの比未満なら、覆う割合は調べない。
_HIDING_STROKE_RATIO = 0.5
#: これより細い線だけの図形は、覆う割合を調べない（2px の枠に目盛りや点が掛かる程度は
#: 作図の普通の形なので黙る）。
_HIDING_MIN_STROKE_PX = 8.0
#: 覆う割合を測る標本の 1 辺の数。
_HIDDEN_SAMPLES = 16

#: 文字がその図形の「ラベル」だとみなすのに必要な、図形内に入っている面積の比。
#: 中心が乗っているだけで判定すると、上を流れてきただけの注釈を誤ってラベル扱いする。
HOST_MIN_INSIDE_RATIO = 0.5

#: はみ出した方向のラベル（メッセージ用）。
_SIDE_LABELS = {"left": "左", "top": "上", "right": "右", "bottom": "下"}

#: 面を持たず、重なり判定に意味がない型（`app.graphics.boxes._AREALESS_TYPES` と同一。
#: 2 か所を必ず揃えること）。
_AREALESS_TYPES = frozenset({"line", "arrow", "freehand", "connector", "curve"})
#: 文字を持つ型。
_TEXTUAL_TYPES = frozenset({"text", "math"})
#: 線に付いて動くラベル（`label`）を持てる型。
_LINE_LABEL_TYPES = frozenset({"line", "arrow", "connector"})
#: 塗り(fill)と線(stroke)を持つ型（`invisible` 判定の対象）。
#: `app.graphics.strokes.FILL_TYPES` が唯一の真実源（2026-09-25 finding #1/#7 で一本化）。
#: `app.tools.tool_manager`/`app.agent.diagnose` もこの同じオブジェクトを直接 import
#: しているため、ここに旧名のエイリアスは残さない（task3, 2026-09-25: 最後の外部
#: importer だった `tool_manager.py` が `strokes.FILL_TYPES` の直接 import へ移行した）。


@dataclass(frozen=True)
class ObjectSnapshot:
    """診断に必要な 1 オブジェクトの値だけを写したもの（Qt にもモデルにも依存しない）。"""

    id: int
    type: str
    name: str
    box: Box
    rotation: float
    opacity: float
    visible: bool
    z_index: int
    group_id: int | None = None
    #: rect / ellipse / curve の塗り。None は透明。
    fill: str | None = None
    #: rect / ellipse / curve の線色。None は線なし（`fill` と対称）。
    stroke: str | None = None
    #: 線幅(px)。0 以下も「線なし」を表す（`app.graphics.strokes.is_stroked` と同じ判定）。
    stroke_width: float = 0.0
    #: text / math の文字色。
    color: str | None = None
    #: text の背景色（`TextObject.background`）。None は背景なし。
    background: str | None = None
    #: image がアルファチャンネルを持つか（持つなら背後を隠しきらない）。
    has_alpha: bool = False
    #: rect の角丸半径(px)。
    corner_radius: float = 0.0
    #: grid のセル（色でないものは None）とすき間・角丸。`cell_stroked` はセルの線の有無。
    cells: tuple[tuple[str | None, ...], ...] = ()
    cell_gap: float = 0.0
    cell_radius: float = 0.0
    cell_stroked: bool = False
    cell_stroke_width: float = 0.0
    #: ロック済み（`move_objects` は force が無いと拒否する）。
    locked: bool = False
    #: 線の端・コネクタの端のどれかが図形につながっている。
    bound: bool = False
    #: text / math の内容とサイズ。
    text: str = ""
    font_size: float = 0.0
    #: GUI スレッドで `text_outline.measure_text` により採寸した実レイアウト寸法 (w, h)。
    text_layout_size: tuple[float, float] | None = None
    #: 内容にちょうど合う既定寸法 (w, h)。修正案の width/height に使う。
    text_natural_size: tuple[float, float] | None = None
    #: 文字の矩形で判定するときの矩形（回転前・回転中心は `box` の中心）。背景つき・math は
    #: None（箱で判定する）。
    text_block: Box | None = None
    #: text の文字が描かれる矩形（背景の有無に依らない。回転前）。箱を縮める修正案が使う。
    text_rect: Box | None = None
    align: str = "left"
    valign: str = "top"
    #: line / arrow / connector のラベル。空ならラベルなし。
    label: str = ""
    label_font_size: float = 0.0
    label_color: str | None = None
    #: ラベルの背景色。None は背景なし。
    label_background: str | None = None
    #: ラベルの箱 (x, y, w, h) とその経路。GUI スレッドで採寸する（該当する検査が
    #: 要求されたときだけ）。
    label_box: Box | None = None
    label_points: tuple[tuple[float, float], ...] = ()
    arrow_size: float = 0.0
    #: line / arrow / connector の線幅と、線が描かれるか（`strokes.is_stroked`）。
    line_width: float = 0.0
    line_stroked: bool = True
    #: コネクタの経路全体の外接矩形（`box` は端点の矩形）。はみ出しの検査が使う。
    route_box: Box | None = None
    #: 両端が固定点のコネクタを (dx, dy) 平行移動して経路を解き直した外接矩形。
    #: 移動の修正案が所見を消すかを確かめるのに使う。それ以外の型・接続ありは None。
    moved_route_box: Callable[[float, float], Box] | None = field(default=None, compare=False)
    #: コネクタの経由点。
    waypoints: tuple[tuple[float, float], ...] = ()
    #: 経由点を動かして経路を解き直すもの（`diagnose._WaypointRoute`）。はみ出しの検査を
    #: するときの、経由点を持つコネクタだけ。
    waypoint_route: Any = field(default=None, compare=False)

    @property
    def drawn_box(self) -> Box:
        """描かれる範囲の外接矩形（回転後。コネクタは経路全体）。"""
        if self.route_box is not None:
            return self.route_box
        return bx.rotated_aabb(self.box, self.rotation)

    @property
    def areal(self) -> bool:
        """面を持つ（重なりを論じられる）型か。"""
        return self.type not in _AREALESS_TYPES

    @property
    def opaque(self) -> bool:
        """背後を隠しきるか。"""
        if self.opacity < OPAQUE_THRESHOLD or not self.visible:
            return False
        if self.type in ("rect", "ellipse"):
            return not is_unfilled(self)
        if self.type == "grid":
            return hides_box(self.cells, self.cell_gap, self.cell_radius)
        if self.type == "image":
            return not self.has_alpha
        if self.type == "text":
            # 文字そのものはグリフの隙間だらけだが、箱全体を塗る自前の背景
            # （`background`）を持つなら、その箱は不透明とみなせる
            # （2026-09-25 追加。`reports/text.md` §9）。
            return self.background is not None
        # math はほぼグリフの隙間なので、覆い隠すとはみなさない。
        return False

    @property
    def hiding_box(self) -> Box | None:
        """下の線を確実に隠す矩形。

        回転していない不透明な rect / 背景つき text / 全面を塗る grid だけ。

        image は数えない（画素が透明かどうかはモデルから分からない）。
        """
        if self.type not in ("rect", "text", "grid") or self.rotation != 0.0:
            return None
        if not self.opaque:
            return None
        x, y, w, h = self.box
        # 角丸の内側に必ず収まる矩形まで縮める。
        radius = max(min(self.corner_radius, w / 2.0, h / 2.0), 0.0)
        inset = radius * (1.0 - math.sqrt(0.5))
        return (x + inset, y + inset, w - 2.0 * inset, h - 2.0 * inset)


@dataclass(frozen=True)
class ArtboardSnapshot:
    width_px: float
    height_px: float
    width_mm: float
    target_dpi: int
    background: str


@dataclass(frozen=True)
class DocumentSnapshot:
    """`analyze` の入力。GUI スレッドで作り、ワーカースレッドへ渡せる。"""

    artboard: ArtboardSnapshot
    objects: tuple[ObjectSnapshot, ...] = field(default_factory=tuple)
    doc_uid: str = ""
    #: 文字の font_size(pt) を px に直す DPI（`diagnose.build_snapshot` が実測する）。
    font_dpi: float = legibility.DEFAULT_FONT_DPI
    revision: int = 0


def _finding(code: str, obj: ObjectSnapshot, message: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "id": obj.id, "severity": "warn", "message": message, **extra}


#: `labels_shape` の対象になる図形の型（面を持ち、ラベルを載せる器になりうるもの）。
_LABELABLE_TYPES = frozenset({"rect", "ellipse", "image", "grid"})


def labels_shape(text: ObjectSnapshot, shape: ObjectSnapshot) -> bool:
    """`text` が `shape` に**ラベル付けしている**か。

    「文字が図形に重なるのは意図的（ラベルだから）」という免除は、本当に
    ラベルであるときだけ成り立つ。図の上を流れてきただけの注釈まで免除すると、
    実際に衝突している図を「所見なし」と報告してしまう（実機で発見）。

    **この判定は 1 か所にまとめること。** 重なり判定（`check_overlap`）と
    あふれ判定（`find_host_shape`）が別々の基準を持つと、同じ「ラベルか？」
    という問いに 2 つの答えが出て、一方だけ免除される矛盾が生まれる
    （`tests/test_agent_diagnose.py` が両者の一致を守る）。

    条件: 文字が図形より手前にあり、**文字の面積の過半**が図形の中にあること。
    """
    if text.type not in _TEXTUAL_TYPES or shape.type not in _LABELABLE_TYPES:
        return False
    if shape.z_index >= text.z_index:
        return False  # 図形のほうが手前なら、それは載せる器ではない
    text_area = bx.area(text.box)
    if text_area <= 0.0:
        return False
    inside = bx.obb_overlap_area(shape.box, shape.rotation, text.box, text.rotation)
    return inside / text_area >= HOST_MIN_INSIDE_RATIO


# --------------------------------------------------------------------------
# 個別の検査
# --------------------------------------------------------------------------


def only_lines(obj: Any) -> bool:
    """面を塗らないか。grid は塗ったセルが 1 つも無いとき（モデルにもそのまま使える）。"""
    if obj.type == "grid":
        return not has_filled_cell(obj.cells)
    return is_unfilled(obj)


def draws_lines(obj: ObjectSnapshot) -> bool:
    """描かれる線があるか（外周の線か grid のセルの線）。"""
    return is_stroked(obj) or (obj.type == "grid" and obj.cell_stroked)


def _arc_steps(radius: float, minimum: int, share: int) -> int:
    """半径 `radius` の弧の分割数。`share` は 1 周をいくつに分けた弧か。"""
    if radius <= 1.0:
        return minimum
    full = math.pi / math.acos(1.0 - _ARC_SAG_PX / radius)
    return min(max(minimum, math.ceil(full / share)), _MAX_ARC_SEGMENTS)


def _rotated_segments(
    segments: np.ndarray, center: tuple[float, float], rotation: float
) -> np.ndarray:
    """線分 (S,4) を `bx.rotate_point` と同じ向きに回す。"""
    if rotation == 0.0:
        return segments
    angle = math.radians(rotation)
    cos, sin = math.cos(angle), math.sin(angle)
    points = segments.reshape(-1, 2) - center
    turned = points @ np.array([[cos, sin], [-sin, cos]]) + center
    return turned.reshape(-1, 4)


def outline_segments(shape: ObjectSnapshot) -> np.ndarray:
    """rect / ellipse の輪郭線の中心を通る閉じた折れ線 (S,4: x0,y0,x1,y1)。角丸・回転つき。"""
    x, y, w, h = bx.normalized(shape.box)
    center = (x + w / 2.0, y + h / 2.0)
    if shape.type == "ellipse":
        rx, ry = w / 2.0, h / 2.0
        arcs = [(*center, 0.0, 2.0 * math.pi)]
        steps = _arc_steps(max(rx, ry), _ELLIPSE_SEGMENTS, 1)
    else:
        rx = ry = max(min(shape.corner_radius, w / 2.0, h / 2.0), 0.0)
        steps = _arc_steps(rx, _CORNER_SEGMENTS, 4) if rx > 0.0 else 1
        quarter = math.pi / 2.0
        arcs = [
            (cx, cy, k * quarter, (k + 1) * quarter)
            for k, (cx, cy) in enumerate(
                [
                    (x + w - rx, y + h - ry),
                    (x + rx, y + h - ry),
                    (x + rx, y + ry),
                    (x + w - rx, y + ry),
                ]
            )
        ]
    ring = [
        bx.rotate_point((cx + rx * math.cos(t), cy + ry * math.sin(t)), center, shape.rotation)
        for cx, cy, begin, end in arcs
        for t in (begin + (end - begin) * i / steps for i in range(steps + 1))
    ]
    return np.array([(*p, *q) for p, q in zip(ring, ring[1:] + ring[:1], strict=True)], dtype=float)


def _cell_line_segments(shape: ObjectSnapshot) -> np.ndarray:
    """grid のセルの線 (S,4)。`grid_ops` と同じく、すき間も角丸も無ければ通しの線。"""
    x, y, w, h = bx.normalized(shape.box)
    rows = shape.cells
    xs = spans(w, len(rows[0]), shape.cell_gap) if rows else []
    ys = spans(h, len(rows), shape.cell_gap) if rows else []
    if not xs or not ys:
        return np.empty((0, 4))
    if shape.cell_gap <= 0 and shape.cell_radius <= 0:
        lines = [(v, 0.0, v, h) for v in (0.0, *(x1 for _, x1 in xs))]
        lines += [(0.0, v, w, v) for v in (0.0, *(y1 for _, y1 in ys))]
        segments = np.array(lines, dtype=float)
    else:
        # セルごとの矩形の 4 辺（角丸は直角とみなし、所見を残す側に倒す）。
        x0, x1 = np.tile(np.array(xs, dtype=float), (len(ys), 1)).T
        y0, y1 = np.repeat(np.array(ys, dtype=float), len(xs), axis=0).T
        edges = ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0))
        segments = np.concatenate([np.column_stack(edge) for edge in edges])
    return _rotated_segments(segments + (x, y, x, y), (x + w / 2.0, y + h / 2.0), shape.rotation)


#: 1 回の `check_overlap` の間だけ使う、id -> 輪郭線 (線分, 線幅の半分)。
InkCache = dict[int, tuple[np.ndarray, np.ndarray]]


def outline_ink(
    shape: ObjectSnapshot, cache: InkCache | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """描かれる線の線分 (S,4) と線幅の半分 (S,)。外周の線と grid のセルの線。"""
    if cache is not None and shape.id in cache:
        return cache[shape.id]
    segments, half = [np.empty((0, 4))], [np.empty(0)]
    if is_stroked(shape):
        segments.append(outline_segments(shape))
        half.append(np.full(len(segments[-1]), shape.stroke_width / 2.0))
    if shape.type == "grid" and shape.cell_stroked:
        segments.append(_cell_line_segments(shape))
        half.append(np.full(len(segments[-1]), shape.cell_stroke_width / 2.0))
    ink = (np.concatenate(segments), np.concatenate(half))
    if cache is not None:
        cache[shape.id] = ink
    return ink


def outline_enters(
    shape: ObjectSnapshot, text: ObjectSnapshot, rect: Box, cache: InkCache | None = None
) -> bool:
    """`shape` の線のインクが、`text` の矩形 `rect` へ許容量を超えて入るか。

    `rect` は回転前の座標で、回転中心は `text.box` の中心。判定は線のラベルと同じ
    `segments_cross`。
    """
    framed_only = shape.type == "rect" or (shape.type == "grid" and not shape.cell_stroked)
    if framed_only and shape.rotation == 0.0 and text.rotation == 0.0:
        # 枠の内側に収まる矩形には線が届かない（線分を作らずに済ませる）。
        x, y, w, h = bx.normalized(shape.box)
        radius = max(min(shape.corner_radius, w / 2.0, h / 2.0), 0.0)
        inset = max(shape.stroke_width, 0.0) / 2.0 + radius
        rx, ry, rw, rh = bx.normalized(rect)
        if (
            rx >= x + inset
            and ry >= y + inset
            and rx + rw <= x + w - inset
            and ry + rh <= y + h - inset
        ):
            return False
    segments, half = outline_ink(shape, cache)
    segments = _rotated_segments(segments, bx.box_center(bx.normalized(text.box)), -text.rotation)
    return bool(segments_cross(box_corners([bx.normalized(rect)]), segments, half)[0])


def hidden_share(
    front: ObjectSnapshot, back: ObjectSnapshot, cache: InkCache | None = None
) -> float:
    """`back` の箱のうち、`front` の線のインクが覆う割合（標本による近似）。

    線が `back` より十分細いときは調べずに 0.0。
    """
    x, y, w, h = bx.normalized(back.box)
    widest = max(front.stroke_width, front.cell_stroke_width)
    if w <= 0.0 or h <= 0.0 or widest < _HIDING_STROKE_RATIO * min(w, h):
        return 0.0
    segments, half = outline_ink(front, cache)
    steps = (np.arange(_HIDDEN_SAMPLES) + 0.5) / _HIDDEN_SAMPLES
    px, py = (v.ravel() for v in np.meshgrid(x + steps * w, y + steps * h))
    points = _rotated_segments(
        np.column_stack([px, py, px, py]), (x + w / 2.0, y + h / 2.0), back.rotation
    )[:, :2]
    # 標本に届かない線分は先に落とす（細かい grid は線分が数万本ある）。
    low = np.minimum(segments[:, :2], segments[:, 2:]) - half[:, None]
    high = np.maximum(segments[:, :2], segments[:, 2:]) + half[:, None]
    near = np.all((low <= points.max(axis=0)) & (high >= points.min(axis=0)), axis=1)
    segments, half = segments[near], half[near]
    covered = np.zeros(len(points), dtype=bool)
    for i in range(0, len(segments), 1024):
        start = segments[i : i + 1024, :2]
        delta = segments[i : i + 1024, 2:] - start
        relative = points[:, None, :] - start
        norm = np.maximum((delta**2).sum(axis=1), 1e-12)
        t = np.clip((relative * delta).sum(axis=2) / norm, 0.0, 1.0)
        off = relative - t[..., None] * delta
        covered |= np.any(np.hypot(off[..., 0], off[..., 1]) <= half[i : i + 1024], axis=1)
    return float(covered.mean())


def overlap_harms(
    front: ObjectSnapshot, back: ObjectSnapshot, cache: InkCache | None = None
) -> bool:
    """重なっている 2 つが、互いの見た目を損なうか（`overlap` の唯一の判定）。

    面を塗らないもの（`only_lines`）は線しか描かないので、次の場合だけ真にする:
    手前の塗り・画像が奥の線に掛かるとき、手前の太く不透明な線が奥の塗り・画像の半分以上を
    覆うとき、
    線が文字の矩形（背景つきの text が手前なら箱）へ入るとき。線も無いものは何も
    描かないので偽（`invisible` が出る）。`text_rect` が無い（math など）場合は箱で
    判定し、所見を残す側に倒す。
    """
    if not (only_lines(front) or only_lines(back)):
        return True
    if any(only_lines(o) and not draws_lines(o) for o in (front, back)):
        return False
    # text_block は背景つきの text で None になるので、字面の矩形は text_rect を使う。
    if back.type in _TEXTUAL_TYPES:
        return outline_enters(front, back, back.text_rect or back.box, cache)
    if front.type in _TEXTUAL_TYPES:
        if front.background is not None and outline_enters(back, front, front.box, cache):
            return True
        return outline_enters(back, front, front.text_rect or front.box, cache)
    if not only_lines(front):
        return outline_enters(back, front, front.box, cache)
    if only_lines(back) or front.opacity < OPAQUE_THRESHOLD:
        return False
    widest = max(front.stroke_width, front.cell_stroke_width)
    return widest >= _HIDING_MIN_STROKE_PX and hidden_share(front, back, cache) >= _HIDDEN_SHARE


def label_opaque(obj: ObjectSnapshot) -> bool:
    """ラベルの背景が、下にあるものを隠しきるか。"""
    return bool(obj.label_background) and obj.opacity >= OPAQUE_THRESHOLD


def label_obstacle(obj: ObjectSnapshot) -> bool:
    """ラベルの背景に欠かれうる、見えている箱型のオブジェクトか。"""
    if not obj.visible or not obj.areal or obj.opacity <= 0.0:
        return False
    if only_lines(obj):
        return draws_lines(obj)
    if obj.type == "text":
        return bool(obj.text) or obj.background is not None
    return obj.box[2] != 0.0 and obj.box[3] != 0.0


def box_cuts(box: Box, other: Box) -> bool:
    """`box` が `other` に部分的に重なる（離れていない・完全に内側でもない）か。"""
    x, y, w, h = box
    ox, oy, ow, oh = other
    tol = LABEL_OVERLAP_TOLERANCE_PX
    if min(x + w, ox + ow) - max(x, ox) <= tol or min(y + h, oy + oh) - max(y, oy) <= tol:
        return False
    inside = x >= ox - tol and y >= oy - tol and x + w <= ox + ow + tol and y + h <= oy + oh + tol
    return not inside


# --- 線のラベルが他の線・他のラベルに掛かるかの判定 --------------------------
# 検査（`check_label_crossing`）とラベルの移し先の探索（`app.agent.diagnose`）が
# 同じ式を使う。ずれると「探索が良しとした位置に所見が出る」ので、書き足さない。


def labeled_objects(objects: tuple[ObjectSnapshot, ...]) -> list[ObjectSnapshot]:
    """ラベルが見えているオブジェクト。"""
    return [o for o in objects if o.visible and o.label_box is not None and o.opacity > 0.0]


def line_segments(
    objects: tuple[ObjectSnapshot, ...],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """描かれる線の線分 (S,4: x0,y0,x1,y1)、線幅の半分 (S,)、持ち主の id (S,)。"""
    segments: list[tuple[float, float, float, float]] = []
    half: list[float] = []
    owners: list[int] = []
    for o in objects:
        if not (o.visible and o.line_stroked and o.opacity > 0.0 and o.label_points):
            continue
        for (x0, y0), (x1, y1) in zip(o.label_points, o.label_points[1:], strict=False):
            segments.append((x0, y0, x1, y1))
            half.append(o.line_width / 2.0)
            owners.append(o.id)
    return (
        np.array(segments, dtype=float).reshape(-1, 4),
        np.array(half, dtype=float),
        np.array(owners, dtype=int),
    )


def box_corners(boxes: list[Box]) -> np.ndarray:
    """(x, y, w, h) の列を (N,4: x0,y0,x1,y1) にする。"""
    corners = np.array(boxes, dtype=float).reshape(-1, 4)
    corners[:, 2:] += corners[:, :2]
    return corners


def boxes_overlap(boxes: np.ndarray, others: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """`boxes` (N,4) と `others` (M,4)（どちらも x0,y0,x1,y1）の重なりと内包の (N,M)。

    判定は `box_cuts` と同じ許容量。
    """
    tol = LABEL_OVERLAP_TOLERANCE_PX
    # 長さ 2 の軸を `np.all` で畳むと遅いので、成分ごとに書く。
    x0, y0, x1, y1 = (boxes[:, i, None] for i in range(4))
    ox0, oy0, ox1, oy1 = (others[:, i] for i in range(4))
    overlap = (np.minimum(x1, ox1) - np.maximum(x0, ox0) > tol) & (
        np.minimum(y1, oy1) - np.maximum(y0, oy0) > tol
    )
    inside = (x0 >= ox0 - tol) & (y0 >= oy0 - tol) & (x1 <= ox1 + tol) & (y1 <= oy1 + tol)
    return overlap, inside


def segments_inside(
    boxes: np.ndarray, segments: np.ndarray, half: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """各線分が各箱の中を通る長さと、その区間の t0 / t1（各 N,S）。

    箱は `half - LABEL_OVERLAP_TOLERANCE_PX` だけ広げる（負なら縮める）。長さが 0 より
    大きければ、線幅 `2 * half` のインクが箱へ縦横どちらも許容量を超えて入っている
    （`boxes_overlap` と同じ意味）。箱そのもので測るときは `half` に許容量を渡す。
    """
    grow = half - LABEL_OVERLAP_TOLERANCE_PX
    t0: Any = 0.0
    t1: Any = 1.0
    missed: Any = False
    # 長さ 2 の軸を持つ配列にまとめると数倍遅いので、x と y を順に処理する。
    for axis in (0, 1):
        low = boxes[:, axis, None] - grow
        high = boxes[:, axis + 2, None] + grow
        start = segments[:, axis]
        delta = segments[:, axis + 2] - start
        flat = delta == 0.0
        divisor = np.where(flat, 1.0, delta)
        a = (low - start) / divisor
        b = (high - start) / divisor
        t0 = np.maximum(t0, np.where(flat, -np.inf, np.minimum(a, b)))
        t1 = np.minimum(t1, np.where(flat, np.inf, np.maximum(a, b)))
        missed = missed | (flat & ((start <= low) | (start >= high)))
    length = np.hypot(segments[:, 2] - segments[:, 0], segments[:, 3] - segments[:, 1])
    inside = np.where(missed, 0.0, np.clip(t1 - t0, 0.0, None) * length)
    return inside, t0, t1


def segments_cross(boxes: np.ndarray, segments: np.ndarray, half: np.ndarray) -> np.ndarray:
    """各箱に、線分のどれかが掛かるか（N,）。"""
    inside = segments_inside(boxes, segments, half)[0]
    return np.any(inside > _CROSS_EPSILON_PX, axis=1)


def shapes_a_label_may_sit_in(
    owner: ObjectSnapshot, shapes: list[ObjectSnapshot], corners: np.ndarray
) -> np.ndarray:
    """`owner` のラベルを内側へ丸ごと移してよい図形（M,）。`corners` は図形の外接矩形 (M,4)。

    自分の線がその内側（1px 縮めた矩形）を通っている図形（枠・画像・背景パネル）だけ。
    線より手前で塗りがあるか画像のもの（半透明でもラベルが読めなくなる）と文字は除く。
    """
    path = owner.label_points
    segments = np.array(
        [(*a, *b) for a, b in zip(path, path[1:], strict=False)], dtype=float
    ).reshape(-1, 4)
    crossed = segments_cross(corners, segments, np.zeros(len(segments)))
    allowed = np.array(
        [
            shape.type not in _TEXTUAL_TYPES
            and not (shape.z_index > owner.z_index and not only_lines(shape))
            for shape in shapes
        ],
        dtype=bool,
    )
    return crossed & allowed


def distance_to_path(boxes: np.ndarray, path: tuple[tuple[float, float], ...]) -> np.ndarray:
    """各箱 (N,4: x0,y0,x1,y1) の縁から折れ線 `path` までの距離（交われば 0）。"""
    points = np.array(path, dtype=float)
    segments = np.hstack([points[:-1], points[1:]])
    touching = np.full(len(segments), LABEL_OVERLAP_TOLERANCE_PX)  # 箱そのもので測る
    crossed = np.any(segments_inside(boxes, segments, touching)[0] > 0.0, axis=1)
    # 交わらない線分と箱の最短距離は、線分の端と箱、箱の角と線分のどちらかにある。
    low, high = boxes[:, None, :2], boxes[:, None, 2:]
    gap = np.maximum(np.maximum(low - points[None], points[None] - high), 0.0)
    nearest = np.hypot(gap[..., 0], gap[..., 1]).min(axis=1)
    start = points[:-1]
    delta = points[1:] - start
    norm = np.maximum((delta**2).sum(axis=1), 1e-12)
    for i, j in ((0, 1), (2, 1), (0, 3), (2, 3)):
        relative = boxes[:, None, [i, j]] - start[None]
        t = np.clip((relative * delta[None]).sum(axis=2) / norm, 0.0, 1.0)
        off = relative - t[..., None] * delta[None]
        nearest = np.minimum(nearest, np.hypot(off[..., 0], off[..., 1]).min(axis=1))
    return np.where(crossed, 0.0, nearest)


def label_hides_line(obj: ObjectSnapshot, box: Box) -> bool:
    """`box` に置いたラベルが、線（と矢じり）をほぼ隠してしまうか。

    背景なし・半透明のラベルは線が透けて見えるので対象外。描かれない線も対象外。
    """
    if not label_opaque(obj) or not obj.line_stroked:
        return False
    total = polyline_length(obj.label_points)
    outside = length_outside_box(obj.label_points, box)
    needed = max(LABEL_MIN_VISIBLE_ARROWS * obj.arrow_size, LABEL_MIN_VISIBLE_PX)
    return total > 0.0 and outside < needed and outside <= total / 2.0


def _overflow(box: Box, width: float, height: float) -> dict[str, float]:
    x, y, w, h = box
    return {
        "left": max(0.0, -x),
        "top": max(0.0, -y),
        "right": max(0.0, (x + w) - width),
        "bottom": max(0.0, (y + h) - height),
    }


def _sides(over: dict[str, float]) -> str:
    return "・".join(
        f"{_SIDE_LABELS[side]}に {amount:.0f}px"
        for side, amount in over.items()
        if amount > CLIP_TOLERANCE_PX
    )


def _label_bounds_findings(
    obj: ObjectSnapshot, aw: float, ah: float, *, offscreen: bool, clipped: bool
) -> list[dict[str, Any]]:
    """線のラベルの箱のはみ出し（線自体がはみ出していないときだけ呼ぶ）。"""
    if obj.label_box is None:
        return []
    x, y, w, h = obj.label_box
    if x + w < 0.0 or y + h < 0.0 or x > aw or y > ah:
        if not offscreen:
            return []
        return [
            _finding(
                "offscreen",
                obj,
                f"オブジェクト {obj.id} ({obj.type}) のラベルはアートボードの外にあり、"
                "描画されません",
                part="label",
                bbox=[x, y, w, h],
            )
        ]
    over = _overflow(obj.label_box, aw, ah)
    if not clipped or max(over.values()) <= CLIP_TOLERANCE_PX:
        return []
    return [
        _finding(
            "clipped",
            obj,
            f"オブジェクト {obj.id} ({obj.type}) のラベルがアートボードから {_sides(over)} "
            "はみ出しており、書き出すと切れます",
            part="label",
            overflow={k: round(v, 2) for k, v in over.items()},
            bbox=[x, y, w, h],
            fits=w <= aw + CLIP_TOLERANCE_PX and h <= ah + CLIP_TOLERANCE_PX,
        )
    ]


def box_inside_artboard(box: Box, artboard_width: float, artboard_height: float) -> bool:
    """`check_bounds` の `offscreen` にも `clipped` にもならない矩形か。"""
    x, y, w, h = box
    if x + w < 0.0 or y + h < 0.0 or x > artboard_width or y > artboard_height:
        return False
    return max(_overflow(box, artboard_width, artboard_height).values()) <= CLIP_TOLERANCE_PX


def check_bounds(
    snapshot: DocumentSnapshot, *, offscreen: bool, degenerate: bool, clipped: bool
) -> list[dict]:
    """アートボード外・部分的なはみ出し・退化した寸法。

    回転を考慮する（`rotated_aabb`）。回転した矩形の実際のはみ出しは、回転を
    無視した bbox では判定できない。

    3 つは排他。**完全に外**なら `offscreen`（そもそも描かれない）、
    **一部が外**なら `clipped`（書き出すと切れる — 論文図では実害のある破綻だが、
    画面上は「端に寄っている」ようにしか見えず気づきにくい）、
    幅か高さが 0 なら `degenerate`。
    """
    findings: list[dict[str, Any]] = []
    aw = snapshot.artboard.width_px
    ah = snapshot.artboard.height_px
    for obj in snapshot.objects:
        if not obj.visible:
            continue
        x, y, w, h = obj.drawn_box
        if x + w < 0.0 or y + h < 0.0 or x > aw or y > ah:
            if offscreen:
                findings.append(
                    _finding(
                        "offscreen",
                        obj,
                        f"オブジェクト {obj.id} ({obj.type}) は bbox "
                        f"{[x, y, w, h]} でアートボードの外にあり、描画されません",
                        bbox=[x, y, w, h],
                    )
                )
            continue
        # 線自体がはみ出していればそちらだけを報告する（線を直すとラベルも動く）。
        if max(_overflow((x, y, w, h), aw, ah).values()) <= CLIP_TOLERANCE_PX:
            findings.extend(
                _label_bounds_findings(obj, aw, ah, offscreen=offscreen, clipped=clipped)
            )
        if degenerate and obj.areal and (obj.box[2] <= 0.0 or obj.box[3] <= 0.0):
            findings.append(
                _finding(
                    "degenerate",
                    obj,
                    f"オブジェクト {obj.id} ({obj.type}) は "
                    f"width={obj.box[2]} height={obj.box[3]} のため不可視です",
                    width=obj.box[2],
                    height=obj.box[3],
                )
            )
            continue
        if not clipped:
            continue
        over = _overflow((x, y, w, h), aw, ah)
        if max(over.values()) <= CLIP_TOLERANCE_PX:
            continue  # 端にぴったり接しているだけは切れていない
        sides = _sides(over)
        findings.append(
            _finding(
                "clipped",
                obj,
                f"オブジェクト {obj.id} ({obj.type}) がアートボードから {sides} "
                f"はみ出しており、書き出すと切れます",
                overflow={k: round(v, 2) for k, v in over.items()},
                bbox=[x, y, w, h],
                # アートボードに収まる大きさかどうかで修正のしかたが変わる。
                fits=w <= aw + CLIP_TOLERANCE_PX and h <= ah + CLIP_TOLERANCE_PX,
            )
        )
    return findings


def check_invisible(snapshot: DocumentSnapshot, *, invisible: bool) -> list[dict]:
    """rect/ellipse/curve/grid が塗りも線も持たず完全に不可視（2026-09-25 追加）。

    grid は塗ったセル・セルの線・外枠のどれも無いとき。

    2026-09-25 の既定変更（rect/ellipse は既定で線なし＋薄いグレー塗り。
    `reports/rectdefault.md`）は dataclass 側の話であって、ユーザーやエージェントが
    `fill` を明示的に `None` にし、かつ線も無い状態にすれば、依然として完全に
    不可視な図形は作れてしまう。当たり判定も輪郭沿いの帯だけ（§9.1 項目11）で
    掴みにくいため、機械的に検出する。

    「線が無い」の判定は `app.graphics.strokes.is_stroked` と同一
    （`stroke` が None または `stroke_width<=0` なら線なし）。curve も対象に含める
    （曲線の既定は変えていないが、明示的に fill=None・stroke=None にすれば
    同じ穴になりうるため）。

    **修正案（`app.agent.diagnose.suggest_fix`）は塗りではなく線を戻す**
    （2026-09-25 訂正）。当初は `fill` を既定色に戻す案だったが、それだと
    (a) 開曲線に塗りを与えると塊になる（契約 §1 ユーザー決定「曲線は
    対象外」に反する）、(b) 画像の上に置いた枠（`fill=null` の意図的な用法）が
    不透明な灰色で塗りつぶされ、下の内容を隠してしまう、という 2 つの実害が
    あった。線を戻す修正はどちらも起こさず、かつ収束する（`is_stroked` が
    True になり `invisible` が消える）。
    """
    if not invisible:
        return []
    findings: list[dict[str, Any]] = []
    for obj in snapshot.objects:
        if not obj.visible:
            continue
        if obj.type != "grid" and obj.type not in FILL_TYPES:
            continue
        if not only_lines(obj) or draws_lines(obj):
            continue
        findings.append(
            _finding(
                "invisible",
                obj,
                f"オブジェクト {obj.id} ({obj.type}) は塗りも線も無く、完全に不可視です",
            )
        )
    return findings


def check_label_cover(snapshot: DocumentSnapshot) -> list[dict]:
    """線が自分のラベルに隠れている（`occluded`、`part="label"`）。"""
    return [
        _finding(
            "occluded",
            obj,
            f"オブジェクト {obj.id} ({obj.type}) の線と矢じりは、自分のラベルの背景に"
            "ほぼ隠れて見えません",
            part="label",
        )
        for obj in snapshot.objects
        if obj.visible and obj.label_box is not None and label_hides_line(obj, obj.label_box)
    ]


def check_label_overlap(snapshot: DocumentSnapshot) -> list[dict]:
    """不透明なラベルの背景が、図形を部分的に欠いている（`overlap`、`part="label"`）。

    ラベルが図形の外接矩形の内側に収まる場合（背景パネルや画像の上のラベル）は黙る。
    """
    obstacles = [
        (o, bx.rotated_aabb(o.box, o.rotation)) for o in snapshot.objects if label_obstacle(o)
    ]
    findings: list[dict[str, Any]] = []
    for obj in snapshot.objects:
        if not obj.visible or obj.label_box is None or not label_opaque(obj):
            continue
        x, y, w, h = obj.label_box
        for other, aabb in obstacles:
            if other.id == obj.id or not box_cuts(obj.label_box, aabb):
                continue
            ox, oy, ow, oh = aabb
            inter = (min(x + w, ox + ow) - max(x, ox)) * (min(y + h, oy + oh) - max(y, oy))
            smaller = min(w * h, ow * oh)
            findings.append(
                _finding(
                    "overlap",
                    obj,
                    f"オブジェクト {obj.id} ({obj.type}) のラベルの背景が"
                    f" {other.id} ({other.type}) に部分的に重なっています",
                    part="label",
                    other_id=other.id,
                    ratio=round(inter / smaller, 4) if smaller > 0.0 else 0.0,
                    area=round(inter, 2),
                )
            )
    return findings


def _length_off_path(
    path: tuple[tuple[float, float], ...],
    segments: np.ndarray,
    t0: np.ndarray,
    t1: np.ndarray,
    inside: np.ndarray,
) -> float:
    """`segments` の区間 [t0, t1] のうち、折れ線 `path` から離れている部分の長さ。"""
    points = np.array(path, dtype=float)
    start = points[:-1]
    delta = points[1:] - start
    norm = np.maximum((delta**2).sum(axis=1), 1e-12)
    off = 0.0
    for segment, begin, end, length in zip(segments, t0, t1, inside, strict=True):
        count = max(2, math.ceil(length / _PATH_SAMPLE_PX))
        t = begin + (end - begin) * (np.arange(count) + 0.5) / count
        samples = segment[:2] + t[:, None] * (segment[2:] - segment[:2])
        relative = samples[:, None, :] - start[None]
        nearest = np.clip((relative * delta[None]).sum(axis=2) / norm, 0.0, 1.0)
        distance = np.linalg.norm(relative - nearest[..., None] * delta[None], axis=2).min(axis=1)
        off += float(length) * float(np.mean(distance > LABEL_SAME_PATH_PX))
    return off


def _hidden_in_box(
    objects: tuple[ObjectSnapshot, ...],
    line: ObjectSnapshot,
    box: Box,
    segments: np.ndarray,
    t0: np.ndarray,
    t1: np.ndarray,
) -> bool:
    """`box` の中にある `line` のインクが、線より手前の 1 つの図形に完全に覆われているか。

    `segments` の区間 [t0, t1] は、線幅の半分だけ広げた箱の中の部分。
    """
    covers = [o.hiding_box for o in objects if o.z_index > line.z_index]
    covers = [c for c in covers if c is not None]
    if not covers:
        return False
    delta = segments[:, 2:] - segments[:, :2]
    # 線の四角い端は線の先へも線幅の半分だけ出るので、x・y の両方へ足す。
    side = line.line_width / 2.0
    ends = np.stack(
        [segments[:, :2] + t0[:, None] * delta, segments[:, :2] + t1[:, None] * delta], axis=1
    )
    x, y, w, h = box
    low = np.maximum(ends.min(axis=1) - side, (x, y))
    high = np.minimum(ends.max(axis=1) + side, (x + w, y + h))
    # 箱に入っていない区間（縁に触れるだけ）は数えない。
    seen = np.all(high > low, axis=1)
    if not np.any(seen):
        return False
    low, high = low[seen].min(axis=0), high[seen].max(axis=0)
    tol = LABEL_OVERLAP_TOLERANCE_PX
    return any(
        cx - tol <= low[0]
        and cy - tol <= low[1]
        and cx + cw + tol >= high[0]
        and cy + ch + tol >= high[1]
        for cx, cy, cw, ch in covers
    )


def check_label_crossing(snapshot: DocumentSnapshot) -> list[dict]:
    """線のラベルに他の線・他のラベルが掛かっている（`overlap`、`part="label"`）。

    所見は `other_part` を持つ。`"line"` は線 × ラベルで、`relation` は
    `"struck"`（文字の上を線が通る）か `"covers"`（ラベルが線を隠す）。`"label"` は
    ラベル同士で、1 組につき 1 件（`id` は奥の方）。箱の中の線が持ち主の経路と
    重なっている（往復の線）なら、見た目は普通のラベルと同じなので出さない
    （不透明なラベルより手前の線だけは、文字を横切って見えるので出す）。
    下が透けるラベルでは、自分の線が描かれ、相手がそれより目立って太くない
    （`LABEL_SAME_PATH_WIDTH_PX` 以内）ときに限る。
    箱の中の線が手前の図形に隠れて見えないときも出さない。同じグループでも
    免除しない。
    """
    labeled = labeled_objects(snapshot.objects)
    if not labeled:
        return []
    findings: list[dict[str, Any]] = []
    boxes = box_corners([o.label_box for o in labeled])
    segments, half, owners = line_segments(snapshot.objects)
    by_id = {o.id: o for o in snapshot.objects}
    inside = segments_inside(boxes, segments, half)[0]
    # 「同じ経路か」「隠れているか」は、許容量で縮めていない箱の中の区間で測る
    # （縮めた箱の中だけを見ると、2px 離れた並走線まで同じ経路になる）。
    wide, t0, t1 = segments_inside(boxes, segments, half + LABEL_OVERLAP_TOLERANCE_PX)
    for i, obj in enumerate(labeled):
        hit = (inside[i] > _CROSS_EPSILON_PX) & (owners != obj.id)
        for line_id in dict.fromkeys(owners[hit].tolist()):
            line = by_id[line_id]
            name = f"オブジェクト {obj.id} ({obj.type}) のラベル"
            other = f"{line.id} ({line.type}) の線"
            opaque = label_opaque(obj)
            in_front = line.z_index > obj.z_index
            mine = (owners == line_id) & (wide[i] > 0.0)
            if opaque:
                may_look_the_same = not in_front
            else:
                # 透けるラベル: 自分の線が無いか、相手が太ければ、線が現れて見える。
                may_look_the_same = (
                    obj.line_stroked
                    and line.line_width <= obj.line_width + LABEL_SAME_PATH_WIDTH_PX
                )
            if may_look_the_same:
                off = _length_off_path(
                    obj.label_points, segments[mine], t0[i][mine], t1[i][mine], wide[i][mine]
                )
                if off <= LABEL_OVERLAP_TOLERANCE_PX:
                    continue
            assert obj.label_box is not None
            if _hidden_in_box(
                snapshot.objects, line, obj.label_box, segments[mine], t0[i][mine], t1[i][mine]
            ):
                continue
            if in_front or not opaque:
                relation, message = "struck", f"{name}の上を {other}が通っています"
            else:
                relation, message = "covers", f"{name}が {other}を隠しています"
            findings.append(
                _finding(
                    "overlap",
                    obj,
                    message,
                    part="label",
                    other_id=line.id,
                    other_part="line",
                    relation=relation,
                )
            )
    overlap = boxes_overlap(boxes, boxes)[0]
    for i, j in np.argwhere(np.triu(overlap, 1)).tolist():
        back, front = sorted((labeled[i], labeled[j]), key=lambda o: o.z_index)
        assert back.label_box is not None and front.label_box is not None
        x, y, w, h = back.label_box
        ox, oy, ow, oh = front.label_box
        area = (min(x + w, ox + ow) - max(x, ox)) * (min(y + h, oy + oh) - max(y, oy))
        smaller = min(w * h, ow * oh)
        findings.append(
            _finding(
                "overlap",
                back,
                f"オブジェクト {back.id} ({back.type}) のラベルが"
                f" {front.id} ({front.type}) のラベルと重なっています",
                part="label",
                other_id=front.id,
                other_part="label",
                ratio=round(area / smaller, 4) if smaller > 0.0 else 0.0,
                area=round(area, 2),
            )
        )
    return findings


def check_overlap(snapshot: DocumentSnapshot, *, overlap: bool, occluded: bool) -> list[dict]:
    """オブジェクト同士の重なりと遮蔽。

    黙る条件（誤警告を避けるため意図的に狭くしてある）:

    - 線・矢印・フリーハンド・コネクタ: bbox が斜めの包絡でしかないので対象外。
    - **文字 × 図形**: ラベル付けなので `overlap` の対象外
      （`occluded` には参加する — 完全に覆われたら本当に読めない）。
      ただし**文字 × 文字は報告する**。ラベルが図形に重なるのは意図的だが、
      ラベルとキャプションが重なるのは意図的ではありえない（内包も同様）。
    - 同じ `group_id`: 意図的な合成。
    - 完全内包: 「箱の中のラベル」は正常。`occluded` 側で判断する。
    - 塗りなしの図形: 輪郭線しか描かないので、`overlap_harms` が真のときだけ報告する。
    """
    if not (overlap or occluded):
        return []
    candidates = [o for o in snapshot.objects if o.visible and o.areal]
    findings: list[dict[str, Any]] = []
    cache: InkCache = {}
    for i, a in enumerate(candidates):
        for b in candidates[i + 1 :]:
            if a.group_id is not None and a.group_id == b.group_id:
                continue
            if not bx.obb_overlap(a.box, a.rotation, b.box, b.rotation):
                continue
            # z が後ろ（配列の後ろ）のほうが手前。
            front, back = (b, a) if b.z_index > a.z_index else (a, b)
            if (
                occluded
                and front.opaque
                and bx.covers(front.type, front.box, front.rotation, back.box, back.rotation)
            ):
                findings.append(
                    _finding(
                        "occluded",
                        back,
                        f"オブジェクト {back.id} ({back.type}) は"
                        f" {front.id} ({front.type}) に完全に覆われて見えません",
                        by=front.id,
                    )
                )
                continue
            if not overlap:
                continue
            a_textual = a.type in _TEXTUAL_TYPES
            b_textual = b.type in _TEXTUAL_TYPES
            if a_textual != b_textual:
                # 文字 × 図形。**本当にラベルであるときだけ**免除する。
                # 「文字が図形に重なるのは仕事」は、その図形のラベルである場合の
                # 話であって、上を流れてきただけの注釈には当てはまらない。
                text_obj, shape_obj = (a, b) if a_textual else (b, a)
                if labels_shape(text_obj, shape_obj):
                    continue
            elif not a_textual:
                # 図形 × 図形。内包は重なり警告にしない（`occluded` の担当）。
                if bx.obb_contains(front.box, front.rotation, back.box, back.rotation) or (
                    bx.obb_contains(back.box, back.rotation, front.box, front.rotation)
                ):
                    continue
            # 文字 × 文字はここまで素通しする。**文字同士の重なりは常に破綻**
            # （内包も含む）。ラベルとキャプションが重なるのは意図的ではありえない。
            inter_area = bx.obb_overlap_area(a.box, a.rotation, b.box, b.rotation)
            smaller = min(bx.area(a.box), bx.area(b.box))
            if smaller <= 0.0:
                continue
            ratio = inter_area / smaller
            if ratio < OVERLAP_MIN_RATIO or not overlap_harms(front, back, cache):
                continue
            mover, anchor = overlap_mover(a, b)
            findings.append(
                _finding(
                    "overlap",
                    mover,
                    f"オブジェクト {mover.id} ({mover.type}) と {anchor.id} ({anchor.type}) が"
                    f" 面積比 {ratio:.0%} で重なっています",
                    other_id=anchor.id,
                    ratio=round(ratio, 4),
                    area=round(inter_area, 2),
                )
            )
    return findings


def overlap_mover(a: ObjectSnapshot, b: ObjectSnapshot) -> tuple[ObjectSnapshot, ObjectSnapshot]:
    """重なっている 2 つのうち、**動かすべき方**と基準にする方を返す。

    所見の `id` はこの「動かすべき方」にする。`corrected_call` は `id` を
    `other_id` の下へずらすので、ここを取り違えると**整列済みの図のほうが動いて
    レイアウトが壊れる**（実機で発生: 流れてきた注釈ではなく、並べたブロックが
    列から外された）。

    規則:

    - 文字 × 図形: **文字を動かす**。図形は図の骨格で、文字は後から載せた注釈。
    - それ以外: 後から作られた（z が手前の）方を動かす。先にあったものが
      その図の意図で、後から重ねた方が侵入者、とみなすのが自然。
    """
    a_textual = a.type in _TEXTUAL_TYPES
    b_textual = b.type in _TEXTUAL_TYPES
    if a_textual != b_textual:
        return (a, b) if a_textual else (b, a)
    return (a, b) if a.z_index > b.z_index else (b, a)


def _color_under(grid: ObjectSnapshot, obj: ObjectSnapshot) -> str | None:
    """`obj` の文字の矩形の半分以上を塗ったセルが覆うなら、そのうち最も広い色。"""
    x, y, w, h = bx.normalized(grid.box)
    own = bx.box_center(bx.normalized(obj.box))
    quad = []
    for corner in bx.corners(obj.text_rect or obj.box):
        turned = bx.rotate_point(corner, own, obj.rotation)
        px, py = bx.rotate_point(turned, (x + w / 2.0, y + h / 2.0), -grid.rotation)
        quad.append((px - x, py - y))
    left, right = min(p[0] for p in quad), max(p[0] for p in quad)
    top, bottom = min(p[1] for p in quad), max(p[1] for p in quad)
    xs = spans(w, len(grid.cells[0]), grid.cell_gap)
    areas: dict[str, float] = {}
    for (y0, y1), row in zip(spans(h, len(grid.cells), grid.cell_gap), grid.cells, strict=False):
        if y1 <= top or y0 >= bottom:
            continue
        for (x0, x1), cell in zip(xs, row, strict=False):
            if x1 <= left or x0 >= right or not is_cell_color(cell):
                continue
            clipped = bx.clip_polygon(quad, bx.corners((x0, y0, x1 - x0, y1 - y0)))
            areas[cell] = areas.get(cell, 0.0) + bx.polygon_area(clipped)
    if not areas or sum(areas.values()) < bx.polygon_area(quad) / 2.0:
        return None
    return max(areas, key=areas.__getitem__)


def _in_grid_gap(grid: ObjectSnapshot, px: float, py: float) -> bool:
    """grid の箱の中の点（左上が原点）が、セルの間のすき間にあるか。"""
    _x, _y, w, h = bx.normalized(grid.box)
    if not grid.cells or not grid.cells[0]:
        return False
    xs = spans(w, len(grid.cells[0]), grid.cell_gap)
    ys = spans(h, len(grid.cells), grid.cell_gap)
    return not (any(a <= px <= b for a, b in xs) and any(a <= py <= b for a, b in ys))


def background_behind(snapshot: DocumentSnapshot, obj: ObjectSnapshot) -> tuple[str | None, str]:
    """`obj` の背後の色と、その出どころ。

    z が下で最も手前にある「obj の中心を含む」オブジェクトの塗りを採る。
    **画像が背後にある場合は色を返さない**（画素を推測しないため）。
    自前の背景（`background`）を持つ text は、箱全体を塗るので rect/ellipse の
    塗りと同様に背景源になる（2026-09-25 追加。背景の無い text はグリフの
    隙間だらけなので従来どおり透過し、さらに下を見る）。
    見つからなければアートボード背景。
    """
    center = bx.box_center(bx.normalized(obj.box))
    for other in sorted(snapshot.objects, key=lambda o: o.z_index, reverse=True):
        if other.z_index >= obj.z_index or not other.visible or other.id == obj.id:
            continue
        if not other.areal or not bx.point_in_obb(center, other.box, other.rotation):
            continue
        if other.type == "ellipse" and not bx.point_in_ellipse(center, other.box, other.rotation):
            continue
        if other.type == "image":
            return (None, f"object:{other.id}")
        if other.type in ("rect", "ellipse"):
            if is_unfilled(other):
                continue  # 透明な図形は背景にならない。さらに下を見る
            return (other.fill, f"object:{other.id}")
        if other.type == "grid":
            box = bx.normalized(other.box)
            x, y = bx.rotate_point(center, bx.box_center(box), -other.rotation)
            color = cell_color_at(
                other.cells, other.cell_gap, box[2], box[3], x - box[0], y - box[1]
            )
            if color is None and _in_grid_gap(other, x - box[0], y - box[1]):
                # 中心がすき間でも、文字はセルに乗っていることがあるので面積で見る。
                color = _color_under(other, obj)
            if color is None:
                continue  # null セル・すき間は透けるので、さらに下を見る
            return (color, f"object:{other.id}")
        if other.type == "text":
            if other.background is None:
                continue  # 背景の無い文字は覆い隠さない。さらに下を見る
            return (other.background, f"object:{other.id}")
    return (snapshot.artboard.background, "artboard")


def find_host_shape(snapshot: DocumentSnapshot, obj: ObjectSnapshot) -> ObjectSnapshot | None:
    """`obj`（文字）が**ラベル付けしている**図形。無ければ None。

    「中心が入っている」だけでは足りない。図の上を流れてきただけの注釈も
    たまたま中心がブロックに乗るので、それを「ラベル」と誤認すると
    「ラベルがはみ出している」という嘘の警告が出る（実機デモで発生）。
    **面積の過半（`HOST_MIN_INSIDE_RATIO`）がその図形の中にあること**を
    ラベルである証拠として要求する。
    """
    for other in sorted(snapshot.objects, key=lambda o: o.z_index, reverse=True):
        if not other.visible or other.id == obj.id:
            continue
        # 判定は `labels_shape` に一本化する（`check_overlap` の免除と同じ基準）。
        if labels_shape(obj, other):
            return other
    return None


def drawn_font_px(type_name: str, font_size: float, font_dpi: float) -> float:
    """font_size が描かれる px。math だけは font_size がそのまま px（箱に合わせた拡縮は別）。"""
    if type_name == "math":
        return font_size
    return float(legibility.text_font_px(font_size, font_dpi))


def _effective_pt(snapshot: DocumentSnapshot, type_name: str, font_size: float) -> float:
    return legibility.effective_point_size(
        drawn_font_px(type_name, font_size, snapshot.font_dpi),
        snapshot.artboard.width_px,
        snapshot.artboard.width_mm,
    )


def is_small_text(effective_pt: float) -> bool:
    """出力実寸 `effective_pt` が小さすぎるか。0 以下（換算不能）は False。"""
    return 0.0 < effective_pt < MIN_EFFECTIVE_PT - SMALL_TEXT_TOLERANCE_PT


def smallest_readable_px(artboard: ArtboardSnapshot) -> int | None:
    """`is_small_text` にならない最小の整数 px。換算できなければ None。"""
    target = legibility.point_size_to_px(
        MIN_EFFECTIVE_PT - SMALL_TEXT_TOLERANCE_PT, artboard.width_px, artboard.width_mm
    )
    if target <= 0.0:
        return None
    px = max(math.floor(target), 1)
    while is_small_text(legibility.effective_point_size(px, artboard.width_px, artboard.width_mm)):
        px += 1
    return px


def drawn_text_corners(obj: ObjectSnapshot) -> list[bx.Point]:
    """文字が実際に描かれる矩形の 4 隅（回転後）。背景つき・採寸なし・math は箱の 4 隅。"""
    center = bx.box_center(bx.normalized(obj.box))
    block = obj.box if obj.text_block is None else obj.text_block
    return [bx.rotate_point(p, center, obj.rotation) for p in bx.corners(block)]


def inside_host(obj: ObjectSnapshot, host: ObjectSnapshot) -> bool:
    """文字がラベル先の実形状に収まっているか。

    楕円は、箱ではなく描かれる文字の矩形で見る（楕円と同じ箱に置いて中央揃えにすると、
    箱の 4 隅は必ず楕円の外に出るため）。
    """
    if host.type != "ellipse":
        return bx.covers(host.type, host.box, host.rotation, obj.box, obj.rotation)
    grown = bx.inflate(host.box, OVERFLOW_TOLERANCE_PX)
    return all(bx.point_in_ellipse(p, grown, host.rotation) for p in drawn_text_corners(obj))


def check_text(
    snapshot: DocumentSnapshot,
    *,
    text_overflow: bool,
    low_contrast: bool,
    small_text: bool,
) -> list[dict]:
    """文字のあふれ・コントラスト・実寸サイズ。

    線のラベルはコントラストと実寸サイズだけを見る（所見に `part="label"`）。
    """
    if not (text_overflow or low_contrast or small_text):
        return []
    artboard = snapshot.artboard
    findings: list[dict[str, Any]] = []
    for obj in snapshot.objects:
        # `label` が空でないのはラベルを持つ線だけ（`diagnose` が `has_label` で決める）。
        if obj.visible and obj.label:
            findings.extend(
                _line_label_findings(
                    snapshot, obj, low_contrast=low_contrast, small_text=small_text
                )
            )
        if obj.type not in _TEXTUAL_TYPES or not obj.visible:
            continue
        if obj.type == "text" and not obj.text:
            continue

        if text_overflow:
            findings.extend(_text_overflow_findings(snapshot, obj))
        if small_text and obj.font_size > 0.0:
            effective_pt = _effective_pt(snapshot, obj.type, obj.font_size)
            if is_small_text(effective_pt):
                findings.append(
                    _finding(
                        "small_text",
                        obj,
                        f"オブジェクト {obj.id} ({obj.type}) は出力実寸で"
                        f" {effective_pt:.1f}pt になり、{MIN_EFFECTIVE_PT}pt を下回ります",
                        effective_pt=round(effective_pt, 2),
                        threshold_pt=MIN_EFFECTIVE_PT,
                        font_size=obj.font_size,
                        font_size_px=drawn_font_px(obj.type, obj.font_size, snapshot.font_dpi),
                        px_per_mm=round(
                            legibility.px_per_mm(artboard.width_px, artboard.width_mm), 4
                        ),
                        # math は箱に中心フィットするため、実際にはこれより小さくなりうる。
                        approximate=obj.type == "math",
                    )
                )
        if low_contrast and obj.color:
            findings.extend(_contrast_findings(snapshot, obj))
    return findings


def _line_label_findings(
    snapshot: DocumentSnapshot, obj: ObjectSnapshot, *, low_contrast: bool, small_text: bool
) -> list[dict[str, Any]]:
    """線のラベルの実寸サイズとコントラスト。

    コントラストは、ラベル自身の背景が下を隠しきるときだけ見る。背景なし・半透明の
    ラベルは下地（線や図形）が分からないので黙る。
    """
    artboard = snapshot.artboard
    effective_pt = _effective_pt(snapshot, obj.type, obj.label_font_size)
    findings: list[dict[str, Any]] = []
    if small_text and obj.label_font_size > 0.0 and is_small_text(effective_pt):
        findings.append(
            _finding(
                "small_text",
                obj,
                f"オブジェクト {obj.id} ({obj.type}) のラベルは出力実寸で"
                f" {effective_pt:.1f}pt になり、{MIN_EFFECTIVE_PT}pt を下回ります",
                part="label",
                effective_pt=round(effective_pt, 2),
                threshold_pt=MIN_EFFECTIVE_PT,
                font_size=obj.label_font_size,
                font_size_px=drawn_font_px(obj.type, obj.label_font_size, snapshot.font_dpi),
                px_per_mm=round(legibility.px_per_mm(artboard.width_px, artboard.width_mm), 4),
                approximate=False,
            )
        )
    background = obj.label_background
    if not (low_contrast and obj.label_color and background and obj.opacity >= OPAQUE_THRESHOLD):
        return findings
    try:
        ratio = legibility.contrast_ratio(obj.label_color, background)
    except ValueError:
        return findings  # 色が壊れている。値の検証は validate.py の仕事
    required = legibility.required_ratio(
        effective_pt if effective_pt > 0.0 else obj.label_font_size
    )
    if ratio < required:
        findings.append(
            _finding(
                "low_contrast",
                obj,
                f"オブジェクト {obj.id} のラベルの文字色 {obj.label_color} は背景 {background}"
                f" に対してコントラスト比 {ratio:.2f}（必要 {required}）で読みにくい状態です",
                part="label",
                ratio=round(ratio, 2),
                required=required,
                foreground=obj.label_color,
                background=background,
                background_source=f"object:{obj.id}",
            )
        )
    return findings


def _text_overflow_findings(
    snapshot: DocumentSnapshot, obj: ObjectSnapshot
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    _x, _y, w, h = bx.normalized(obj.box)
    # math は `MathItem` が箱に中心フィットさせるので自分の箱からはあふれない。
    if obj.type == "text" and obj.text_layout_size is not None:
        lw, lh = obj.text_layout_size
        dx = max(0.0, lw - w)
        dy = max(0.0, lh - h)
        if dx > OVERFLOW_TOLERANCE_PX or dy > OVERFLOW_TOLERANCE_PX:
            findings.append(
                _finding(
                    "text_overflow",
                    obj,
                    f"オブジェクト {obj.id} の文字が自分の箱から"
                    f" 右に {dx:.0f}px・下に {dy:.0f}px あふれています",
                    kind="own_box",
                    overflow=[round(dx, 2), round(dy, 2)],
                    text_bbox=[obj.box[0], obj.box[1], round(lw, 2), round(lh, 2)],
                )
            )
            return findings
    host = find_host_shape(snapshot, obj)
    if host is not None and not inside_host(obj, host):
        if host.type != "ellipse":
            text_bbox = list(bx.normalized(obj.box))
        else:
            shown = obj.box if obj.text_block is None else obj.text_block
            text_bbox = [round(v, 2) for v in bx.normalized(shown)]
        findings.append(
            _finding(
                "text_overflow",
                obj,
                f"オブジェクト {obj.id} の文字がラベル先の"
                f" {host.id} ({host.type}) からはみ出しています",
                kind="host_shape",
                host_id=host.id,
                text_bbox=text_bbox,
            )
        )
    return findings


def _effective_background(
    snapshot: DocumentSnapshot, obj: ObjectSnapshot
) -> tuple[str | None, str]:
    """`obj`（text）の文字の直下に実際に見える背景色と、その出どころ。

    `obj` に自前の背景（`background`）があれば、箱全体を塗るのでそれが最優先の
    背景源になる（`background_behind` のように別オブジェクトを探しに行く必要は
    ない）。`opacity < 1` ならその背景自体が下地（`background_behind` の色）と
    透けて混ざる（2026-09-25 追加。`reports/text.md` §9）。

    **文字インクは、この関数が返す背景色の上にさらに合成する（二重合成）
    のが正しい**（2026-09-25 訂正。以前の実装は単一合成を正としていたが、
    それは実際の描画と逆だった）。画面・PNG・PDF（`scene.render` /
    `QPrinter`）はどれも `TextItem.paint` を通り、`fillRect(背景)` を描いた
    **同じ paint 呼び出しの中で**その上に文字インクを重ねる。`QGraphicsItem`
    の opacity は `painter.setOpacity(...)` としてプリミティブごとに適用され、
    中間レイヤーは作られない。したがって文字インクは「一度 opacity で
    下地と合成済みの背景」の上に、もう一度同じ opacity で合成される
    （二重合成）。これは実測で確認済み: 白文字・不透明度 0.5・紺背景
    `#001f3f`・白いアートボードで、画面／PNG／PDF はいずれもコントラスト比
    1.94 相当を描画する（単一合成モデルの計算値 3.31 はどの出力にも現れない）。
    **SVG も同じ二重合成**（`app/export/svg_exporter.py::_render_text` が
    round-2 で修正済み。背景ありで `opacity < 1` のときは `<g>` 側の opacity
    を 1.0 にし、背景 `<rect>` とグリフ（`<path>`/`<text>`）のそれぞれに
    `opacity` 属性を個別に出す＝プリミティブごとの合成を再現しているため、
    グループ opacity による単一合成にはならない）。SVG だけ `<g opacity=...>`
    のグループ opacity で単一合成になり読みやすく見えていたのは round-1 時点
    の話（`reports/text.md` §10）で、現在は画面・PNG・PDF・SVG のどれも同じ
    コントラスト比 1.94 を描く。
    """
    own_background = obj.background
    under, source = background_behind(snapshot, obj)
    if own_background is None:
        return (under, source)
    if obj.opacity >= OPAQUE_THRESHOLD:
        # 完全不透明。下地が不明（画像等）でも、自分の背景が完全に覆うので関係ない。
        return (own_background, f"object:{obj.id}")
    if under is None:
        # 半透明で、かつ下地が不明（画像等）。画素を推測しない。
        return (None, f"object:{obj.id}")
    try:
        blended = legibility.blend_over(own_background, under, obj.opacity)
    except ValueError:
        return (None, f"object:{obj.id}")
    return (blended, f"object:{obj.id}")


def _contrast_findings(snapshot: DocumentSnapshot, obj: ObjectSnapshot) -> list[dict[str, Any]]:
    background, source = _effective_background(snapshot, obj)
    if background is None:
        # 画像の上の文字。画素を推測しない(嘘の警告より沈黙を選ぶ)。
        return []
    assert obj.color is not None
    try:
        # 文字インクは、この背景の上にもう一度 opacity で合成する（二重合成。
        # 関数 docstring 参照）。
        foreground = legibility.blend_over(obj.color, background, obj.opacity)
        ratio = legibility.contrast_ratio(foreground, background)
    except ValueError:
        return []  # 色が壊れている。値の検証は validate.py の仕事
    effective_pt = _effective_pt(snapshot, obj.type, obj.font_size)
    required = legibility.required_ratio(effective_pt if effective_pt > 0.0 else obj.font_size)
    if ratio >= required:
        return []
    return [
        _finding(
            "low_contrast",
            obj,
            f"オブジェクト {obj.id} の文字色 {obj.color} は背景 {background} に対して"
            f" コントラスト比 {ratio:.2f}（必要 {required}）で読みにくい状態です",
            ratio=round(ratio, 2),
            required=required,
            foreground=obj.color,
            background=background,
            background_source=source,
        )
    ]


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------


def analyze(
    snapshot: DocumentSnapshot,
    checks: tuple[str, ...] | None = None,
    ids: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    """スナップショットを解析して所見の一覧を返す（純関数・スレッド安全）。

    `checks` に含まれない検査は**計算そのものを行わない**（遅延評価）。
    `ids` を渡すと、その id を参照する所見だけに絞る。
    """
    enabled = set(CHECK_NAMES if checks is None else checks)
    findings = check_bounds(
        snapshot,
        offscreen="offscreen" in enabled,
        degenerate="degenerate" in enabled,
        clipped="clipped" in enabled,
    )
    findings += check_overlap(
        snapshot,
        overlap="overlap" in enabled,
        occluded="occluded" in enabled,
    )
    if "overlap" in enabled:
        findings += check_label_overlap(snapshot)
        findings += check_label_crossing(snapshot)
    if "occluded" in enabled:
        findings += check_label_cover(snapshot)
    findings += check_text(
        snapshot,
        text_overflow="text_overflow" in enabled,
        low_contrast="low_contrast" in enabled,
        small_text="small_text" in enabled,
    )
    findings += check_invisible(snapshot, invisible="invisible" in enabled)
    if ids is not None:
        wanted = set(ids)
        findings = [f for f in findings if wanted & referenced_ids(f)]
    return findings


def referenced_ids(finding: dict[str, Any]) -> set[int]:
    """所見が言及している全 id（`ids` フィルタ用）。"""
    return {
        int(finding[key])
        for key in ("id", "other_id", "by", "host_id")
        if isinstance(finding.get(key), int)
    }


def summarize(findings: list[dict[str, Any]]) -> dict[str, Any]:
    by_code: dict[str, int] = {}
    for finding in findings:
        by_code[finding["code"]] = by_code.get(finding["code"], 0) + 1
    return {"total": len(findings), "by_code": by_code}
