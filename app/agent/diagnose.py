"""診断のスナップショット作成（Qt 依存の薄い層）。

判定そのものは `app/graphics/diagnostics.py`（Qt 非依存の純関数）にある。
ここは `Document` を読み、文字の実レイアウトを `text_outline.measure_text` で採寸して
`DocumentSnapshot` に写す役だけを持つ。

**この 2 段構えにしてある理由**（安易に 1 枚にまとめないこと）:

1. **応答性**。スナップショットさえ作れば、解析は `Document` にも Qt にも
   触らないので、そのままワーカースレッドへ出せる（`critique(async_=True)`）。
   同じ関数の中で `Document` を読みながら計算していたら、GUI スレッドから
   出せず、大きな図で画面が固まる。
2. **遅延評価**。要求された検査に必要な値だけを採寸する。文字採寸は
   QTextLayout エンジンを通るので、コントラストだけ見たい呼び出しで全テキストを
   採寸するのは無駄。
3. **キャッシュ**。`Document.revision` が変わらない限り結果は変わらないので、
   直近 1 件を憶えておけば「render の warnings → critique」のような連続呼び出しが
   ただになる。
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np

from app.graphics import boxes as bx
from app.graphics import diagnostics, legibility
from app.graphics.avoid import collect_obstacles
from app.graphics.grid import has_filled_cell, is_cell_color, is_cell_stroked, rows_of
from app.graphics.polyline import label_anchor, project_onto_polyline
from app.graphics.routing import _model_anchor_sets, connector_path, connector_route
from app.graphics.strokes import FILL_TYPES, is_stroked, is_unfilled
from app.model.geometry import translate_geom
from app.model.objects import binding_slots

if TYPE_CHECKING:
    from app.export.line_label import RouteMemo
    from app.model.document import Document
    from app.model.objects import BaseObject

CHECK_NAMES = diagnostics.CHECK_NAMES

#: コネクタの経路全体の矩形を見る検査。
_CHECKS_NEEDING_ROUTE_BOX = frozenset({"offscreen", "clipped"})
#: 文字採寸が必要な検査。これ以外しか要求されていないなら採寸しない。
_CHECKS_NEEDING_TEXT_METRICS = frozenset({"text_overflow"})
#: font_size(pt) を px に直す検査（と、その修正案）。
_CHECKS_NEEDING_FONT_DPI = frozenset({"text_overflow", "low_contrast", "small_text"})
#: 線のラベルの箱（採寸が要る）を見る検査。
_CHECKS_NEEDING_LABEL_BOX = frozenset({"offscreen", "clipped", "overlap", "occluded", "small_text"})

#: 修正案の位置が、図形・アートボードの端・線との間に空ける余裕(px)。接続先が
#: 1px 動いただけで同じ所見が戻らないようにする。
_LABEL_CLEARANCE_PX = 3.0
#: 余白を取れないときでも残す余裕(px)。所見は許容量まで黙るので、その分を使い切る位置は
#: 接続先が 1px 動いただけで所見が戻る。箱をこの分だけ広げて、入り込まない位置にする。
_LABEL_MIN_CLEARANCE_PX = diagnostics.LABEL_OVERLAP_TOLERANCE_PX
#: 修正案の位置は、ラベルの箱の縁から自分の線までがこの px（箱の高さの方が大きければ
#: その高さ）以内のものに限る。離れすぎると、どの線のラベルか分からなくなる。
_LABEL_MAX_DISTANCE_PX = 64.0
#: 修正案の候補の元にする図形の数の上限（ラベルに近い順）。
_LABEL_MAX_NEIGHBORS = 30
#: 1 回の `with_suggestions` で「他の線やラベルにも掛からない移し先」を探す計算量の
#: 上限（候補数 × 突き合わせる線分とラベルの数の総和）。GUI スレッドを固めないため。
#: 図形を欠かない移し先の有無はこの上限に関係なく全候補を見るので、使い切っても
#: 案は出る（他の線やラベルを避けなくなるだけ）。時間でなく数で切るので結果は決定的。
_LABEL_SEARCH_BUDGET = 30_000_000
#: 移し先の候補をまとめて判定する数。多くは最初の数個で決まるので小さく始めて 4 倍ずつ増やす。
_LABEL_FIRST_CHUNK = 32
_LABEL_MAX_CHUNK = 256

#: グループの一部だけを動かす案を出さない理由（所見の `hint`）。
_HINT_GROUP_MOVED = "このグループ全体を動かす案は先の所見に付けてあります（2 回動かすとずれます）"
_HINT_GROUP_NO_FIX = (
    "グループの一部だけを動かすと図が崩れるので修正案はありません。"
    "動かすときは move_objects でグループ全員を同じ dx/dy だけ動かしてください"
)
_HINT_GROUP_LOCKED = (
    "グループにロック済みのオブジェクトがあり、一部だけを動かすと図が崩れるので修正案は"
    "ありません。動かすにはロックの解除が要るので、ユーザーに確認してください"
)
#: `overlap` の移し先がどの側でも枠線を横切るときの `hint`。
_HINT_OVERLAP_NO_SIDE = (
    "相手の上下左右に他へ掛からずに置ける空きが無く、下へ動かすと枠線に掛かるので修正案は"
    "ありません。空いている場所へ移すか、大きさや枠を変えてください"
)
#: `overlap` の移動案で試す側（この順）と、note で使う名前。
_OVERLAP_SIDES = {"below": "下", "above": "上", "right_of": "右", "left_of": "左"}
#: `overlap` の移動案で、相手との間に空ける距離(px)。
_OVERLAP_GAP_PX = 40

#: 紙の外の経由点を寄せるときに、アートボードの端との間に空ける余裕(px)。
_WAYPOINT_MARGIN_PX = 12.0

_TEXTUAL_TYPES = frozenset({"text", "math"})
#: 線に付いて動くラベルを持てる型。
_LINE_LABEL_TYPES = frozenset({"line", "arrow", "connector"})
#: `update_objects` で width/height を直接書ける型（幾何が box のもの）。
#: line/arrow は p1/p2、connector はアンカーが真実源なので縮められない。
_RESIZABLE_TYPES = frozenset(
    {"rect", "ellipse", "image", "text", "math", "freehand", "curve", "grid"}
)


def _text_sizes(
    obj: BaseObject,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None, diagnostics.Box | None]:
    """text の実レイアウト寸法・内容にちょうど合う寸法・文字の矩形（回転前）を採る。

    `TextItem._text_layout_rect` と**同じ経路**（`font_for` +
    `text_outline.measure_text` の QTextLayout エンジン）を通す。式を写すと
    DPI ピン留め規則や折返しモードがずれて、シーンに出ている見た目と
    診断結果が食い違う。
    """
    from app.export.text_outline import text_block_rect
    from app.scene.items.text_item import default_text_size, font_for

    if obj.type != "text" or not obj.text:
        return (None, None, None)
    font = font_for(obj)
    rect = text_block_rect(
        obj.text, font, float(obj.width), float(obj.height), obj.align, obj.valign
    )
    block = (obj.x + rect.x(), obj.y + rect.y(), rect.width(), rect.height())
    return ((rect.width(), rect.height()), default_text_size(obj.text, font), block)


def _moved_route_box(document: Document, obj: BaseObject) -> Callable[[float, float], Any] | None:
    """両端が固定点のコネクタを平行移動した後の経路の外接矩形を解く関数。

    接続ありのコネクタは `move_objects` で端点が動かないので None。関数は
    `Document` を参照せず、写した値だけで解く（`critique(async_=True)` の
    ワーカースレッドから呼ばれる）。
    """
    if obj.source_id is not None or obj.target_id is not None:
        return None
    conn = dataclasses.replace(
        obj,
        source_point=[float(v) for v in obj.source_point],
        target_point=[float(v) for v in obj.target_point],
    )
    obstacles = collect_obstacles(document, obj) if obj.routing == "orthogonal" else []

    def solve(dx: float, dy: float) -> tuple[float, float, float, float]:
        # `move_objects` と同じ平行移動（経由点も一緒に動く）。
        moved = dataclasses.replace(conn, **translate_geom(conn, dx, dy)[1])
        return _extent(connector_route(moved, None, None, obstacles))

    return solve


def _extent(points: list[tuple[float, float]]) -> diagnostics.Box:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


class _WaypointRoute:
    """経由点を差し替えたときの経路。`Document` を参照せず、写した値だけで解く。

    GUI スレッドで作り、`critique(async_=True)` のワーカースレッドからも呼ばれる。
    """

    def __init__(self, document: Document, obj: BaseObject) -> None:
        self._conn = dataclasses.replace(
            obj,
            source_point=[float(v) for v in obj.source_point],
            target_point=[float(v) for v in obj.target_point],
        )
        self._sets = _model_anchor_sets(document, obj)
        # 経由点を書き換える案が通るか。ロック済みは update_objects が拒む。
        self.editable = not obj.locked
        # 経由点つきの経路は障害物を見ないので、ここで写す図形は「新しく図形を通るか」の
        # 判定だけに使う（自分の接続先も数える）。外接矩形ではなく実際の形で持つ
        # （外接矩形の隅をかすめる線が「もう通っている」扱いになり、貫通を見逃すため）。
        # 縁をかすめるだけは数えないので 1px 縮める。
        self._bodies: list[tuple[diagnostics.Box, float, bool, float]] = []
        for body in document.objects:
            if body.GEOMETRY != "box" or not body.visible:
                continue
            if body.width <= 2.0 or body.height <= 2.0:
                continue
            radius = float(getattr(body, "corner_radius", 0.0)) if body.type == "rect" else 0.0
            self._bodies.append(
                (
                    bx.inflate((body.x, body.y, body.width, body.height), -1.0),
                    float(body.rotation),
                    body.type == "ellipse",
                    max(radius - 1.0, 0.0),
                )
            )

    def solve(self, waypoints: list[list[float]]) -> list[tuple[float, float]]:
        return connector_path(self._conn, *self._sets, [], live_waypoints=waypoints).points

    def moved(self, dx: float, dy: float) -> list[tuple[float, float]]:
        """`move_objects` で平行移動した後の経路。"""
        conn = dataclasses.replace(self._conn, **translate_geom(self._conn, dx, dy)[1])
        return connector_path(conn, *self._sets, []).points

    def crossed(self, points: list[tuple[float, float]]) -> set[int]:
        return {
            i
            for i, (box, rotation, ellipse, radius) in enumerate(self._bodies)
            if any(
                bx.segment_crosses_shape(p, q, box, rotation, ellipse=ellipse, corner_radius=radius)
                for p, q in zip(points, points[1:], strict=False)
            )
        }


def _object_snapshot(
    document: Document,
    obj: BaseObject,
    z_index: int,
    *,
    measure_text: bool,
    measure_labels: bool,
    measure_routes: bool,
    routes: RouteMemo,
) -> diagnostics.ObjectSnapshot:
    from app.export.line_label import memo_bounding_box, memo_route_bounding_box

    layout_size: tuple[float, float] | None = None
    natural_size: tuple[float, float] | None = None
    text_rect: diagnostics.Box | None = None
    if measure_text and obj.type == "text":
        layout_size, natural_size, text_rect = _text_sizes(obj)
    labeled = obj.type in _LINE_LABEL_TYPES
    has_text = False
    if labeled:
        from app.export.line_label import has_label

        has_text = has_label(obj)
    label_box = None
    label_points: tuple[tuple[float, float], ...] = ()
    # ラベルの無い線の経路も採る（ラベルの移し先がその線を消さないようにするため）。
    if measure_labels and labeled:
        from app.export.line_label import label_path, label_text_object

        points = label_path(document, obj, routes)
        label_points = tuple((float(p[0]), float(p[1])) for p in points)
        tobj = label_text_object(obj, points) if has_text else None
        if tobj is not None:
            label_box = (tobj.x, tobj.y, tobj.width, tobj.height)
    route_box = None
    moved_route_box = None
    waypoints: tuple[tuple[float, float], ...] = ()
    waypoint_route = None
    if obj.type == "connector":
        waypoints = tuple((float(p[0]), float(p[1])) for p in obj.waypoints)
    if measure_routes and obj.type == "connector":
        route_box = memo_route_bounding_box(document, obj, routes)
        moved_route_box = _moved_route_box(document, obj)
        # ロック済みは update_objects が拒むので、経由点の案を作らない。
        if waypoints:
            waypoint_route = _WaypointRoute(document, obj)
    # 経路を使う検査が無く、呼び出し側も解いていなければ、端点だけを解く。
    use_route = measure_labels or measure_routes or obj.id in routes
    # 線（stroke / stroke_width）を写す型。grid の stroke は外枠。
    framed = obj.type in FILL_TYPES or obj.type == "grid"
    grid: dict[str, Any] = {}
    if obj.type == "grid":
        grid = {
            "cells": tuple(
                tuple(c if is_cell_color(c) else None for c in row) for row in rows_of(obj.cells)
            ),
            "cell_gap": float(obj.cell_gap),
            "cell_radius": float(obj.cell_radius),
            "cell_stroked": is_cell_stroked(obj),
            "cell_stroke_width": float(obj.cell_stroke_width),
        }
    return diagnostics.ObjectSnapshot(
        **grid,
        id=obj.id,
        type=obj.type,
        name=obj.name,
        box=memo_bounding_box(document, obj, routes if use_route else None),
        rotation=float(getattr(obj, "rotation", 0.0)),
        opacity=float(obj.opacity),
        visible=bool(obj.visible),
        z_index=z_index,
        group_id=getattr(obj, "group_id", None),
        fill=getattr(obj, "fill", None) if obj.type in FILL_TYPES else None,
        stroke=getattr(obj, "stroke", None) if framed else None,
        stroke_width=float(getattr(obj, "stroke_width", 0.0)) if framed else 0.0,
        color=getattr(obj, "color", None) if obj.type in _TEXTUAL_TYPES else None,
        background=getattr(obj, "background", None) if obj.type == "text" else None,
        has_alpha=bool(getattr(obj, "has_alpha", False)),
        corner_radius=float(obj.corner_radius) if obj.type == "rect" else 0.0,
        locked=bool(obj.locked),
        bound=any(getattr(obj, key) is not None for key, _, _ in binding_slots(obj.type)),
        text=str(getattr(obj, "text", "")),
        font_size=float(getattr(obj, "font_size", 0.0)),
        text_layout_size=layout_size,
        text_natural_size=natural_size,
        # 背景は箱全体を塗るので、背景つきは箱が描かれる範囲。
        text_block=text_rect if getattr(obj, "background", None) is None else None,
        text_rect=text_rect,
        align=str(getattr(obj, "align", "left")),
        valign=str(getattr(obj, "valign", "top")),
        label=obj.label if has_text else "",
        label_font_size=float(getattr(obj, "label_font_size", 0.0)) if labeled else 0.0,
        label_color=getattr(obj, "label_color", None) if labeled else None,
        label_background=getattr(obj, "label_background", None) if labeled else None,
        label_box=label_box,
        label_points=label_points,
        arrow_size=float(getattr(obj, "arrow_size", 0.0) or 0.0) if labeled else 0.0,
        line_width=float(obj.stroke_width) if labeled else 0.0,
        line_stroked=is_stroked(obj) if labeled else True,
        route_box=route_box,
        moved_route_box=moved_route_box,
        waypoints=waypoints,
        waypoint_route=waypoint_route,
    )


def _needs_text_metrics(document: Document, enabled: set[str]) -> bool:
    """text の採寸が要るか。

    `overlap` は面を塗らない図形があるとき、`low_contrast` は塗った grid があるとき
    （すき間の判定）に字面の矩形（`text_rect`）を読む。無いと箱で代用して、全検査の
    critique と結果が食い違う。curve は箱型でないので数えない。
    """
    if enabled & _CHECKS_NEEDING_TEXT_METRICS:
        return True
    if "low_contrast" in enabled and any(
        obj.type == "grid" and has_filled_cell(obj.cells) for obj in document.objects
    ):
        return True
    return "overlap" in enabled and any(
        diagnostics.only_lines(obj) and obj.type != "curve" for obj in document.objects
    )


def _needs_font_dpi(document: Document, enabled: set[str]) -> bool:
    return bool(enabled & _CHECKS_NEEDING_FONT_DPI) and any(
        obj.type in _TEXTUAL_TYPES or obj.type in _LINE_LABEL_TYPES for obj in document.objects
    )


def _font_dpi() -> float:
    """font_size(pt) を px に直す DPI。`font_for` と同じ解決結果を 72pt で測る。"""
    from app.model.objects import TextObject
    from app.scene.items.text_item import font_for

    return float(font_for(TextObject(id=0, font_size=72.0)).pixelSize())


def build_snapshot(
    document: Document,
    checks: tuple[str, ...] | None = None,
    routes: RouteMemo | None = None,
) -> diagnostics.DocumentSnapshot:
    """`Document` から解析用スナップショットを作る（**GUI スレッドで呼ぶこと**）。

    `checks` に文字採寸を要する検査が無ければ採寸しない。`routes` は呼び出し側が
    同じ呼び出しの中で解いたコネクタの経路（`line_label.RouteMemo`）。
    """
    routes = {} if routes is None else routes
    enabled = set(CHECK_NAMES if checks is None else checks)
    measure_text = _needs_text_metrics(document, enabled)
    measure_labels = bool(enabled & _CHECKS_NEEDING_LABEL_BOX)
    measure_routes = bool(enabled & _CHECKS_NEEDING_ROUTE_BOX)
    if measure_labels:
        from app.export.line_label import has_label

        measure_labels = any(
            obj.type in _LINE_LABEL_TYPES and has_label(obj) for obj in document.objects
        )
    artboard = document.artboard
    return diagnostics.DocumentSnapshot(
        artboard=diagnostics.ArtboardSnapshot(
            width_px=float(artboard.width_px),
            height_px=float(artboard.height_px),
            width_mm=float(artboard.physical.width_mm),
            target_dpi=int(artboard.physical.target_dpi),
            background=artboard.background,
        ),
        objects=tuple(
            _object_snapshot(
                document,
                obj,
                index,
                measure_text=measure_text,
                measure_labels=measure_labels,
                measure_routes=measure_routes,
                routes=routes,
            )
            for index, obj in enumerate(document.objects)
        ),
        doc_uid=document.uid,
        revision=document.revision,
        font_dpi=_font_dpi() if _needs_font_dpi(document, enabled) else legibility.DEFAULT_FONT_DPI,
    )


#: 直近 1 件の結果キャッシュ。キーは (doc_uid, revision, checks)。
#: `revision` はモデル変更のたびに進むので、古い結果が返ることはない。
_cache: tuple[tuple[Any, ...], list[dict[str, Any]], diagnostics.DocumentSnapshot] | None = None


def collect_detailed(
    document: Document,
    checks: tuple[str, ...] | None = None,
    ids: tuple[int, ...] | None = None,
    routes: RouteMemo | None = None,
) -> tuple[list[dict[str, Any]], diagnostics.DocumentSnapshot]:
    """所見とスナップショットを返す（GUI スレッド用の同期経路）。

    同じ `revision` に対する同じ検査の 2 度目以降はキャッシュを返す
    （`render(include=["warnings"])` の直後に `critique` を呼ぶ、という
    エージェントの自然な使い方で再計算しないため）。
    """
    global _cache
    key = (document.uid, document.revision, tuple(sorted(checks)) if checks else None)
    if _cache is not None and _cache[0] == key:
        _key, findings, snapshot = _cache
    else:
        snapshot = build_snapshot(document, checks, routes)
        findings = diagnostics.analyze(snapshot, checks)
        _cache = (key, findings, snapshot)
    return (filter_by_ids(findings, ids), snapshot)


def collect(
    document: Document,
    checks: tuple[str, ...] | None = None,
    ids: tuple[int, ...] | None = None,
    routes: RouteMemo | None = None,
) -> list[dict[str, Any]]:
    """診断を実行して所見の一覧を返す。"""
    return collect_detailed(document, checks, ids, routes)[0]


def filter_by_ids(
    findings: list[dict[str, Any]], ids: tuple[int, ...] | None
) -> list[dict[str, Any]]:
    if ids is None:
        return list(findings)
    wanted = set(ids)
    return [f for f in findings if wanted & diagnostics.referenced_ids(f)]


def invalidate_cache() -> None:
    """キャッシュを捨てる（テストと、ドキュメント差し替え時のため）。"""
    global _cache
    _cache = None


# --------------------------------------------------------------------------
# 修正案（そのまま送れる corrected_call）
# --------------------------------------------------------------------------


def _object(snapshot: diagnostics.DocumentSnapshot, oid: Any) -> diagnostics.ObjectSnapshot | None:
    return next((o for o in snapshot.objects if o.id == oid), None)


def suggest_fix(
    finding: dict[str, Any],
    snapshot: diagnostics.DocumentSnapshot,
    planner: _LabelPlanner | None = None,
) -> dict[str, Any] | None:
    """所見 1 件に対する `{tool, arguments, note}`。作れなければ None。

    送っても直らない案は返さない: ロック済みを書き換える案（force が無いと、
    `move_objects` / `update_objects` は拒否し、`order_objects` は黙って除く）と、
    接続端がある線・コネクタのはみ出しの移動案（接続端は動かないので、同じ所見が
    残る）。同期・非同期の両方がここを通る。

    グループの一員だけを動かす案も返さない（`_group_move`）。

    ここで返すものは**そのまま送れる呼び出し**であること。`tests/test_agent_methods.py`
    の `test_corrected_calls_bind_to_the_real_signature` が実シグネチャに束縛できる
    ことを恒久的に守る（提示した修正案が古くなる、が潰したかった失敗そのもの）。
    """
    return _fix(finding, snapshot, planner)[0]


def _fix(
    finding: dict[str, Any],
    snapshot: diagnostics.DocumentSnapshot,
    planner: _LabelPlanner | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """`suggest_fix` の本体。(修正案, 案を付けない理由の hint)。"""
    obj = _object(snapshot, finding.get("id"))
    if obj is None:
        return None, None
    corrected = _raw_fix(finding, obj, snapshot, planner)
    if corrected is None:
        no_side = finding.get("code") == "overlap" and "part" not in finding
        return None, _HINT_OVERLAP_NO_SIDE if no_side else None
    other = _object(snapshot, finding.get("other_id", finding.get("host_id")))
    group = None
    if _splits_group(finding, corrected, obj, other):
        group = obj.group_id
        moved = {} if planner is None else planner.moved_groups
        if group in moved or (other is not None and other.group_id in moved):
            return None, _HINT_GROUP_MOVED
        if any(o.locked for o in snapshot.objects if o.group_id == group):
            return None, _HINT_GROUP_LOCKED
        corrected = _group_move(finding, obj, other, snapshot, moved)
        if corrected is None:
            return None, _HINT_GROUP_NO_FIX
    moves = corrected["tool"] == "move_objects"
    if moves and finding.get("code") in ("clipped", "offscreen") and obj.bound:
        return None, None
    arguments = corrected["arguments"]
    written = [item["id"] for item in arguments.get("items", ())] + list(arguments.get("ids", ()))
    for oid in written:
        target = _object(snapshot, oid)
        if target is not None and target.locked:
            return None, None
    if group is not None and planner is not None:
        first = corrected["arguments"]["items"][0]
        planner.moved_groups[group] = (first["dx"], first["dy"])
    return corrected, None


def _splits_group(
    finding: dict[str, Any],
    corrected: dict[str, Any],
    obj: diagnostics.ObjectSnapshot,
    other: diagnostics.ObjectSnapshot | None,
) -> bool:
    """案がグループの一員だけの位置を変えるか（相手が同じグループなら中の調整なので除く）。"""
    if obj.group_id is None or finding.get("part") == "label":
        return False
    if other is not None and other.group_id == obj.group_id:
        return False
    if corrected["tool"] == "move_objects":
        return True
    items = corrected["arguments"].get("items", ())
    return corrected["tool"] == "update_objects" and any("x" in item for item in items)


def _union(boxes: list[diagnostics.Box]) -> diagnostics.Box:
    return _extent([p for x, y, w, h in boxes for p in ((x, y), (x + w, y + h))])


def _drawn_boxes(obj: diagnostics.ObjectSnapshot) -> list[diagnostics.Box]:
    return [obj.drawn_box] + ([] if obj.label_box is None else [obj.label_box])


def _shared_area(a: list[diagnostics.Box], b: list[diagnostics.Box]) -> float:
    return sum(bx.area(i) for p in a for q in b if (i := bx.intersection(p, q)) is not None)


def _shifted(boxes: list[diagnostics.Box], dx: float, dy: float) -> list[diagnostics.Box]:
    return [(x + dx, y + dy, w, h) for x, y, w, h in boxes]


def _group_move(
    finding: dict[str, Any],
    obj: diagnostics.ObjectSnapshot,
    other: diagnostics.ObjectSnapshot | None,
    snapshot: diagnostics.DocumentSnapshot,
    moved: dict[int, tuple[float, float]],
) -> dict[str, Any] | None:
    """グループの全員を同じ量だけ動かす案。収束を確かめられなければ None。

    ロック済みを含むグループには出さない。移し先がアートボードに収まらないか、他との
    重なりが今より増えるなら出さない。`moved` は先の所見で動かすと決めたグループの移動量。
    """
    code = finding.get("code")
    if code not in ("overlap", "clipped", "offscreen") or obj.locked:
        return None
    members = [o for o in snapshot.objects if o.group_id == obj.group_id]
    if any(o.locked for o in members):
        return None
    shown = [o for o in members if o.visible]
    if not shown:
        return None
    x, y, w, h = _union([box for o in shown for box in _drawn_boxes(o)])
    width, height = snapshot.artboard.width_px, snapshot.artboard.height_px
    if code == "overlap":
        if other is None:
            return None
        anchors = [other]
        if other.group_id is not None:
            anchors = [o for o in snapshot.objects if o.visible and o.group_id == other.group_id]
        ax, ay, aw, ah = _union([o.drawn_box for o in anchors])
        dx = ax + aw / 2.0 - (x + w / 2.0)
        dy = ay + ah + _OVERLAP_GAP_PX - y
    else:
        dx = min(max(x, 0.0), max(width - w, 0.0)) - x
        dy = min(max(y, 0.0), max(height - h, 0.0)) - y
    dx, dy = round(dx, 1), round(dy, 1)
    outside = [o for o in snapshot.objects if o.visible and o.group_id != obj.group_id]
    for member in shown:
        before = _drawn_boxes(member)
        after = _shifted(before, dx, dy)
        if not all(diagnostics.box_inside_artboard(box, width, height) for box in after):
            return None
        for target in outside:
            boxes = _drawn_boxes(target)
            there = _shifted(boxes, *moved.get(target.group_id, (0.0, 0.0)))
            if _shared_area(after, there) > _shared_area(before, boxes) + 1.0:
                return None
    return {
        "tool": "move_objects",
        "arguments": {"items": [{"id": o.id, "dx": dx, "dy": dy} for o in members]},
        "note": "グループの並びを保ったまま、全員を同じ量だけ動かします",
    }


def _raw_fix(
    finding: dict[str, Any],
    obj: diagnostics.ObjectSnapshot,
    snapshot: diagnostics.DocumentSnapshot,
    planner: _LabelPlanner | None,
) -> dict[str, Any] | None:
    code = finding.get("code")
    artboard = snapshot.artboard

    # 線のラベルの所見は `label_*` を直す（line/connector に font_size / color は無い）。
    if finding.get("part") == "label":
        return _suggest_label_fix(finding, obj, planner or _LabelPlanner(snapshot))

    if code in ("offscreen", "clipped") and obj.type == "connector":
        return _suggest_connector_move(obj, artboard) or _suggest_waypoint_clamp(obj, artboard)

    if code == "offscreen":
        x, y, w, h = obj.box
        # アートボード内へ収まる位置へクランプする。
        to_x = min(max(x, 0.0), max(artboard.width_px - w, 0.0))
        to_y = min(max(y, 0.0), max(artboard.height_px - h, 0.0))
        return {
            "tool": "move_objects",
            "arguments": {"items": [{"id": obj.id, "to": [round(to_x, 1), round(to_y, 1)]}]},
            "note": "アートボード内へ収まる位置に移動します",
        }
    if code == "clipped":
        x, y, w, h = finding.get("bbox", obj.box)
        if not finding.get("fits", True):
            # アートボードより大きいので、動かしても必ずどこかが切れる。
            # 位置だけ直す案を返すと、送り返しても同じ警告が出続けて往復が
            # 終わらない（収束しない修正案は嘘と同じ）。幾何が box の型だけ
            # 縮めて収める案を返し、それ以外は素直に案なしにする。
            if obj.type in _RESIZABLE_TYPES:
                scale = min(artboard.width_px / w, artboard.height_px / h)
                return {
                    "tool": "update_objects",
                    "arguments": {
                        "items": [
                            {
                                "id": obj.id,
                                "x": 0.0,
                                "y": 0.0,
                                "width": round(obj.box[2] * scale, 1),
                                "height": round(obj.box[3] * scale, 1),
                            }
                        ]
                    },
                    "note": "アートボードより大きいので、縦横比を保って収まる大きさに縮めます",
                }
            return None
        to_x = min(max(x, 0.0), artboard.width_px - w)
        to_y = min(max(y, 0.0), artboard.height_px - h)
        # bbox は回転後の外接矩形なので、移動量に直してから元の x/y に足す。
        return {
            "tool": "move_objects",
            "arguments": {
                "items": [{"id": obj.id, "dx": round(to_x - x, 1), "dy": round(to_y - y, 1)}]
            },
            "note": "アートボードに収まる位置へずらします",
        }
    if code == "degenerate":
        return {
            "tool": "update_objects",
            "arguments": {"items": [{"id": obj.id, "width": 120.0, "height": 80.0}]},
            "note": "幅・高さを正の値にします（値は目安なので図に合わせて変えてください）",
        }
    if code == "invisible":
        # 2026-09-25 訂正: 塗りではなく線を戻す（`diagnostics.check_invisible`
        # の docstring 参照）。開曲線に塗りを与えると塊になり（曲線は
        # `DEFAULT_SHAPE_FILL` の対象外というユーザー決定に反する）、画像の上の
        # 意図的な `fill=null` の枠を不透明な灰色で塗りつぶして下を隠して
        # しまう、という 2 つの実害があったため、rect/ellipse/curve のすべてで
        # 塗りは一切提案しない。既定値は `CurveObject`（唯一 stroke が非 None の
        # 既定を持つ塗り型）の dataclass 既定から取り、ハードコードを避ける。
        from app.model.objects import CurveObject

        curve_defaults = {f.name: f.default for f in dataclasses.fields(CurveObject)}
        item: dict[str, Any] = {"id": obj.id}
        # `is_stroked`（`app.graphics.strokes`）と同じ判定にする: 空文字も
        # None と同じ「線なし」。ここがずれると、`stroke=""` の壊れた/手編集の
        # project.json では何も補わない corrected_call を返してしまい、送り
        # 返しても `invisible` が消えない（収束しない修正案は嘘と同じ）。
        if not obj.stroke:
            item["stroke"] = curve_defaults["stroke"]
        if obj.stroke_width <= 0.0:
            item["stroke_width"] = curve_defaults["stroke_width"]
        return {
            "tool": "update_objects",
            "arguments": {"items": [item]},
            "note": (
                "塗りも線も無く不可視なので線を戻します"
                "（開曲線が塗りの塊になったり、下にある画像を塗りで隠したり"
                "しないよう、塗りは提案しません）"
            ),
        }
    if code == "overlap":
        side = _overlap_side(obj, _object(snapshot, finding.get("other_id")), snapshot)
        if side is None:
            return None
        return {
            "tool": "move_objects",
            "arguments": {
                "items": [
                    {
                        "id": obj.id,
                        "relative": {
                            "to": finding["other_id"],
                            "side": side,
                            "gap": _OVERLAP_GAP_PX,
                            "align": "center",
                        },
                    }
                ]
            },
            "note": (
                f"相手の{_OVERLAP_SIDES[side]}へずらします"
                "（side を変えれば別の方向にも寄せられます）"
            ),
        }
    if code == "occluded":
        return {
            "tool": "order_objects",
            "arguments": {"ids": [obj.id], "action": "front"},
            "note": "覆われている側を前面に出します",
        }
    if code == "text_overflow":
        if finding.get("kind") == "host_shape":
            # **ここを「自然サイズにリサイズ」にしてはいけない。** ラベルは既に
            # 自然サイズなことが多く、その場合 no-op になって同じ警告が永久に
            # 出続ける（実機デモで無限ループを踏んだ）。ラベル先に収まる大きさなら
            # 中央へ寄せ、収まらないならフォントを縮める — どちらも必ず状況が動く。
            host = _object(snapshot, finding.get("host_id"))
            if host is None:
                return None
            return _suggest_host_fix(obj, host, snapshot)
        if obj.text_natural_size is not None:
            w, h = obj.text_natural_size
            return {
                "tool": "update_objects",
                "arguments": {
                    "items": [{"id": obj.id, "width": round(w, 1), "height": round(h, 1)}]
                },
                "note": "文字がちょうど収まる寸法に広げます",
            }
        return {
            "tool": "update_objects",
            "arguments": {"items": [{"id": obj.id, "font_size": max(obj.font_size - 2.0, 1.0)}]},
            "note": "箱を変えずに収めるならフォントを小さくします",
        }
    if code == "low_contrast":
        background = finding["background"]
        color = legibility.readable_color(background)
        if obj.opacity < 1.0 and (
            legibility.contrast_ratio(
                legibility.blend_over(color, background, obj.opacity), background
            )
            < finding["required"]
        ):
            # 半透明だと、文字色をどれだけ振っても合成後の色が背景側へ沈んで
            # しまい、色の変更だけでは収束しない（`diagnostics._effective_background`
            # の二重合成 docstring 参照）。不透明度も 1.0 に戻し、そのときの
            # 背景（自前背景があればそれ、無ければ `background` がそのまま
            # 不透明時の下地と一致する）に対して読める色を選び直す。
            full_background = obj.background if obj.background is not None else background
            color = legibility.readable_color(full_background)
            return {
                "tool": "update_objects",
                "arguments": {"items": [{"id": obj.id, "color": color, "opacity": 1.0}]},
                "note": "半透明では文字色だけでは読みやすくならないため、不透明度も 1.0 に戻します",
            }
        return {
            "tool": "update_objects",
            "arguments": {"items": [{"id": obj.id, "color": color}]},
            "note": "背景に対してコントラストの取れる文字色にします",
        }
    if code == "small_text":
        font_size = _readable_font_size(obj.type, obj.font_size, snapshot)
        if font_size is None:
            return None
        return {
            "tool": "update_objects",
            "arguments": {"items": [{"id": obj.id, "font_size": font_size}]},
            "note": f"出力実寸で {diagnostics.MIN_EFFECTIVE_PT}pt になる font_size にします",
        }
    return None


def _overlap_side(
    obj: diagnostics.ObjectSnapshot,
    anchor: diagnostics.ObjectSnapshot | None,
    snapshot: diagnostics.DocumentSnapshot,
) -> str | None:
    """重なりを解くために `obj` を置く、`anchor` から見た側。

    紙に収まり、塗りのあるものへ新しく掛からず、枠線が入り込まない最初の側。そういう側が
    無ければ、枠線に掛からない限り below（残る衝突は次の critique に出る）。枠線に掛かると
    次の critique が言わないことがあるので None。
    """
    # グループの一員の案は `_group_move` に置き換わるので選ばない。
    if anchor is None or obj.group_id is not None or obj.locked:
        return "below"
    others = [o for o in snapshot.objects if o.id != obj.id and o.visible and o.areal]
    ax, ay, aw, ah = anchor.box
    _x, _y, w, h = obj.box
    cache: diagnostics.InkCache = {}
    below_crosses = False
    for side in _OVERLAP_SIDES:
        # `move_objects` の relative（align=center）と同じ置き方。
        if side in ("below", "above"):
            left = ax + (aw - w) / 2.0
            top = ay + ah + _OVERLAP_GAP_PX if side == "below" else ay - _OVERLAP_GAP_PX - h
        else:
            left = ax + aw + _OVERLAP_GAP_PX if side == "right_of" else ax - _OVERLAP_GAP_PX - w
            top = ay + (ah - h) / 2.0
        box = (left, top, w, h)
        moved = dataclasses.replace(obj, box=box)
        touched = [o for o in others if bx.obb_overlap(box, obj.rotation, o.box, o.rotation)]
        crosses = any(
            diagnostics.only_lines(o)
            and diagnostics.draws_lines(o)
            and diagnostics.outline_enters(o, moved, box, cache)
            for o in touched
        )
        below_crosses = below_crosses or (side == "below" and crosses)
        hits = any(
            not diagnostics.only_lines(o)
            and (o.id == anchor.id or not bx.obb_overlap(obj.box, obj.rotation, o.box, o.rotation))
            for o in touched
        )
        on_page = diagnostics.box_inside_artboard(
            bx.rotated_aabb(box, obj.rotation),
            snapshot.artboard.width_px,
            snapshot.artboard.height_px,
        )
        if on_page and not crosses and not hits:
            return side
    return None if below_crosses else "below"


def _suggest_connector_move(
    obj: diagnostics.ObjectSnapshot, artboard: diagnostics.ArtboardSnapshot
) -> dict[str, Any] | None:
    """コネクタのはみ出し: 移動して経路を解き直すと所見が消える場合だけ案を返す。

    経路は障害物の位置にも依存するので、端点を動かしても外へ出る区間が動かない
    ことがある。`move_objects` の `to` は端点の矩形が基準なので `dx`/`dy` で送る。
    """
    if obj.moved_route_box is None:
        return None
    x, y, w, h = obj.drawn_box
    dx = round(min(max(x, 0.0), max(artboard.width_px - w, 0.0)) - x, 1)
    dy = round(min(max(y, 0.0), max(artboard.height_px - h, 0.0)) - y, 1)
    moved = obj.moved_route_box(dx, dy)
    if not diagnostics.box_inside_artboard(moved, artboard.width_px, artboard.height_px):
        return None
    # 経由点つきは図形を避けないので、平行移動で新しく図形を通るなら案にしない。
    route = obj.waypoint_route
    if route is not None and route.crossed(route.moved(dx, dy)) - route.crossed(route.moved(0, 0)):
        return None
    return {
        "tool": "move_objects",
        "arguments": {"items": [{"id": obj.id, "dx": dx, "dy": dy}]},
        "note": "経路全体がアートボードに収まる位置へずらします",
    }


def _suggest_waypoint_clamp(
    obj: diagnostics.ObjectSnapshot, artboard: diagnostics.ArtboardSnapshot
) -> dict[str, Any] | None:
    """紙の外の経由点を内側へ寄せる案（接続ありでも出せる）。

    解き直して所見が消え、かつ元の経路が通っていなかった図形を新しく通らない場合だけ返す
    （コネクタの貫通は critique が言わないので、黙った破綻になる）。
    """
    route = obj.waypoint_route
    if route is None or not route.editable:
        return None
    width, height = artboard.width_px, artboard.height_px

    def clamp(value: float, extent: float) -> float:
        if 0.0 <= value <= extent:
            return value
        margin = min(_WAYPOINT_MARGIN_PX, extent / 2.0)
        return float(min(max(value, margin), extent - margin))

    old = [[x, y] for x, y in obj.waypoints]
    new = [[clamp(x, width), clamp(y, height)] for x, y in old]
    if new == old:
        return None
    points = route.solve(new)
    if not diagnostics.box_inside_artboard(_extent(points), width, height):
        return None
    if route.crossed(points) - route.crossed(route.solve(old)):
        return None
    return {
        "tool": "update_objects",
        "arguments": {"items": [{"id": obj.id, "waypoints": new}]},
        "note": "紙の外にある経由点をアートボードの内側へ寄せます",
    }


_ALIGN_FACTOR = {"left": 0.0, "center": 0.5, "right": 1.0}
_VALIGN_FACTOR = {"top": 0.0, "middle": 0.5, "bottom": 1.0}


def _fits_host(
    probe: diagnostics.ObjectSnapshot,
    host: diagnostics.ObjectSnapshot,
    artboard: diagnostics.ArtboardSnapshot,
    inset: float = 0.0,
) -> bool:
    """修正後の姿 `probe` が所見を消し、はみ出しの所見も作らないか（検出と同じ述語）。"""
    shrunk = dataclasses.replace(host, box=bx.inflate(host.box, -inset))
    return diagnostics.inside_host(probe, shrunk) and diagnostics.box_inside_artboard(
        bx.rotated_aabb(probe.box, probe.rotation), artboard.width_px, artboard.height_px
    )


def _centered_probe(
    obj: diagnostics.ObjectSnapshot,
    host: diagnostics.ObjectSnapshot,
    block: tuple[float, float],
    pad: tuple[float, float],
) -> diagnostics.ObjectSnapshot:
    """文字の寸法 `block` ＋余白 `pad` の箱を、ラベル先の中央に置いた姿。

    判定が文字の矩形（`obj.text_block`）なら、align / valign で寄る分を打ち消して文字の
    中心を合わせる。箱で判定するものは箱の中心を合わせる。
    """
    new_w = math.ceil((block[0] + pad[0]) * 10.0) / 10.0
    new_h = math.ceil((block[1] + pad[1]) * 10.0) / 10.0
    ax = _ALIGN_FACTOR.get(obj.align, 0.0)
    ay = _VALIGN_FACTOR.get(obj.valign, 0.0)
    judged_by_text = host.type == "ellipse" and obj.text_block is not None
    offset = (
        ((new_w - block[0]) * (ax - 0.5), (new_h - block[1]) * (ay - 0.5))
        if judged_by_text
        else (0.0, 0.0)
    )
    ox, oy = bx.rotate_point(offset, (0.0, 0.0), obj.rotation)
    cx, cy = bx.box_center(bx.normalized(host.box))
    x = round(cx - ox - new_w / 2.0, 1)
    y = round(cy - oy - new_h / 2.0, 1)
    text_block = None
    if obj.text_block is not None:
        text_block = (x + (new_w - block[0]) * ax, y + (new_h - block[1]) * ay, *block)
    return dataclasses.replace(obj, box=(x, y, new_w, new_h), text_block=text_block)


def _suggest_host_fix(
    obj: diagnostics.ObjectSnapshot,
    host: diagnostics.ObjectSnapshot,
    snapshot: diagnostics.DocumentSnapshot,
) -> dict[str, Any] | None:
    """ラベル先（楕円・矩形）からはみ出した文字の修正案。直せなければ None。

    順に、(1) 箱が入るなら中央へ移す、(2) 箱を文字の寸法まで縮めて中央に置く（text のみ。
    font_size は変えない）、(3) font_size と箱を縮める（余白を持たせて見つからなければ、
    余白を詰めて同じ大きさを試し直す）。楕円の背景なしの text は判定が
    文字の矩形なので (1) を使わない（箱を動かすと、見えない箱が楕円の外へずれる）。
    """
    if host.type == "grid":
        return None  # 文字はセルの上に置くので、grid の中央へ寄せる案は誤り
    artboard = snapshot.artboard
    center = bx.box_center(bx.normalized(host.box))
    if host.type != "ellipse" or obj.text_block is None:
        x, y, w, h = bx.normalized(obj.box)
        current = bx.box_center((x, y, w, h))
        dx, dy = round(center[0] - current[0], 1), round(center[1] - current[1], 1)
        moved = dataclasses.replace(obj, box=(x + dx, y + dy, w, h), text_block=None)
        if _fits_host(moved, host, artboard):
            return {
                "tool": "move_objects",
                "arguments": {"items": [{"id": obj.id, "dx": dx, "dy": dy}]},
                "note": "文字をラベル先の中央へ移します",
            }

    def update(probe: diagnostics.ObjectSnapshot, note: str, **extra: float) -> dict[str, Any]:
        x, y, w, h = (round(v, 1) for v in probe.box)
        item = {"id": obj.id, "x": x, "y": y, "width": w, "height": h, **extra}
        return {"tool": "update_objects", "arguments": {"items": [item]}, "note": note}

    _x, _y, block_w, block_h = bx.normalized(obj.box if obj.text_rect is None else obj.text_rect)
    if obj.type == "text":
        # 幅の +1 は `default_text_size` と同じ、折り返しの丸め誤差の余裕。
        probe = _centered_probe(obj, host, (block_w, block_h), (1.0, 0.0))
        if _fits_host(probe, host, artboard):
            return update(probe, "箱を文字の大きさに合わせて、ラベル先の中央に置きます")

    # (3) 文字の矩形がはみ出している倍率から、縮める大きさの出発点を決める。
    reach_of = bx.ellipse_reach if host.type == "ellipse" else bx.box_reach
    probe = _centered_probe(obj, host, (block_w, block_h), (0.0, 0.0))
    # 縮めた後の採寸の誤差を吸収するため、1px 内側に収める。
    reach = reach_of(
        diagnostics.drawn_text_corners(probe), bx.inflate(host.box, -1.0), host.rotation
    )
    if reach <= 0.0 or obj.font_size <= 0.0:
        return None
    # これより縮めると small_text になり、大きくする案と小さくする案で往復する。
    smallest = diagnostics.smallest_readable_px(artboard) or 1
    # text は幅の余裕を広めにとる（足りないと余計に折り返す）。math は箱に合わせて描く。
    pad = (1.0 if obj.type == "math" else 3.0, 2.0)
    if obj.type == "math":
        size = math.floor(obj.font_size * min(1.0 / reach, 1.0) * 10.0) / 10.0
        sizes = []
        while size >= smallest:
            sizes.append((size, size / obj.font_size))
            size = math.floor(size * 0.98 * 10.0) / 10.0
    else:
        # 文字の px は整数なので、px の比で箱も縮める（折り返しを変えない）。
        px = legibility.text_font_px(obj.font_size, snapshot.font_dpi)
        sizes = [
            (legibility.font_size_for_px(new_px, snapshot.font_dpi), new_px / px)
            for new_px in range(min(math.floor(px / reach), px), smallest - 1, -1)
        ]
    # 下限の大きさの近くでは余白のせいで落ちるので、全滅したら余白を詰めて試し直す。
    for (pad_w, pad_h), inset in ((pad, 1.0), ((1.0, 0.0), 0.0)):
        for font_size, scale in sizes:
            block = (block_w * scale, block_h * scale)
            probe = _centered_probe(obj, host, block, (pad_w, pad_h))
            if _fits_host(probe, host, artboard, inset=inset):
                return update(
                    probe,
                    "ラベル先に入らないので、箱とフォントを縮めて中央に収めます",
                    font_size=max(font_size, 1.0),
                )
    return None


def _readable_font_size(
    type_name: str, current: float, snapshot: diagnostics.DocumentSnapshot
) -> float | None:
    """出力実寸で下限の pt 以上になる font_size。換算できなければ None。"""
    artboard = snapshot.artboard
    if type_name != "math":
        px = diagnostics.smallest_readable_px(artboard)
        if px is None:
            return None
        return max(legibility.font_size_for_px(px, snapshot.font_dpi), current)
    target_px = legibility.point_size_to_px(
        diagnostics.MIN_EFFECTIVE_PT, artboard.width_px, artboard.width_mm
    )
    if target_px <= 0.0:
        return None
    # 切り上げる。丸めで下振れすると、修正案を送っても同じ警告がもう一度出る
    # （エージェントが往復し続ける最悪の失敗モード）。
    return math.ceil(max(target_px, current) * 10.0) / 10.0


def _label_scale(obj: diagnostics.ObjectSnapshot, font_size: float, dpi: float) -> float:
    """ラベルの font_size を変えたときの、描かれる文字の拡大率（px は整数に丸まる）。"""
    return legibility.text_font_px(font_size, dpi) / legibility.text_font_px(
        obj.label_font_size, dpi
    )


def _suggest_label_fix(
    finding: dict[str, Any], obj: diagnostics.ObjectSnapshot, planner: _LabelPlanner
) -> dict[str, Any] | None:
    """線のラベルの所見に対する修正案。"""
    code = finding.get("code")
    if "other_part" in finding:
        # 他の線・他のラベルへの重なりは、どれにも掛からない位置でしか直らない。
        fix = planner.move(obj, max_tier=0)
        if fix is None and finding["other_part"] == "label":
            # 奥のラベルに置き場が無ければ、手前のラベルを動かして直す。
            front = _object(planner.snapshot, finding["other_id"])
            fix = None if front is None else planner.move(front, max_tier=0)
            if fix is not None:
                why = "はロックされている" if obj.locked else "には置き場が無い"
                fix[
                    "note"
                ] += f"（{obj.id} のラベル{why}ので、手前の {front.id} のラベルを動かします）"
        return fix
    if code in ("offscreen", "clipped", "occluded", "overlap"):
        # 図形への重なりは、図形を欠かない位置が無ければ直らないので案を出さない。
        return planner.move(obj, max_tier=1 if code == "overlap" else 2)
    if code == "small_text":
        font_size = _readable_font_size(obj.type, obj.label_font_size, planner.snapshot)
        if font_size is None:
            return None
        item: dict[str, Any] = {"id": obj.id, "label_font_size": font_size}
        note = f"出力実寸で {diagnostics.MIN_EFFECTIVE_PT}pt になる label_font_size にします"
        scale = _label_scale(obj, font_size, planner.snapshot.font_dpi)
        # 置き場の無い文字の拡大は、図形や線を潰すので案にしない。
        if not planner.enlarge(obj, scale):
            return None
        # 大きくした箱がその場で何かに掛かるなら、同じ呼び出しで移し先も直す。
        placement = planner.moved_to(obj)
        if placement is not None:
            _tier, position, offset = placement
            item["label_position"] = position
            item["label_offset"] = list(offset)
            note += "（大きくした箱に合わせて位置も直します）"
    elif code == "low_contrast" and obj.label_background is not None:
        item = {"id": obj.id, "label_color": legibility.readable_color(obj.label_background)}
        note = "ラベルの背景に対してコントラストの取れる文字色にします"
    else:
        return None
    return {"tool": "update_objects", "arguments": {"items": [item]}, "note": note}


def _label_candidates(
    obj: diagnostics.ObjectSnapshot,
    size: tuple[float, float],
    artboard: diagnostics.ArtboardSnapshot,
    obstacles: list[diagnostics.Box],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """ラベルの移し先の候補。いまの位置と線に近い順の `(position, offset, 中心)`。

    線の上、線の上下左右に箱の半分＋線幅の半分＋余白だけ離した位置、近くの図形の
    上下左右へ抜けた位置を作り、アートボードの内側へ寄せる。返す値は丸め済み
    （送る値そのもので判定するため）。
    """
    assert obj.label_box is not None
    x, y, w, h = obj.label_box
    current = (x + w / 2.0, y + h / 2.0)
    w, h = size
    margin = max(obj.arrow_size / 2.0, 4.0) + _LABEL_CLEARANCE_PX
    off_x = w / 2.0 + obj.line_width / 2.0 + margin
    off_y = h / 2.0 + obj.line_width / 2.0 + margin
    gap = _LABEL_CLEARANCE_PX + 1.0
    inset = np.array([w / 2.0 + _LABEL_CLEARANCE_PX, h / 2.0 + _LABEL_CLEARANCE_PX])

    def distance(box: diagnostics.Box) -> float:
        bx_, by_, bw, bh = box
        return math.hypot(
            max(bx_ - current[0], 0.0, current[0] - bx_ - bw),
            max(by_ - current[1], 0.0, current[1] - by_ - bh),
        )

    neighbors = np.array(
        sorted(obstacles, key=distance)[:_LABEL_MAX_NEIGHBORS], dtype=float
    ).reshape(-1, 4)
    nearest_t, _offset = project_onto_polyline(obj.label_points, current)
    ts = np.round([nearest_t] + [i / 20.0 for i in range(21)], 4)
    anchors = np.array([label_anchor(obj.label_points, float(t), (0.0, 0.0)) for t in ts])
    ax, ay = anchors[:, :1], anchors[:, 1:]
    nx, ny, nw, nh = neighbors.T
    n = len(neighbors)
    base_x = np.hstack([np.full_like(ax, current[0]), ax, ax, ax, ax - off_x, ax + off_x])  # (T, 6)
    base_y = np.hstack([np.full_like(ay, current[1]), ay, ay - off_y, ay + off_y, ay, ay])
    near_x = np.stack(
        [
            np.repeat(ax, n, axis=1),
            np.repeat(ax, n, axis=1),
            np.tile(nx - w / 2.0 - gap, (len(ts), 1)),
            np.tile(nx + nw + w / 2.0 + gap, (len(ts), 1)),
        ],
        axis=2,
    ).reshape(len(ts), -1)
    near_y = np.stack(
        [
            np.tile(ny - h / 2.0 - gap, (len(ts), 1)),
            np.tile(ny + nh + h / 2.0 + gap, (len(ts), 1)),
            np.repeat(ay, n, axis=1),
            np.repeat(ay, n, axis=1),
        ],
        axis=2,
    ).reshape(len(ts), -1)
    centers = np.stack([np.hstack([base_x, near_x]), np.hstack([base_y, near_y])], axis=2)
    per_t = centers.shape[1]
    centers = centers.reshape(-1, 2)
    limit = np.array([artboard.width_px, artboard.height_px]) - inset
    centers = np.minimum(np.maximum(centers, inset), limit)
    positions = np.repeat(ts, per_t)
    anchor = np.repeat(anchors, per_t, axis=0)
    offsets = centers - anchor
    score = np.hypot(*(centers - np.array(current)).T) + np.hypot(*offsets.T)
    order = np.argsort(score, kind="stable")
    offsets = np.round(offsets[order], 1) + 0.0
    return positions[order], offsets, anchor[order] + offsets


def _filled_curve(obj: diagnostics.ObjectSnapshot) -> bool:
    """塗りが見える曲線か（下や上に置いた文字が読みにくくなる）。"""
    return obj.type == "curve" and obj.visible and obj.opacity > 0.0 and not is_unfilled(obj)


def _within(
    items: np.ndarray, low: np.ndarray, high: np.ndarray, lo: np.ndarray, hi: np.ndarray
) -> np.ndarray:
    """範囲 [lo, hi] に掛かる行だけを返す。"""
    return items[np.all(high >= lo, axis=1) & np.all(low <= hi, axis=1)]


def _unclashed(
    boxes: np.ndarray,
    indices: np.ndarray,
    labels: np.ndarray,
    segments: np.ndarray,
    half: np.ndarray,
) -> np.ndarray:
    """`indices` のうち、その箱 `boxes` が他のラベルにも線分にも掛からないもの。"""
    clash = np.any(diagnostics.boxes_overlap(boxes, labels)[0], axis=1)
    if len(segments):
        clash |= diagnostics.segments_cross(boxes, segments, half)
    return indices[~clash]


class _LabelPlanner:
    """ラベルの移し先を決める。1 回の `with_suggestions` の間だけ生きる。

    - 文字を大きくするかはラベルごとに 1 回だけ決め、そのラベルの全ての案を同じ
      寸法で作る。大きくした後の箱は、他のラベルの探索より先に障害物にする。
    - 同じラベルは 1 回だけ探索する（所見が何件あっても同じ案になる）。
    - 先に決めた移し先は、後のラベルの障害物に加える。
    - 他の線やラベルを避ける探索の総量は `_LABEL_SEARCH_BUDGET` まで。残りを
      まだ探索していないラベルで等分するので、先頭のラベルが使い切ることはない。
    """

    def __init__(self, snapshot: diagnostics.DocumentSnapshot) -> None:
        self.snapshot = snapshot
        # この呼び出しで全員を動かす案を付けたグループと、その移動量。
        self.moved_groups: dict[int, tuple[float, float]] = {}
        self.budget = _LABEL_SEARCH_BUDGET
        self._found: dict[int, tuple[int, float, tuple[float, float]] | None] = {}
        #: id -> 文字を大きくするか。
        self._decided: dict[int, bool] = {}
        #: 大きくするラベルのうち、移すものの移し先。
        self._moves: dict[int, tuple[int, float, tuple[float, float]]] = {}
        self._sizes: dict[int, tuple[float, float]] = {}
        #: 大きくした後の寸法の下限。線からの距離はこちらで測る。
        self._min_sizes: dict[int, tuple[float, float]] = {}
        self._placed: dict[int, diagnostics.Box] = {}
        # 塗りつきの曲線は所見の対象外だが、線より手前のものはラベルの移し先で図形と同じに避ける。
        obstacles = [
            o for o in snapshot.objects if diagnostics.label_obstacle(o) or _filled_curve(o)
        ]
        self._shape_objects = {o.id: o for o in obstacles}
        self._shapes = [(o.id, bx.rotated_aabb(o.box, o.rotation)) for o in obstacles]
        self._labels = [(o.id, o.label_box) for o in diagnostics.labeled_objects(snapshot.objects)]
        self._segments, self._half, self._owners = diagnostics.line_segments(snapshot.objects)
        self._unsearched = len(self._labels)

    def reserve(self, obj: diagnostics.ObjectSnapshot, scale: float) -> None:
        """`obj` のラベルを `scale` 倍にした箱（寸法は比率の見積り）を、その場に置く。

        大きくする全ラベルを登録してから `enlarge` で 1 個ずつ決めること。
        """
        if obj.label_box is None or obj.id in self._sizes or scale <= 1.0 or obj.locked:
            return
        from app.export.line_label import LABEL_PAD_X, LABEL_PAD_Y

        _x, _y, w, h = obj.label_box
        self._sizes[obj.id] = (math.ceil(w * scale) + 1.0, math.ceil(h * scale) + 1.0)
        # 余白は文字と一緒に大きくならない。採寸の丸め（幅 2px・高さ 1px）も引く。
        self._min_sizes[obj.id] = (
            (w - 2.0 * LABEL_PAD_X - 2.0) * scale + 2.0 * LABEL_PAD_X,
            (h - 2.0 * LABEL_PAD_Y - 1.0) * scale + 2.0 * LABEL_PAD_Y,
        )
        self._placed[obj.id] = self._box_in_place(obj)

    def enlarge(self, obj: diagnostics.ObjectSnapshot, scale: float) -> bool:
        """`obj` のラベルを `scale` 倍にするか。

        その場で何にも掛からないか、大きくした寸法で段 0（`place` を参照）の移し先が
        あるときだけ大きくする。大きくしないラベルは、以後いまの寸法で扱う。
        """
        if obj.locked:
            return False
        if obj.id not in self._decided:
            self.reserve(obj, scale)
            self._decided[obj.id] = obj.id not in self._sizes or self._decide(obj)
        return self._decided[obj.id]

    def _decide(self, obj: diagnostics.ObjectSnapshot) -> bool:
        if self._clean_in_place(obj):
            return True
        placement = self.place(obj)
        if placement is not None and placement[0] == 0:
            self._moves[obj.id] = placement
            return True
        del self._sizes[obj.id]
        del self._min_sizes[obj.id]
        self._placed.pop(obj.id, None)
        self._found.pop(obj.id, None)
        # いまの寸法での探索が改めて要るので、持ち分の割り当てを 1 回分戻す。
        self._unsearched += 1
        return False

    def moved_to(
        self, obj: diagnostics.ObjectSnapshot
    ) -> tuple[int, float, tuple[float, float]] | None:
        """文字を大きくするラベルの移し先。その場でよければ None。"""
        return self._moves.get(obj.id)

    def _size(self, obj: diagnostics.ObjectSnapshot) -> tuple[float, float]:
        assert obj.label_box is not None
        return self._sizes.get(obj.id, (obj.label_box[2], obj.label_box[3]))

    def _label_boxes(self, obj: diagnostics.ObjectSnapshot) -> np.ndarray:
        """`obj` 以外のラベルの箱 (N,4)。いまの箱と、決めた移し先（拡大後の箱）。"""
        return diagnostics.box_corners(
            [b for oid, b in self._labels if oid != obj.id]
            + [b for oid, b in self._placed.items() if oid != obj.id]
        )

    def _clashes(self, obj: diagnostics.ObjectSnapshot, box: diagnostics.Box) -> bool:
        """`box` が、他のラベル（先に決めた移し先を含む）か他の線に掛かるか。"""
        labels = self._label_boxes(obj)
        keep = self._owners != obj.id
        one = diagnostics.box_corners([box])
        free = _unclashed(one, np.array([0]), labels, self._segments[keep], self._half[keep])
        return len(free) == 0

    def _box_in_place(self, obj: diagnostics.ObjectSnapshot) -> diagnostics.Box:
        """いまの中心のまま、（大きくした後の）寸法にした箱。"""
        assert obj.label_box is not None
        x, y, w, h = obj.label_box
        new_w, new_h = self._size(obj)
        return (x + (w - new_w) / 2.0, y + (h - new_h) / 2.0, new_w, new_h)

    def _sittable(
        self, obj: diagnostics.ObjectSnapshot
    ) -> tuple[list[diagnostics.Box], np.ndarray, np.ndarray]:
        """`obj` 以外の図形の外接矩形、その (M,4)、内側へ移してよいか (M,)。"""
        others = [(oid, box) for oid, box in self._shapes if oid != obj.id]
        # 線より奥の曲線は文字を隠さず、所見の対象でもない。
        others = [
            (oid, box)
            for oid, box in others
            if self._shape_objects[oid].type != "curve"
            or self._shape_objects[oid].z_index > obj.z_index
        ]
        boxes = [box for _oid, box in others]
        corners = diagnostics.box_corners(boxes)
        objects = [self._shape_objects[oid] for oid, _box in others]
        return boxes, corners, diagnostics.shapes_a_label_may_sit_in(obj, objects, corners)

    def _clean_in_place(self, obj: diagnostics.ObjectSnapshot) -> bool:
        """いまの位置のまま、段 0 の条件を満たすか（大きくした後の寸法で調べる）。"""
        box = self._box_in_place(obj)
        artboard = self.snapshot.artboard
        tol = diagnostics.CLIP_TOLERANCE_PX
        _boxes, corners, sittable = self._sittable(obj)
        overlap, contained = diagnostics.boxes_overlap(diagnostics.box_corners([box]), corners)
        return (
            box[0] >= -tol
            and box[1] >= -tol
            and box[0] + box[2] <= artboard.width_px + tol
            and box[1] + box[3] <= artboard.height_px + tol
            and not diagnostics.label_hides_line(obj, box)
            and not np.any(overlap & ~(contained & sittable))
            and not self._clashes(obj, box)
        )

    def move(self, obj: diagnostics.ObjectSnapshot, *, max_tier: int) -> dict[str, Any] | None:
        """はみ出し・線隠し・重なりを解消する `label_position` / `label_offset`。

        段が `max_tier`（`place` を参照）以下の位置が無ければ None。
        """

        def usable(placement: tuple[int, float, tuple[float, float]] | None) -> bool:
            return placement is not None and placement[0] <= max_tier

        if obj.locked:
            return None
        placement = self.place(obj)
        if placement is None or not usable(placement):
            return None
        tier, position, offset = placement
        note = "ラベルをアートボードに収まり、線を隠さない位置へ移します"
        if tier == 1:
            note = "ラベルをアートボードに収まり、線を隠さず、図形を欠かない位置へ移します"
        elif tier == 0:
            note = (
                "ラベルをアートボードに収まり、線を隠さず、図形を欠かず、"
                "他の線やラベルに掛からない位置へ移します"
            )
        item = {"id": obj.id, "label_position": position, "label_offset": list(offset)}
        return {"tool": "update_objects", "arguments": {"items": [item]}, "note": note}

    def place(
        self, obj: diagnostics.ObjectSnapshot
    ) -> tuple[int, float, tuple[float, float]] | None:
        """`(段, position, offset)`。段が小さいほど良い。どれも満たせなければ None。

        全ての段で (a) アートボードに収まる、(b) 自分の線を隠さない。段 1 はさらに
        (c) 図形を部分的に欠かない。段 0 はさらに、他の線と他のラベルに掛からない。
        段 1・2 は、いまの箱が掛かっていない線・ラベル・図形に新しく掛けない。
        """
        if obj.label_box is None or not obj.label_points:
            return None
        if obj.id not in self._found:
            self._found[obj.id] = self._search(obj)
        return self._found[obj.id]

    def _search(
        self, obj: diagnostics.ObjectSnapshot
    ) -> tuple[int, float, tuple[float, float]] | None:
        # 全ラベルを 1 回ずつ探索した後の追加の探索は、図形と線隠しだけを見る。
        share = max(self.budget, 0) // self._unsearched if self._unsearched > 0 else 0
        self._unsearched -= 1
        assert obj.label_box is not None
        w, h = self._size(obj)
        artboard = self.snapshot.artboard
        shapes, shape_array, sittable = self._sittable(obj)
        here = diagnostics.box_corners([self._box_in_place(obj)])
        positions, offsets, centers = _label_candidates(obj, (w, h), artboard, shapes)
        # どの段でも、自分の線から離れすぎる位置は使わない。
        # 大きくする文字は寸法が見積りなので、下限の寸法で測る（実物が上限より離れない）。
        min_w, min_h = self._min_sizes.get(obj.id, (w, h))
        half_size = np.array([min_w / 2.0, min_h / 2.0])
        distance = diagnostics.distance_to_path(
            np.hstack([centers - half_size, centers + half_size]), obj.label_points
        )
        close = distance <= max(_LABEL_MAX_DISTANCE_PX, min_h)
        if not np.any(close):
            return None
        positions, offsets, centers = positions[close], offsets[close], centers[close]
        pads = (_LABEL_CLEARANCE_PX, _LABEL_MIN_CLEARANCE_PX)
        tol = diagnostics.CLIP_TOLERANCE_PX
        limit = np.array([artboard.width_px, artboard.height_px]) + tol
        reach = np.array([w / 2.0 + pads[0], h / 2.0 + pads[0]])

        def boxes_at(indices: np.ndarray, pad: float) -> np.ndarray:
            extent = np.array([w / 2.0 + pad, h / 2.0 + pad])
            return np.hstack([centers[indices] - extent, centers[indices] + extent])

        def first_visible(indices: np.ndarray, pad: float) -> int | None:
            """`indices`（近い順）のうち、自分の線を隠さない最初の候補。"""
            for i in indices:
                cx, cy = centers[i]
                box = (cx - w / 2.0 - pad, cy - h / 2.0 - pad, w + 2.0 * pad, h + 2.0 * pad)
                if not diagnostics.label_hides_line(obj, tuple(float(v) for v in box)):
                    return int(i)
            return None

        # (a) アートボードに収まる候補と、そのうち (c) 図形を欠かない候補（全候補を見る）。
        everything = np.arange(len(positions))
        lo, hi = centers.min(axis=0) - reach, centers.max(axis=0) + reach
        near = np.all(shape_array[:, 2:] >= lo, axis=1) & np.all(shape_array[:, :2] <= hi, axis=1)
        shape_array, sittable = shape_array[near], sittable[near]
        # いまの箱が部分的には掛かっていない図形。段 1・2 で新しく掛けない。
        overlap, contained = diagnostics.boxes_overlap(here, shape_array)
        untouched = ~(overlap & ~contained)[0]
        inside: list[np.ndarray] = []
        uncut: list[np.ndarray] = []
        for pad in pads:
            boxes = boxes_at(everything, pad)
            fits = np.all(boxes[:, :2] >= -tol, axis=1) & np.all(boxes[:, 2:] <= limit, axis=1)
            overlap, contained = diagnostics.boxes_overlap(boxes, shape_array)
            cut = overlap & ~(contained & sittable)
            # 内側へ移せない図形の中へは、掛かっていた図形でも丸ごと入れない（隠れて黙る）。
            worse = (cut & untouched) | (contained & ~sittable)
            inside.append(np.flatnonzero(fits & ~np.any(worse, axis=1)))
            uncut.append(np.flatnonzero(fits & ~np.any(cut, axis=1)))

        # 段 0 は背景の無いラベルも図形を避ける（移した先で文字が図形に掛かっても、
        # 不透明でないラベルの図形への重なりは所見にならないため）。
        found = self._search_unobstructed(obj, uncut, boxes_at, first_visible, share)
        if found is not None:
            return self._choose(obj, (w, h), positions, offsets, 0, found)
        obstacles = self._new_clash_obstacles(obj, here)
        for tier, group in ((1, uncut), (2, inside)):
            for pad, indices in zip(pads, group, strict=True):
                index = self._first_unclashed(indices, pad, boxes_at, first_visible, obstacles)
                if index is not None:
                    return self._choose(obj, (w, h), positions, offsets, tier, index)
        return None

    def _new_clash_obstacles(
        self, obj: diagnostics.ObjectSnapshot, here: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """段 1・2 で掛けてはいけないラベルの箱 (N,4)・線分・線幅の半分。

        いまの箱 `here` が掛かっていない他のラベルと他の線（新しい所見を作らないため）と、
        先に決めた移し先（重ねると同時に送るそのラベル向けの案が打ち消される）。
        """
        labels = diagnostics.box_corners([b for oid, b in self._labels if oid != obj.id])
        labels = labels[~diagnostics.boxes_overlap(here, labels)[0][0]]
        moved = diagnostics.box_corners([b for oid, b in self._placed.items() if oid != obj.id])
        keep = self._owners != obj.id
        segments, half = self._segments[keep], self._half[keep]
        if len(segments):
            free = diagnostics.segments_inside(here, segments, half)[0][0] <= 0.0
            segments, half = segments[free], half[free]
        return np.vstack([labels, moved]), segments, half

    def _first_unclashed(
        self,
        indices: np.ndarray,
        pad: float,
        boxes_at: Callable[[np.ndarray, float], np.ndarray],
        first_visible: Callable[[np.ndarray, float], int | None],
        obstacles: tuple[np.ndarray, np.ndarray, np.ndarray],
    ) -> int | None:
        """`indices`（近い順）のうち、`obstacles` に掛からず線を隠さない最初の候補。"""
        labels, segments, half = obstacles
        low = np.minimum(segments[:, :2], segments[:, 2:]) - half[:, None]
        high = np.maximum(segments[:, :2], segments[:, 2:]) + half[:, None]
        begin, size = 0, _LABEL_FIRST_CHUNK
        while begin < len(indices):
            chunk = indices[begin : begin + size]
            boxes = boxes_at(chunk, pad)
            lo, hi = boxes[:, :2].min(axis=0), boxes[:, 2:].max(axis=0)
            near = np.all(high >= lo, axis=1) & np.all(low <= hi, axis=1)
            near_labels = _within(labels, labels[:, :2], labels[:, 2:], lo, hi)
            free = _unclashed(boxes, chunk, near_labels, segments[near], half[near])
            index = first_visible(free, pad)
            if index is not None:
                return index
            begin += size
            size = min(size * 4, _LABEL_MAX_CHUNK)
        return None

    def _search_unobstructed(
        self,
        obj: diagnostics.ObjectSnapshot,
        clear: list[np.ndarray],
        boxes_at: Callable[[np.ndarray, float], np.ndarray],
        first_visible: Callable[[np.ndarray, float], int | None],
        share: int,
    ) -> int | None:
        """図形を欠かない候補のうち、他の線やラベルにも掛からないものの番号。

        余白ありを優先する。持ち分 `share` を使い切ったら打ち切る。
        """
        label_array = self._label_boxes(obj)
        keep = self._owners != obj.id
        segments, half = self._segments[keep], self._half[keep]
        low = np.minimum(segments[:, :2], segments[:, 2:]) - half[:, None]
        high = np.maximum(segments[:, :2], segments[:, 2:]) + half[:, None]

        candidates = clear[1]  # 最小の余裕で欠かない候補（余白ありの候補を含む）
        fallback: int | None = None
        spent, begin, size = 0, 0, _LABEL_FIRST_CHUNK
        while begin < len(candidates) and spent < share:
            chunk = candidates[begin : begin + size]
            # このまとまりの候補が届く範囲の障害物だけに絞る。
            boxes = boxes_at(chunk, _LABEL_CLEARANCE_PX)
            lo, hi = boxes[:, :2].min(axis=0), boxes[:, 2:].max(axis=0)
            near_labels = _within(label_array, label_array[:, :2], label_array[:, 2:], lo, hi)
            near = np.all(high >= lo, axis=1) & np.all(low <= hi, axis=1)
            near_segments, near_half = segments[near], half[near]

            obstacles = (near_labels, near_segments, near_half)
            loose = _unclashed(boxes_at(chunk, _LABEL_MIN_CLEARANCE_PX), chunk, *obstacles)
            roomy = loose[np.isin(loose, clear[0])]
            padded = _unclashed(boxes_at(roomy, _LABEL_CLEARANCE_PX), roomy, *obstacles)
            index = first_visible(padded, _LABEL_CLEARANCE_PX)
            if index is not None:
                self.budget -= spent
                return index
            if fallback is None:
                fallback = first_visible(loose, _LABEL_MIN_CLEARANCE_PX)
            spent += len(chunk) * (8 + len(near_labels) + 4 * len(near_segments))
            begin += size
            size = min(size * 4, _LABEL_MAX_CHUNK)
        self.budget -= spent
        return fallback

    def _choose(
        self,
        obj: diagnostics.ObjectSnapshot,
        size: tuple[float, float],
        positions: np.ndarray,
        offsets: np.ndarray,
        tier: int,
        index: int,
    ) -> tuple[int, float, tuple[float, float]]:
        position = float(positions[index])
        offset = (float(offsets[index, 0]), float(offsets[index, 1]))
        cx, cy = label_anchor(obj.label_points, position, offset)
        w, h = size
        self._placed[obj.id] = (cx - w / 2.0, cy - h / 2.0, w, h)
        return tier, position, offset


def with_suggestions(
    findings: list[dict[str, Any]], snapshot: diagnostics.DocumentSnapshot
) -> list[dict[str, Any]]:
    """直し方がある所見に `corrected_call` を添えて返す（元の所見は書き換えない）。

    ラベルの所見は、自分の線の近く（64px か箱の高さ以内）に、その所見を消せる位置
    （線・ラベルとの重なりと small_text は、何にも掛からない位置）が無ければ案を付けない。
    手前に塗りのある図形や画像が重なっている範囲へは移さない
    （そこにあるラベルにも案が付かないことがある）。
    文字を大きくする案は、置き場があるときだけ付ける。
    ラベル同士の重なり（`other_part='label'`）の案は、奥のラベルに置き場が無ければ
    手前（`other_id`）のラベルを動かす。
    """
    planner = _LabelPlanner(snapshot)
    # 文字を大きくするかを先に決める（移動の案も同じ寸法で作る）。大きくする箱は
    # 全部を置いてから 1 個ずつ判定する。
    enlarging: list[tuple[diagnostics.ObjectSnapshot, float]] = []
    for finding in findings:
        if finding.get("part") != "label" or finding.get("code") != "small_text":
            continue
        obj = _object(snapshot, finding.get("id"))
        if obj is None or obj.label_font_size <= 0.0:
            continue
        font_size = _readable_font_size(obj.type, obj.label_font_size, snapshot)
        if font_size is not None:
            enlarging.append((obj, _label_scale(obj, font_size, snapshot.font_dpi)))
    for obj, scale in enlarging:
        planner.reserve(obj, scale)
    for obj, scale in enlarging:
        planner.enlarge(obj, scale)
    enriched: list[dict[str, Any]] = []
    for finding in findings:
        corrected, why = _fix(finding, snapshot, planner)
        extra: dict[str, Any] = {} if corrected is None else {"corrected_call": corrected}
        hints = [h for h in (why, _group_hint(finding, snapshot)) if h]
        if hints:
            extra["hint"] = "。".join(hints)
        enriched.append({**finding, **extra} if extra else finding)
    return enriched


def _group_hint(finding: dict[str, Any], snapshot: diagnostics.DocumentSnapshot) -> str | None:
    """図形同士の重なりに、意図したものならグループにする手を添える。

    文字が絡むものは除く（文字の重なりを黙らせる手を勧めない）。別々の 2 グループは
    まとめない。片方がグループなら、相手を割らないよう ids に全員を入れるが、その中の
    文字がもう一方に重なるときは出さない。
    """
    if finding.get("code") != "overlap" or "part" in finding:
        return None
    pair = [_object(snapshot, finding.get(key)) for key in ("id", "other_id")]
    if any(o is None or o.type in _TEXTUAL_TYPES for o in pair):
        return None
    groups = {o.group_id for o in pair if o.group_id is not None}
    if len(groups) > 1:
        return None
    ids = {o.id for o in pair}
    members = [o for o in snapshot.objects if o.id in ids or o.group_id in groups]
    if any(o.locked for o in members):
        return None
    loose = [o for o in pair if o.group_id is None]
    if any(
        bx.obb_overlap(text.box, text.rotation, o.box, o.rotation)
        for text in members
        if text.type in _TEXTUAL_TYPES and text.visible and text.group_id in groups
        for o in loose
    ):
        return None
    return (
        f"意図した重なりなら order_objects(ids={[o.id for o in members]}, action='group')"
        " でグループにすると出なくなる"
    )
