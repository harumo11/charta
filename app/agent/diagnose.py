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
from typing import TYPE_CHECKING, Any

from app.graphics import boxes as bx
from app.graphics import diagnostics
from app.graphics.polyline import label_anchor, project_onto_polyline
from app.graphics.routing import resolved_bounding_box
from app.graphics.strokes import FILL_TYPES, is_stroked

if TYPE_CHECKING:
    from app.model.document import Document
    from app.model.objects import BaseObject

CHECK_NAMES = diagnostics.CHECK_NAMES

#: 文字採寸が必要な検査。これ以外しか要求されていないなら採寸しない。
_CHECKS_NEEDING_TEXT_METRICS = frozenset({"text_overflow"})
#: 線のラベルの箱（採寸が要る）を見る検査。
_CHECKS_NEEDING_LABEL_BOX = frozenset({"offscreen", "clipped", "overlap", "occluded"})

#: 修正案の位置が、図形・アートボードの端・線との間に空ける余裕(px)。接続先が
#: 1px 動いただけで同じ所見が戻らないようにする。
_LABEL_CLEARANCE_PX = 3.0
#: 修正案の候補の元にする図形の数の上限（ラベルに近い順）。
_LABEL_MAX_NEIGHBORS = 30

_TEXTUAL_TYPES = frozenset({"text", "math"})
#: 線に付いて動くラベルを持てる型。
_LINE_LABEL_TYPES = frozenset({"line", "arrow", "connector"})
#: `update_objects` で width/height を直接書ける型（幾何が box のもの）。
#: line/arrow は p1/p2、connector はアンカーが真実源なので縮められない。
_RESIZABLE_TYPES = frozenset({"rect", "ellipse", "image", "text", "math", "freehand", "curve"})


def _text_sizes(obj: BaseObject) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """text の実レイアウト寸法と内容にちょうど合う寸法を採る。

    `TextItem._text_layout_rect` と**同じ経路**（`font_for` +
    `text_outline.measure_text` の QTextLayout エンジン）を通す。式を写すと
    DPI ピン留め規則や折返しモードがずれて、シーンに出ている見た目と
    診断結果が食い違う。
    """
    from app.export.text_outline import measure_text
    from app.scene.items.text_item import default_text_size, font_for

    if obj.type != "text" or not obj.text:
        return (None, None)
    font = font_for(obj)
    layout_size = measure_text(obj.text, font, max(float(obj.width), 1.0))
    return (layout_size, default_text_size(obj.text, font))


def _object_snapshot(
    document: Document,
    obj: BaseObject,
    z_index: int,
    *,
    measure_text: bool,
    measure_labels: bool,
) -> diagnostics.ObjectSnapshot:
    layout_size: tuple[float, float] | None = None
    natural_size: tuple[float, float] | None = None
    if measure_text and obj.type == "text":
        layout_size, natural_size = _text_sizes(obj)
    labeled = obj.type in _LINE_LABEL_TYPES
    has_text = False
    if labeled:
        from app.export.line_label import has_label

        has_text = has_label(obj)
    label_box = None
    label_points: tuple[tuple[float, float], ...] = ()
    if measure_labels and has_text:
        from app.export.line_label import label_path, label_text_object

        points = label_path(document, obj)
        label_points = tuple((float(p[0]), float(p[1])) for p in points)
        tobj = label_text_object(obj, points)
        if tobj is not None:
            label_box = (tobj.x, tobj.y, tobj.width, tobj.height)
    return diagnostics.ObjectSnapshot(
        id=obj.id,
        type=obj.type,
        name=obj.name,
        box=resolved_bounding_box(document, obj),
        rotation=float(getattr(obj, "rotation", 0.0)),
        opacity=float(obj.opacity),
        visible=bool(obj.visible),
        z_index=z_index,
        group_id=getattr(obj, "group_id", None),
        fill=getattr(obj, "fill", None) if obj.type in FILL_TYPES else None,
        stroke=getattr(obj, "stroke", None) if obj.type in FILL_TYPES else None,
        stroke_width=(float(getattr(obj, "stroke_width", 0.0)) if obj.type in FILL_TYPES else 0.0),
        color=getattr(obj, "color", None) if obj.type in _TEXTUAL_TYPES else None,
        background=getattr(obj, "background", None) if obj.type == "text" else None,
        has_alpha=bool(getattr(obj, "has_alpha", False)),
        text=str(getattr(obj, "text", "")),
        font_size=float(getattr(obj, "font_size", 0.0)),
        text_layout_size=layout_size,
        text_natural_size=natural_size,
        label=obj.label if has_text else "",
        label_font_size=float(getattr(obj, "label_font_size", 0.0)) if labeled else 0.0,
        label_color=getattr(obj, "label_color", None) if labeled else None,
        label_background=getattr(obj, "label_background", None) if labeled else None,
        label_box=label_box,
        label_points=label_points,
        arrow_size=float(getattr(obj, "arrow_size", 0.0) or 0.0) if labeled else 0.0,
        line_width=float(obj.stroke_width) if labeled else 0.0,
        line_stroked=is_stroked(obj) if labeled else True,
    )


def build_snapshot(
    document: Document, checks: tuple[str, ...] | None = None
) -> diagnostics.DocumentSnapshot:
    """`Document` から解析用スナップショットを作る（**GUI スレッドで呼ぶこと**）。

    `checks` に文字採寸を要する検査が無ければ採寸しない。
    """
    enabled = set(CHECK_NAMES if checks is None else checks)
    measure_text = bool(enabled & _CHECKS_NEEDING_TEXT_METRICS)
    measure_labels = bool(enabled & _CHECKS_NEEDING_LABEL_BOX)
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
            )
            for index, obj in enumerate(document.objects)
        ),
        doc_uid=document.uid,
        revision=document.revision,
    )


#: 直近 1 件の結果キャッシュ。キーは (doc_uid, revision, checks)。
#: `revision` はモデル変更のたびに進むので、古い結果が返ることはない。
_cache: tuple[tuple[Any, ...], list[dict[str, Any]], diagnostics.DocumentSnapshot] | None = None


def collect_detailed(
    document: Document,
    checks: tuple[str, ...] | None = None,
    ids: tuple[int, ...] | None = None,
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
        snapshot = build_snapshot(document, checks)
        findings = diagnostics.analyze(snapshot, checks)
        _cache = (key, findings, snapshot)
    return (filter_by_ids(findings, ids), snapshot)


def collect(
    document: Document,
    checks: tuple[str, ...] | None = None,
    ids: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    """診断を実行して所見の一覧を返す。"""
    return collect_detailed(document, checks, ids)[0]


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
    finding: dict[str, Any], snapshot: diagnostics.DocumentSnapshot
) -> dict[str, Any] | None:
    """所見 1 件に対する `{tool, arguments, note}`。作れなければ None。

    ここで返すものは**そのまま送れる呼び出し**であること。`tests/test_agent_methods.py`
    の `test_corrected_calls_bind_to_the_real_signature` が実シグネチャに束縛できる
    ことを恒久的に守る（提示した修正案が古くなる、が潰したかった失敗そのもの）。
    """
    code = finding.get("code")
    obj = _object(snapshot, finding.get("id"))
    if obj is None:
        return None
    artboard = snapshot.artboard

    # 線のラベルの所見は `label_*` を直す（line/connector に font_size / color は無い）。
    if finding.get("part") == "label":
        return _suggest_label_fix(code, obj, snapshot)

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
        return {
            "tool": "move_objects",
            "arguments": {
                "items": [
                    {
                        "id": obj.id,
                        "relative": {
                            "to": finding["other_id"],
                            "side": "below",
                            "gap": 40,
                            "align": "center",
                        },
                    }
                ]
            },
            "note": "相手の下へずらします（side を変えれば別の方向にも寄せられます）",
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
            host_x, host_y, host_w, host_h = host.box
            _tx, _ty, text_w, text_h = obj.box
            if text_w <= 0.0 or text_h <= 0.0:
                return None
            if text_w <= host_w and text_h <= host_h:
                return {
                    "tool": "move_objects",
                    "arguments": {
                        "items": [
                            {
                                "id": obj.id,
                                "relative": {"to": host.id, "side": "inside", "align": "center"},
                            }
                        ]
                    },
                    "note": "ラベルをラベル先の中央へ収めます",
                }
            # **箱とフォントを一緒に縮める。** フォントだけ縮めても文字の箱は
            # 変わらないので host からはみ出したままで直らない。箱だけ縮めると
            # 今度は own_box のあふれが出て、自然サイズへ戻され、また host から
            # はみ出す — と振動する。両方を同じ比率で縮めるのが唯一収束する形。
            scale = min(host_w / text_w, host_h / text_h)
            new_w = text_w * scale
            new_h = text_h * scale
            item: dict[str, Any] = {
                "id": obj.id,
                "x": round(host_x + (host_w - new_w) / 2.0, 1),
                "y": round(host_y + (host_h - new_h) / 2.0, 1),
                "width": round(new_w, 1),
                "height": round(new_h, 1),
            }
            if obj.font_size > 0.0:
                item["font_size"] = max(round(obj.font_size * scale, 1), 1.0)
            return {
                "tool": "update_objects",
                "arguments": {"items": [item]},
                "note": "ラベル先より大きいので、箱とフォントを同じ比率で縮めて中央に収めます",
            }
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
        from app.graphics import legibility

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
        font_size = _readable_font_size(obj.font_size, artboard)
        if font_size is None:
            return None
        return {
            "tool": "update_objects",
            "arguments": {"items": [{"id": obj.id, "font_size": font_size}]},
            "note": f"出力実寸で {diagnostics.MIN_EFFECTIVE_PT}pt になる font_size にします",
        }
    return None


def _readable_font_size(current: float, artboard: diagnostics.ArtboardSnapshot) -> float | None:
    """出力実寸で下限の pt 以上になる font_size(px)。換算できなければ None。"""
    from app.graphics import legibility

    target_px = legibility.point_size_to_px(
        diagnostics.MIN_EFFECTIVE_PT, artboard.width_px, artboard.width_mm
    )
    if target_px <= 0.0:
        return None
    # 切り上げる。丸めで下振れすると、修正案を送っても同じ警告がもう一度出る
    # （エージェントが往復し続ける最悪の失敗モード）。
    return math.ceil(max(target_px, current) * 10.0) / 10.0


def _suggest_label_fix(
    code: Any, obj: diagnostics.ObjectSnapshot, snapshot: diagnostics.DocumentSnapshot
) -> dict[str, Any] | None:
    """線のラベルの所見に対する修正案。"""
    artboard = snapshot.artboard
    if code in ("offscreen", "clipped", "occluded", "overlap"):
        # 重なりは、図形を欠かない位置が無ければ直らないので案を出さない。
        return _suggest_label_move(obj, snapshot, require_clear=code == "overlap")
    if code == "small_text":
        font_size = _readable_font_size(obj.label_font_size, artboard)
        if font_size is None:
            return None
        item: dict[str, Any] = {"id": obj.id, "label_font_size": font_size}
        note = f"出力実寸で {diagnostics.MIN_EFFECTIVE_PT}pt になる label_font_size にします"
    elif code == "low_contrast" and obj.label_background is not None:
        from app.graphics import legibility

        item = {"id": obj.id, "label_color": legibility.readable_color(obj.label_background)}
        note = "ラベルの背景に対してコントラストの取れる文字色にします"
    else:
        return None
    return {"tool": "update_objects", "arguments": {"items": [item]}, "note": note}


def _label_candidates(
    obj: diagnostics.ObjectSnapshot,
    artboard: diagnostics.ArtboardSnapshot,
    obstacles: list[diagnostics.Box],
) -> list[tuple[float, tuple[float, float]]]:
    """ラベルの移し先の候補 `(position, offset)`。いまの位置と線に近い順。

    線の上、線の上下左右に箱の半分＋線幅の半分＋余白だけ離した位置、近くの図形の
    上下左右へ抜けた位置を作り、アートボードの内側へ寄せる。
    """
    assert obj.label_box is not None
    x, y, w, h = obj.label_box
    current = (x + w / 2.0, y + h / 2.0)
    margin = max(obj.arrow_size / 2.0, 4.0) + _LABEL_CLEARANCE_PX
    off_x = w / 2.0 + obj.line_width / 2.0 + margin
    off_y = h / 2.0 + obj.line_width / 2.0 + margin
    gap = _LABEL_CLEARANCE_PX + 1.0
    inset_x = w / 2.0 + _LABEL_CLEARANCE_PX
    inset_y = h / 2.0 + _LABEL_CLEARANCE_PX

    def clamp(value: float, inset: float, size: float) -> float:
        return min(max(value, inset), size - inset)

    def distance(box: diagnostics.Box) -> float:
        bx_, by_, bw, bh = box
        return math.hypot(
            max(bx_ - current[0], 0.0, current[0] - bx_ - bw),
            max(by_ - current[1], 0.0, current[1] - by_ - bh),
        )

    neighbors = sorted(obstacles, key=distance)[:_LABEL_MAX_NEIGHBORS]
    nearest_t, _offset = project_onto_polyline(obj.label_points, current)
    scored: list[tuple[float, float, tuple[float, float]]] = []
    for t in [nearest_t] + [i / 20.0 for i in range(21)]:
        ax, ay = label_anchor(obj.label_points, t, (0.0, 0.0))
        centers = [
            current,
            (ax, ay),
            (ax, ay - off_y),
            (ax, ay + off_y),
            (ax - off_x, ay),
            (ax + off_x, ay),
        ]
        for bx_, by_, bw, bh in neighbors:
            centers += [
                (ax, by_ - h / 2.0 - gap),
                (ax, by_ + bh + h / 2.0 + gap),
                (bx_ - w / 2.0 - gap, ay),
                (bx_ + bw + w / 2.0 + gap, ay),
            ]
        for cx, cy in centers:
            center = (
                clamp(cx, inset_x, artboard.width_px),
                clamp(cy, inset_y, artboard.height_px),
            )
            offset = (center[0] - ax, center[1] - ay)
            score = math.dist(center, current) + math.hypot(*offset)
            scored.append((score, t, offset))
    scored.sort(key=lambda item: item[0])
    return [(t, offset) for _score, t, offset in scored]


def _suggest_label_move(
    obj: diagnostics.ObjectSnapshot,
    snapshot: diagnostics.DocumentSnapshot,
    *,
    require_clear: bool,
) -> dict[str, Any] | None:
    """はみ出し・線隠し・図形の欠けを解消する `label_position` / `label_offset`。

    候補は**丸めた後の値で箱を作り直して**確かめたものだけを返す。条件は
    (a) アートボードに収まる、(b) 線を隠さない、(c) 図形を部分的に欠かない。
    (c) を満たす候補が無いときは、`require_clear` でなければ (a)(b) だけで選ぶ。
    無ければ None。
    """
    if obj.label_box is None or not obj.label_points:
        return None
    artboard = snapshot.artboard
    _x, _y, w, h = obj.label_box
    obstacles = [
        bx.rotated_aabb(o.box, o.rotation)
        for o in snapshot.objects
        if o.id != obj.id and diagnostics.label_obstacle(o)
    ]
    candidates = _label_candidates(obj, artboard, obstacles)
    opaque = diagnostics.label_opaque(obj)
    tol = diagnostics.CLIP_TOLERANCE_PX

    def fits(position: float, offset: tuple[float, float], pad: float, clear: bool) -> bool:
        cx, cy = label_anchor(obj.label_points, position, offset)
        box = (cx - w / 2.0 - pad, cy - h / 2.0 - pad, w + 2.0 * pad, h + 2.0 * pad)
        return (
            box[0] >= -tol
            and box[1] >= -tol
            and box[0] + box[2] <= artboard.width_px + tol
            and box[1] + box[3] <= artboard.height_px + tol
            and not diagnostics.label_hides_line(obj, box)
            and not (clear and opaque and any(diagnostics.box_cuts(box, o) for o in obstacles))
        )

    for clear in (True,) if require_clear else (True, False):
        for pad in (_LABEL_CLEARANCE_PX, 0.0):
            for t, (dx, dy) in candidates:
                t, offset = round(t, 4), (round(dx, 1) + 0.0, round(dy, 1) + 0.0)
                if not fits(t, offset, pad, clear):
                    continue
                note = "ラベルをアートボードに収まり、線を隠さない位置へ移します"
                if clear:
                    note = "ラベルをアートボードに収まり、線を隠さず、図形を欠かない位置へ移します"
                item = {"id": obj.id, "label_position": t, "label_offset": list(offset)}
                return {"tool": "update_objects", "arguments": {"items": [item]}, "note": note}
    return None


def with_suggestions(
    findings: list[dict[str, Any]], snapshot: diagnostics.DocumentSnapshot
) -> list[dict[str, Any]]:
    """各所見に `corrected_call` を添えて返す（元の所見は書き換えない）。"""
    enriched: list[dict[str, Any]] = []
    for finding in findings:
        corrected = suggest_fix(finding, snapshot)
        enriched.append(finding if corrected is None else {**finding, "corrected_call": corrected})
    return enriched
