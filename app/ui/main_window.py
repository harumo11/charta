"""メインウィンドウ（契約 §10）。

`Document`/`QUndoStack`/`CanvasScene`/`CanvasView`/`ToolManager`/`PropertyPanel`/`LayerPanel`
を配線し、File/Edit/View メニューと統合ヘッダーバー（`HeaderBar`。ツールは
select/rect/ellipse/line/arrow/freehand/text/math/connector の9択排他）を構築する。
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QGuiApplication,
    QKeySequence,
    QShortcut,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QLabel,
    QMainWindow,
    QMenu,
    QMenuBar,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.commands.commands import SetGeometryCommand, SetPropertyCommand, SetStylesCommand
from app.math.mathtext_render import set_math_fontset
from app.model.document import Artboard, Document, Physical
from app.model.objects import BaseObject
from app.model.palettes import Palette, palette_style_bundles
from app.panels.layer_panel import LayerPanel
from app.panels.property_panel import PropertyPanel
from app.prefs import Preferences, load_prefs, update_prefs
from app.scene.canvas_scene import CanvasScene
from app.scene.canvas_view import CanvasView
from app.scene.hit import topmost_item_at
from app.tools.tool_manager import ToolManager
from app.ui.controllers.edit_controller import EditController
from app.ui.controllers.export_controller import ExportController
from app.ui.controllers.image_import import ImageImportController
from app.ui.controllers.project_io import ProjectIOController
from app.ui.controllers.sam3_masking import Sam3MaskController
from app.ui.header_bar import HeaderBar
from app.ui.mask_edit_panel import MaskEditPanel
from app.ui.overlays import ZoomPill
from app.ui.prefs_dialog import PrefsDialog
from app.ui.theme import icons

_LOGGER = logging.getLogger(__name__)

# エージェント操作をステータスバーに残す時間（§15: UI は最小限）。
_AGENT_MESSAGE_MS = 4_000
# 画像取り込み時のウィンドウ自動リサイズの最小サイズ。
_MIN_WINDOW_W = 800
_MIN_WINDOW_H = 600
# 前回終了時のジオメトリを復元してよい最小サイズ(px)。これを下回るものは
# 「1×1」等の壊れた記憶とみなし既定ロジックへフォールバックする（S6所見）。
_MIN_RESTORED_W = 640
_MIN_RESTORED_H = 480
# ジオメトリ復元時、タイトルバー相当とみなして画面交差判定に使う帯の高さ(px)。
_TITLEBAR_BAND_PX = 40

# 新規オブジェクトの作成既定に関わる Preferences フィールド（`ToolManager.
# _apply_pref_defaults` が参照するもの）。環境設定でこれらが変化したときだけ
# sticky defaults(style memory)をリセットする（所見: 変わっていないのに
# 毎回リセットすると、ユーザーが意図的に style memory を育てた直後の無関係な
# 設定変更で消えてしまう）。
_CREATION_DEFAULT_PREF_KEYS: tuple[str, ...] = (
    "default_font_family",
    "default_font_size",
    "default_stroke_width",
    "default_connector_routing",
    "initial_color",
)

# 環境設定ダイアログには出さない自動記憶フィールド（`app/prefs.py` の
# Preferences docstring 参照）。`open_preferences` はこれらを除いたフィールド
# だけをディスクへマージ保存する（`update_prefs`、所見: 全フィールド保存だと
# 複数プロセス間で後勝ち上書きが起きる）。`copy_transparent`（項目7契約）も
# ダイアログに UI を持たず、ヘッダーバーのコピーボタンのドロップダウンから
# `update_prefs(copy_transparent=...)` で直接マージ保存するため、grid_visible/
# snap_enabled と同じ理由でここに含める（含めないと、環境設定で OK を押した
# 時点の self.prefs.copy_transparent（古いスナップショットの可能性がある）で
# 他プロセスの最新値を後勝ちで上書きしてしまう）。
_PREFS_AUTO_MEMORY_FIELDS: frozenset[str] = frozenset(
    {"version", "window_geometry", "grid_visible", "snap_enabled", "copy_transparent"}
)
_PREFS_DIALOG_FIELDS: tuple[str, ...] = tuple(
    f.name for f in dataclasses.fields(Preferences) if f.name not in _PREFS_AUTO_MEMORY_FIELDS
)

_TOOL_LABELS: list[tuple[str, str]] = [
    ("select", "選択"),
    ("rect", "矩形"),
    ("ellipse", "楕円"),
    ("line", "直線"),
    ("arrow", "矢印"),
    ("freehand", "フリーハンド"),
    ("text", "テキスト"),
    ("math", "数式"),
    ("connector", "コネクタ"),
    ("curve", "曲線"),
]

# ツール切り替えの1文字ショートカット（ヘッダーバー統合契約）。テキスト編集中に奪われない
# よう、CanvasView.event() の ShortcutOverride 処理と対で運用する。
_TOOL_SHORTCUTS: dict[str, str] = {
    "select": "V",
    "rect": "R",
    "ellipse": "O",
    "line": "L",
    "arrow": "A",
    "freehand": "P",
    "text": "T",
    "math": "M",
    "connector": "C",
    "curve": "B",
}


def _default_document(prefs: Preferences | None = None) -> Document:
    """既定の空 Document を生成する（環境設定のアートボード既定値を使う。B契約 §B-2）。

    `prefs` を渡さなければディスクから `load_prefs()` する（0 引数呼び出しの
    現行契約を維持——`app/ui/controllers/project_io.py` や `app/agent/api.py` が
    引数なしの callable として保持しているため）。所見: 引数なし固定だと
    「メモリ上の `self.prefs`」と「新規作成が見る値」が別経路になり、保存に
    失敗した場合（`save_prefs` が warn するだけで例外を出さなくなった今、
    ディスクが更新されない状況は現実的に起き得る）や、テスト/将来 API が
    `window.prefs` を直接書き換えた場合にその変更が無視される。`MainWindow`/
    `ProjectIOController` は `self.prefs` を明示的に渡すことでこれを避ける。
    """
    if prefs is None:
        prefs = load_prefs()
    artboard = Artboard(
        width_px=int(round(prefs.artboard_width_px)),
        height_px=int(round(prefs.artboard_height_px)),
        physical=Physical(width_mm=prefs.artboard_width_mm, target_dpi=prefs.artboard_dpi),
        background=prefs.artboard_background,
    )
    return Document(artboard=artboard)


class MainWindow(QMainWindow):
    """charta の単一ウィンドウ UI。"""

    def __init__(self, document: Document | None = None) -> None:
        super().__init__()
        self.setWindowTitle("charta")
        # 環境設定（B契約 §B-2）。ウィンドウジオメトリの復元がこの直後に続くため、
        # 他の何より先に読み込む。
        self.prefs: Preferences = load_prefs()
        # 数式フォントセット（項目6-wiring契約）は `apply_theme` と同じ立場の
        # プロセス全体設定なので、prefs 読込直後に反映する（この後に構築される
        # math item がすべて正しいフォントセットで初期レンダリングされるように）。
        set_math_fontset(self.prefs.math_fontset)
        self._apply_initial_window_size()

        self.undo_stack: QUndoStack = QUndoStack(self)

        doc = document if document is not None else _default_document(self.prefs)
        self.scene: CanvasScene = CanvasScene(doc)
        self.scene.set_undo_stack(self.undo_stack)

        self._project_io = ProjectIOController(
            self, self.scene, lambda: _default_document(self.prefs)
        )
        self._export = ExportController(
            self,
            self.scene,
            lambda: self._project_dir,
            # 成功通知はステータスバーのみ（成功ダイアログは出さない方針）。
            notify=lambda msg: self.statusBar().showMessage(msg, 4000),
            prefs=self.prefs,
        )
        self._edit = EditController(self.scene, self.undo_stack)
        self._image_import = ImageImportController(
            self, self.scene, self.undo_stack, self._on_images_imported
        )
        self.view: CanvasView = CanvasView(self.scene)
        self.setCentralWidget(self.view)
        self._zoom_pill = ZoomPill(self.view)

        self.tool_manager: ToolManager = ToolManager(self.scene, prefs=self.prefs)
        self.view.set_tool_manager(self.tool_manager)
        # QueuedConnection: dropEvent の同期スタック内でモーダル（保存ダイアログ/
        # エラー表示）を開くと、DnD セッション完了を待つドラッグ元アプリを
        # ブロックし得るため、取り込みはイベントループ次周に遅延する。
        self.view.images_dropped.connect(
            self._import_dropped_images, Qt.ConnectionType.QueuedConnection
        )
        # キャンバス右クリックメニュー（P3契約 §3.3）。
        self.view.context_menu_requested.connect(self._show_canvas_context_menu)
        # 紙の右下グリップドラッグ中の寸法プレビュー（項目10契約）。
        self.view.artboard_resize_preview.connect(self._on_artboard_resize_preview)

        self.mask_edit_panel = MaskEditPanel(prefs=self.prefs)
        self._sam3_masking = Sam3MaskController(
            self, self.scene, self.undo_stack, self.mask_edit_panel
        )
        self.property_panel: PropertyPanel = PropertyPanel(self.scene, self._edit, prefs=self.prefs)
        self.layer_panel: LayerPanel = LayerPanel(self.scene)

        # 右サイドはドック1枚に一本化する（P2契約 §5）。タイトルバー無し・
        # フロート/クローズ不可の固定ドックとし、中身は QSplitter(垂直)で
        # 上=(mask_edit_panel+property_panel)/下=layer_panel を積む
        # （UI 部品最小化・レイヤーパネルの高さをユーザーが調整できるようにする）。
        self._property_dock = QDockWidget("", self)
        self._property_dock.setTitleBarWidget(QWidget())
        self._property_dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)

        dock_body = QWidget()
        dock_layout = QVBoxLayout(dock_body)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        dock_layout.addWidget(self.mask_edit_panel)
        dock_layout.addWidget(self.property_panel)

        right_splitter = QSplitter(Qt.Orientation.Vertical)
        right_splitter.addWidget(dock_body)
        right_splitter.addWidget(self.layer_panel)
        right_splitter.setStretchFactor(0, 3)
        right_splitter.setStretchFactor(1, 1)
        right_splitter.setCollapsible(0, False)
        right_splitter.setCollapsible(1, False)

        self._property_dock.setWidget(right_splitter)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._property_dock)

        self._menu_bar = self._build_menus()
        self._build_header_bar()

        # Delete キー(§9.3): メニュー項目のショートカットと二重登録すると
        # あいまいなショートカットになるため、QShortcut のみに割り当てる。
        self._delete_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self)
        self._delete_shortcut.activated.connect(self.delete_selected)

        # crop モード中の操作ヒントをステータスバーに出す（終了で消す。ダイアログは出さない）。
        self.scene.crop_mode_changed.connect(self._on_crop_mode_changed)
        # SAM3 マスク編集モード中の操作ヒントをステータスバーに出す（crop と同じ流儀）。
        self.scene.mask_mode_changed.connect(self._on_mask_mode_changed)
        # 曲線ノード編集モード中の操作ヒントをステータスバーに出す（crop/mask と同じ流儀）。
        self.scene.node_edit_mode_changed.connect(self._on_node_edit_mode_changed)
        # 線/矢印/コネクタのダブルクリック → パネルの「ラベル」行へ。
        self.scene.label_edit_requested.connect(self._on_label_edit_requested)
        # テキストのインプレース編集モード中の操作ヒントをステータスバーに出す
        # （crop/mask/ノード編集と同じ流儀）。`text_edit_mode_changed` は
        # `CanvasScene` 側の追加 API（担当B）のため、未実装の scene でも壊れない
        # ようダックタイピングで接続する。
        _text_edit_mode_changed = getattr(self.scene, "text_edit_mode_changed", None)
        if _text_edit_mode_changed is not None:
            _text_edit_mode_changed.connect(self._on_text_edit_mode_changed)

        # undo/redo後にパネル(プロパティ/レイヤー)をモデルへ再同期する。
        # _on_undo_index_changed は都度 self.property_panel/self.layer_panel を
        # 参照するため、_replace_document で新パネルに差し替わっても有効。
        # 破棄済み C++ オブジェクトへのアクセスは各パネル側の生存ガード
        # (shiboken6.isValid) で防ぐ（例外を握りつぶすのではなく事前回避する）。
        self.undo_stack.indexChanged.connect(self._on_undo_index_changed)

        # 自動保存(§9.6/§9): 環境設定の間隔(既定30秒、0=OFF)＋closeEvent。project_dir
        # があれば project.json も保存し、常に project.autosave.json（クラッシュ
        # 復旧用）を書き出す。
        self._autosave_timer = QTimer(self)
        self._autosave_timer.timeout.connect(self._autosave)
        self._configure_autosave_timer()

        # ステータスバー恒常ウィジェット: カーソル座標 / アートボード寸法（P3契約 §3.2）。
        # 左から順に カーソル座標 → アートボード寸法 → エージェントインジケータ（最後尾）。
        self._cursor_label = QLabel("")
        self._cursor_label.setMinimumWidth(130)  # ジッタ防止
        self.statusBar().addPermanentWidget(self._cursor_label)
        self._artboard_label = QLabel("")
        self.statusBar().addPermanentWidget(self._artboard_label)
        self.view.cursor_moved.connect(self._on_cursor_moved)
        self.scene.sceneRectChanged.connect(self._update_artboard_label)
        self._update_artboard_label()

        # エージェント制御サーバ（§15）。`start_agent_server()` を呼ぶまで listen しない
        # （テストや `--no-agent-server` 起動でソケットを作らないようにするため）。
        self.agent_host: Any = None
        self._agent_exec_enabled: bool = True
        self._agent_indicator = QLabel("")
        self._agent_indicator.setToolTip("エージェント制御サーバ")
        self.statusBar().addPermanentWidget(self._agent_indicator)
        self._agent_message_timer = QTimer(self)
        self._agent_message_timer.setSingleShot(True)
        self._agent_message_timer.setInterval(_AGENT_MESSAGE_MS)
        self._agent_message_timer.timeout.connect(self._clear_agent_message)

        # 環境設定のパレットを両パネルの色スウォッチへ反映（要望8/11/12）。
        self.property_panel.refresh_palette()
        self.mask_edit_panel.refresh_palette()

    # ------------------------------------------------------------------
    # ProjectIOController の状態への委譲プロパティ（テスト互換: `window._project_dir`
    # / `window._temp_autosave_dir` への直接読み書きを維持する）
    # ------------------------------------------------------------------

    @property
    def _project_dir(self) -> str | None:
        return self._project_io.project_dir

    @_project_dir.setter
    def _project_dir(self, value: str | None) -> None:
        self._project_io.project_dir = value

    @property
    def _temp_autosave_dir(self) -> str | None:
        return self._project_io.temp_autosave_dir

    @_temp_autosave_dir.setter
    def _temp_autosave_dir(self, value: str | None) -> None:
        self._project_io.temp_autosave_dir = value

    # ------------------------------------------------------------------
    # EditController の状態への委譲プロパティ（テスト互換: `window._clipboard`
    # への直接読み取りを維持する）
    # ------------------------------------------------------------------

    @property
    def _clipboard(self) -> list[dict[str, Any]]:
        return self._edit._clipboard

    @_clipboard.setter
    def _clipboard(self, value: list[dict[str, Any]]) -> None:
        self._edit._clipboard = value

    def _apply_initial_window_size(self) -> None:
        """起動時のウィンドウジオメトリを決める。

        `prefs.window_geometry`（前回終了時に保存したもの）が有効（4要素・幅高さが
        最小サイズ以上）かつ、タイトルバー相当の帯がいずれかのスクリーンの利用可能
        領域と交差する（マルチモニタ構成の変更等で完全に画面外になっていない）なら、
        その交差したスクリーンの利用可能領域にクランプして復元する。それ以外は
        従来の既定ロジック（横長基調・利用可能領域の85%でクランプ）にフォールバック
        する（B契約 §B-2）。

        所見: 従来はサイズの上限・下限を一切見ていなかったため、4K モニタで使った
        後にノート単体で起動すると画面より大きいウィンドウがそのまま復元され、
        右ドック/ステータスバーが画面外に出て操作不能になった。また 1px でも
        画面と交差すれば復元してしまうため、タイトルバーが画面外の位置（例:
        ほぼ全体が上に飛び出している）も通り抜けていた。
        """
        geometry = self.prefs.window_geometry
        if geometry is not None and len(geometry) == 4:
            x, y, w, h = geometry
            if w >= _MIN_RESTORED_W and h >= _MIN_RESTORED_H:
                rect = QRect(x, y, w, h)
                screen = self._screen_for_titlebar(rect)
                if screen is not None:
                    self.setGeometry(self._clamp_rect_to_screen(rect, screen))
                    return

        # 明示的に resize しないと右ドック（プロパティ/レイヤー縦積み）の sizeHint に
        # 引きずられて縦長になるため、アートボード(16:9)に合わせた横長を既定とし、
        # 画面からはみ出さないよう利用可能領域の 85% でクランプする。
        width, height = 1440, 900
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = min(width, int(avail.width() * 0.85))
            height = min(height, int(avail.height() * 0.85))
        self.resize(width, height)

    @staticmethod
    def _rect_intersects_any_screen(rect: QRect) -> bool:
        """`rect` がいずれかのスクリーンの利用可能領域と交差するか。"""
        return any(
            screen.availableGeometry().intersects(rect) for screen in QGuiApplication.screens()
        )

    @staticmethod
    def _screen_for_titlebar(rect: QRect) -> Any:
        """`rect` のタイトルバー相当の帯と交差するスクリーンを返す（無ければ None）。

        `rect` 全体ではなく上端の帯だけで判定することで、「タイトルバーは画面外・
        本体だけ画面内」のような、掴んで動かせない配置を復元候補から除く
        （所見: 1px でも交差すれば復元していた従来ロジックの穴）。
        """
        band_height = min(_TITLEBAR_BAND_PX, rect.height())
        band = QRect(rect.x(), rect.y(), rect.width(), band_height)
        for screen in QGuiApplication.screens():
            if screen.availableGeometry().intersects(band):
                return screen
        return None

    @staticmethod
    def _clamp_rect_to_screen(rect: QRect, screen: Any) -> QRect:
        """`rect` を `screen` の利用可能領域に収まるようクランプする。"""
        avail = screen.availableGeometry()
        w = min(rect.width(), avail.width())
        h = min(rect.height(), avail.height())
        x = max(avail.left(), min(rect.x(), avail.right() - w + 1))
        y = max(avail.top(), min(rect.y(), avail.bottom() - h + 1))
        return QRect(x, y, w, h)

    def _resize_window_to_fit(self, rect: QRectF) -> None:
        """取り込んだ画像（の外接矩形）がビューポートを余白なく満たすようリサイズする。

        ビューポート = 矩形×倍率（縦横比維持）とし、倍率は等倍(1.0)を基本に、
        最小ウィンドウ `_MIN_WINDOW_W×_MIN_WINDOW_H` を満たすまで拡大し、
        画面利用可能領域の 85% とビューの MAX_ZOOM に収まるまで縮小する
        （クランプは縮小側を最終適用＝画面からのはみ出し防止を最小より優先）。
        ウィンドウ全体のサイズは現在の「ウィンドウ − ビューポート」差分
        （ドック/ヘッダーバー分）を足して見積もる。縦横比を維持して
        ウィンドウを決めるため、直後の `fit_to_rect(margin_ratio=0)` で画像が
        ビューポートを丁度満たし、余白はユーザーが後からウィンドウを広げた
        ときに初めて現れる。最大化/フルスクリーン中はユーザーのウィンドウ状態を
        尊重して何もしない。
        """
        if self.isMaximized() or self.isFullScreen():
            return
        rw, rh = rect.width(), rect.height()
        if rw <= 0.0 or rh <= 0.0:
            return
        viewport = self.view.viewport()
        chrome_w = self.width() - viewport.width()
        chrome_h = self.height() - viewport.height()
        zoom = max(1.0, (_MIN_WINDOW_W - chrome_w) / rw, (_MIN_WINDOW_H - chrome_h) / rh)
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            cap_w = int(avail.width() * 0.85)
            cap_h = int(avail.height() * 0.85)
            zoom = min(zoom, (cap_w - chrome_w) / rw, (cap_h - chrome_h) / rh)
        # fit_to_rect は MAX_ZOOM でクランプするため、それを超える倍率で
        # ウィンドウを広げても画像が満たせず余白になる。ここでも合わせる。
        zoom = min(zoom, self.view.MAX_ZOOM)
        if zoom <= 0.0:
            return
        self.resize(int(round(rw * zoom)) + chrome_w, int(round(rh * zoom)) + chrome_h)
        # 直後の fit_to_rect が新しいビューポート寸法を使えるよう、遅延している
        # レイアウト再計算を今ここで確定させる（LayoutRequest はイベントループ
        # 次周に処理されるため）。
        layout = self.layout()
        if layout is not None:
            layout.activate()

    def _on_images_imported(self, rect: QRectF) -> None:
        """画像取り込み成功時のウィンドウフィット（M2契約 §4）。

        `ImageImportController` から取り込み成功時に呼ばれる（呼び出しタイミング・
        引数は移設前と同一）。ウィンドウを画像サイズへ合わせてからビューを画像へ
        フィットさせる。margin_ratio=0: ウィンドウを画像の縦横比で決めているため、
        余白なしでビューポートを丁度満たす。

        `clamp_min=False`（P3レビュー major 所見・2026-08-21 修正）:
        `_resize_window_to_fit` は必要ズームを MAX_ZOOM 側でしかクランプしない
        （MIN_ZOOM=0.1 未満は素通し）のに、続く `fit_to_rect` が既定で MIN_ZOOM に
        下限クランプすると、必要倍率が 0.1 を下回る巨大な図（項目9の自動フィットで
        アートボードが画像原寸まで広がった場合を含む）で実ズームが必要倍率より
        大きくなり、画像がビューポートからはみ出す。ここでの目的は
        `fit_to_artboard`（`canvas_view.py`）と同じ「全体が見えること」なので、
        同様に下限クランプを外す（`tests/test_image_drop.py::
        test_fit_to_artboard_shows_whole_huge_artboard` が同種の
        `_zoom < MIN_ZOOM` 許容を既に前例として固定している）。
        """
        self._resize_window_to_fit(rect)
        self.view.fit_to_rect(rect, margin_ratio=0.0, clamp_min=False)

    def _on_label_edit_requested(self, obj: BaseObject) -> None:
        """対象だけを選択し（グループのメンバーならグループに入る）、ラベル欄へ移る。"""
        selected = self.scene.selected_objects()
        if len(selected) != 1 or selected[0] is not obj:
            self.scene.select_exactly([obj])
        if self._property_dock.isHidden():
            self._property_dock.show()
        self.property_panel.focus_field("label", return_to=self.view)

    def _on_undo_index_changed(self, _idx: int) -> None:
        self.property_panel.on_selection_changed()
        self.layer_panel.refresh()

    # ------------------------------------------------------------------
    # ステータスバー: カーソル座標 / アートボード寸法（P3契約 §3.2）
    # ------------------------------------------------------------------

    def _on_cursor_moved(self, pos: QPointF) -> None:
        self._cursor_label.setText(f"x {round(pos.x())}  y {round(pos.y())}")

    def _update_artboard_label(self, *_args: object) -> None:
        """`scene.sceneRectChanged`(値変化時)・`_replace_document()`(差し替え時)から呼ばれる。"""
        artboard = self.scene.document.artboard
        physical = artboard.physical
        self._artboard_label.setText(
            f"{artboard.width_px}×{artboard.height_px} px"
            f" · {physical.width_mm:.1f} mm @ {physical.target_dpi} dpi"
        )

    def _on_artboard_resize_preview(self, width_px: int, height_px: int) -> None:
        """グリップドラッグ中の寸法をステータスバーに出す（確定時は通常表示へ戻す）。

        ドラッグ中はモデルを変えない設計なので `sceneRectChanged` も
        `_on_undo_index_changed` も飛ばず、パネル/ステータスバーは自力では追従しない。
        確定後は `_on_undo_index_changed` 経由でアートボードフォームが mm/px 両方追従する。
        """
        if width_px < 0 or height_px < 0:
            self._update_artboard_label()
            return
        self._artboard_label.setText(f"{width_px}×{height_px} px")

    # ------------------------------------------------------------------
    # メニュー構築
    # ------------------------------------------------------------------

    def _build_menus(self) -> QMenuBar:
        """メニューバーを構築して返す（ヘッダーバー統合のため `self.menuBar()` は使わない）。

        undo/redo/画像取り込みの QAction はヘッダーバーのツールボタンからも同じものを
        使い回す（`self._undo_action` 等に保持。重複バインドによる曖昧ショートカットを
        避けるため）。アイコンはここでは付けず `_build_header_bar()` でまとめて設定する。
        """
        menu_bar = QMenuBar(self)
        # appmenu 環境（Unity/一部の Linux デスクトップ）ではネイティブメニューバーへ
        # 吸い上げられ、`setMenuWidget(HeaderBar)` に埋め込んだこの QMenuBar 自体が
        # 非表示になり得るため明示的に無効化する（ヘッダーバー統合の前提が壊れる）。
        menu_bar.setNativeMenuBar(False)

        file_menu = menu_bar.addMenu("ファイル")
        new_action = file_menu.addAction("新規", self.new_project)
        new_action.setShortcut(QKeySequence("Ctrl+N"))
        open_action = file_menu.addAction("開く", self.open_project)
        open_action.setShortcut(QKeySequence("Ctrl+O"))
        save_action = file_menu.addAction("保存", self.save_project)
        save_action.setShortcut(QKeySequence("Ctrl+S"))
        save_as_action = file_menu.addAction("名前を付けて保存", self.save_project_as)
        save_as_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        file_menu.addSeparator()
        self._import_action = file_menu.addAction("画像を取り込み", self.import_image_action)
        self._import_action.setShortcut(QKeySequence("Ctrl+I"))
        file_menu.addSeparator()
        export_menu = file_menu.addMenu("エクスポート")
        export_menu.addAction("PNG…", lambda: self._export.export_action("png"))
        export_menu.addAction("PDF…", lambda: self._export.export_action("pdf"))
        export_menu.addAction("SVG…", lambda: self._export.export_action("svg"))
        export_menu.addSeparator()
        re_export_action = export_menu.addAction(
            "前回設定で再書き出し", self._export.re_export_last
        )
        re_export_action.setShortcut(QKeySequence("Ctrl+E"))
        file_menu.addSeparator()
        file_menu.addAction("アートボード設定…", self.open_artboard_settings)
        file_menu.addSeparator()
        prefs_action = file_menu.addAction("環境設定…", self.open_preferences)
        prefs_action.setShortcut(QKeySequence("Ctrl+,"))

        edit_menu = menu_bar.addMenu("編集")
        self._undo_action = self.undo_stack.createUndoAction(self, "元に戻す")
        self._undo_action.setShortcut("Ctrl+Z")
        self._redo_action = self.undo_stack.createRedoAction(self, "やり直し")
        self._redo_action.setShortcut("Ctrl+Shift+Z")
        edit_menu.addAction(self._undo_action)
        edit_menu.addAction(self._redo_action)
        edit_menu.addSeparator()
        copy_action = edit_menu.addAction("コピー", self.copy_selection)
        copy_action.setShortcut(QKeySequence("Ctrl+C"))
        # ヘッダーバーの専用ボタンからも同じ QAction を使い回す（undo/redo と同じ流儀）。
        # `lambda: ...()` で 0 引数呼び出しにする（重要）: `copy_canvas_to_clipboard`
        # は `transparent: bool | None = None` を持つため、`QAction.triggered(bool)`
        # に直接繋ぐと PySide6 が `checked`（常に False）をそのまま渡してしまい、
        # 「透過背景でコピー」のチェックを無視して常に不透過になる（項目7契約の
        # 回帰）。`self.tool_manager.set_tool` の呼び出し（:628）と同じ回避策。
        self._copy_image_action = edit_menu.addAction(
            "画面を画像としてコピー", lambda: self._export.copy_canvas_to_clipboard()
        )
        self._copy_image_action.setShortcut(QKeySequence("Ctrl+Shift+C"))
        # 選択範囲だけのコピー（項目7契約）。発見性の主要動線は右クリックメニュー
        # 側（`_build_canvas_context_menu`）だが、キーボード操作のためここにも置く。
        self._copy_region_action = edit_menu.addAction(
            "選択範囲を画像としてコピー", self.copy_region_to_clipboard
        )
        self._copy_region_action.setShortcut(QKeySequence("Ctrl+Alt+C"))
        paste_action = edit_menu.addAction("貼付", self.paste_clipboard)
        paste_action.setShortcut(QKeySequence("Ctrl+V"))
        duplicate_action = edit_menu.addAction("複製", self.duplicate_selection)
        duplicate_action.setShortcut(QKeySequence("Ctrl+D"))
        edit_menu.addSeparator()
        edit_menu.addAction("削除", self.delete_selected)

        object_menu = menu_bar.addMenu("オブジェクト")
        front_action = object_menu.addAction("前面へ", self.bring_to_front)
        front_action.setShortcut(QKeySequence("Ctrl+Shift+]"))
        back_action = object_menu.addAction("背面へ", self.send_to_back)
        back_action.setShortcut(QKeySequence("Ctrl+Shift+["))
        forward_action = object_menu.addAction("一つ前へ", self._edit.bring_forward)
        forward_action.setShortcut(QKeySequence("Ctrl+]"))
        backward_action = object_menu.addAction("一つ後ろへ", self._edit.send_backward)
        backward_action.setShortcut(QKeySequence("Ctrl+["))
        object_menu.addSeparator()

        align_menu = object_menu.addMenu("整列")
        align_menu.addAction("左揃え", lambda: self.align_selected("left"))
        align_menu.addAction("右揃え", lambda: self.align_selected("right"))
        align_menu.addAction("上揃え", lambda: self.align_selected("top"))
        align_menu.addAction("下揃え", lambda: self.align_selected("bottom"))
        align_menu.addAction("水平方向中央揃え", lambda: self.align_selected("center_h"))
        align_menu.addAction("垂直方向中央揃え", lambda: self.align_selected("center_v"))

        distribute_menu = object_menu.addMenu("分布")
        distribute_menu.addAction("水平方向に分布", lambda: self.distribute_selected("h"))
        distribute_menu.addAction("垂直方向に分布", lambda: self.distribute_selected("v"))

        object_menu.addSeparator()
        group_action = object_menu.addAction("グループ化", self.group_selected)
        group_action.setShortcut(QKeySequence("Ctrl+G"))
        ungroup_action = object_menu.addAction("グループ解除", self.ungroup_selected)
        ungroup_action.setShortcut(QKeySequence("Ctrl+Shift+G"))

        object_menu.addSeparator()
        self._sam3_mask_action = self._sam3_masking.make_menu_action(object_menu)

        view_menu = menu_bar.addMenu("表示")
        zoom_in_action = view_menu.addAction("拡大", lambda: self.view.zoom_in())
        zoom_in_action.setShortcut(QKeySequence(QKeySequence.StandardKey.ZoomIn))
        zoom_out_action = view_menu.addAction("縮小", lambda: self.view.zoom_out())
        zoom_out_action.setShortcut(QKeySequence(QKeySequence.StandardKey.ZoomOut))
        fit_action = view_menu.addAction("全体表示", lambda: self.view.fit_to_artboard())
        fit_action.setShortcut(QKeySequence("Ctrl+0"))
        view_menu.addSeparator()
        # 初期状態は環境設定から復元する（B契約 §B-2）。scene の実体制御は
        # `self._edit.toggle_grid/toggle_snap` に委譲するので、setChecked() 前に
        # 直接呼んでおき、以後のトグルでは QAction.toggled → 下記ハンドラで
        # scene と prefs の両方を更新する（setChecked 自体は初期値と同じなら
        # toggled を発火しないため、ここで明示的に一度合わせる）。
        self._edit.toggle_grid(self.prefs.grid_visible)
        self._edit.toggle_snap(self.prefs.snap_enabled)
        self._grid_action = view_menu.addAction("グリッド表示")
        self._grid_action.setCheckable(True)
        self._grid_action.setChecked(self.prefs.grid_visible)
        self._grid_action.toggled.connect(self._on_grid_toggled)
        self._snap_action = view_menu.addAction("スナップ")
        self._snap_action.setCheckable(True)
        self._snap_action.setChecked(self.prefs.snap_enabled)
        self._snap_action.toggled.connect(self._on_snap_toggled)

        return menu_bar

    def _build_header_bar(self) -> None:
        """メニュー + ツール + 主要アクションを統合した `HeaderBar` を構築する（旧ツールバー廃止）。

        ツール QAction はどの `QMenu`/`QToolBar` にも属さないため、`HeaderBar` の中に
        置くだけでは Qt のショートカット機構に乗らない。`self.addAction()` で MainWindow
        自身にも登録することでウィンドウ内ショートカットとして有効化する。
        """
        group = QActionGroup(self)
        group.setExclusive(True)

        self._tool_actions: dict[str, QAction] = {}
        tool_actions: list[QAction] = []
        for name, label in _TOOL_LABELS:
            key = _TOOL_SHORTCUTS[name]
            action = QAction(self)
            action.setIcon(icons.icon_checkable(icons.TOOL_ICONS[name]))
            action.setCheckable(True)
            action.setChecked(name == "select")
            action.setShortcut(QKeySequence(key))
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            # 押しっぱなしの自動リピートが作図中・ドラッグ中の操作を破棄しないように。
            action.setAutoRepeat(False)
            action.setToolTip(f"{label} ({key})")
            action.triggered.connect(lambda _checked=False, n=name: self._on_tool_action(n))
            group.addAction(action)
            self.addAction(action)
            self._tool_actions[name] = action
            tool_actions.append(action)

        self._import_action.setIcon(icons.icon("mdi6.image-plus-outline"))
        self._import_action.setToolTip("画像を取り込み (Ctrl+I)")
        self._undo_action.setIcon(icons.icon("mdi6.undo"))
        self._redo_action.setIcon(icons.icon("mdi6.redo"))
        # "monitor-screenshot" は「画面」を連想させクリップボードと結びつかない
        # ため "content-copy" にする（項目7契約）。
        self._copy_image_action.setIcon(icons.icon("mdi6.content-copy"))
        self._copy_image_action.setToolTip("画面を画像としてコピー (Ctrl+Shift+C)")
        self._build_copy_menu()  # 呼んだ時点で self._copy_menu が生える

        export_action = QAction(icons.icon("mdi6.tray-arrow-up"), "書き出し", self)
        export_action.setToolTip("前回の設定で書き出し (Ctrl+E) / 初回はダイアログ")
        export_action.triggered.connect(self._export.re_export_last)
        export_menu = QMenu(self)
        export_menu.addAction("PNG…", lambda: self._export.export_action("png"))
        export_menu.addAction("PDF…", lambda: self._export.export_action("pdf"))
        export_menu.addAction("SVG…", lambda: self._export.export_action("svg"))
        export_action.setMenu(export_menu)

        header_bar = HeaderBar(
            self._menu_bar,
            tool_actions,
            self._import_action,
            self._undo_action,
            self._redo_action,
            self._copy_image_action,
            self._copy_menu,
            export_action,
            self,
        )
        self.setMenuWidget(header_bar)

        self._connect_tool_changed()

    def _build_copy_menu(self) -> None:
        """コピー用ドロップダウンメニューを組む（項目7契約。レビュー所見で配線先を変更）。

        本体クリック（ボタン本体 / Ctrl+Shift+C）は従来どおり「画面を画像として
        コピー」のまま。ドロップダウンには「選択範囲をコピー」と、コピーの
        透過を切り替える「透過背景でコピー」（`prefs.copy_transparent`）を持つ。

        **`self._copy_image_action.setMenu(...)` はしない。** QAction が `menu()` を
        持つと、Qt はそれを使う項目（編集メニューの「画面を画像としてコピー」も
        同じ QAction を共有している）を常にサブメニュー扱いにし、クリックしても
        `triggered` を出さなくなる（実測確認済み）。ここでは `self._copy_menu` に
        保持するだけにして、ヘッダーバー側の `QToolButton.setMenu()`（アクションとは
        独立なボタン専用メニュー）に付け替える（`_build_header_bar` 参照）。
        """
        copy_menu = QMenu(self)
        self._copy_region_menu_action = copy_menu.addAction(
            "選択範囲をコピー", self.copy_region_to_clipboard
        )
        self._copy_transparent_action = copy_menu.addAction("透過背景でコピー")
        self._copy_transparent_action.setCheckable(True)
        self._copy_transparent_action.setChecked(self.prefs.copy_transparent)
        self._copy_transparent_action.toggled.connect(self._on_copy_transparent_toggled)
        # メニューは起動時に1度しか組まれないため、`aboutToShow` で選択の有無に
        # 追従させないと「選択範囲をコピー」の有効/無効が無言の no-op になる。
        copy_menu.aboutToShow.connect(self._sync_copy_menu_enabled)
        self._copy_menu = copy_menu

    def _sync_copy_menu_enabled(self) -> None:
        """コピーボタンのドロップダウンの「選択範囲をコピー」を選択状態に追従させる。"""
        self._copy_region_menu_action.setEnabled(bool(self.scene.selected_objects()))

    def _on_copy_transparent_toggled(self, checked: bool) -> None:
        self.prefs.copy_transparent = checked
        update_prefs(copy_transparent=checked)

    def _connect_tool_changed(self) -> None:
        """`tool_manager.tool_changed`(§8) をヘッダーバーのツールボタンのチェック状態に反映する。

        プログラム的な `setChecked` は `toggled` のみを emit し、`set_tool` を
        呼ぶ `triggered` は emit しないためループしない。
        """
        self.tool_manager.tool_changed.connect(self._on_tool_changed)

    def _on_tool_changed(self, name: str) -> None:
        action = self._tool_actions.get(name)
        if action is not None:
            action.setChecked(True)

    # ------------------------------------------------------------------
    # 編集/オブジェクト操作（EditController に委譲。委譲メソッドはテスト互換のため
    # 同名で MainWindow に残す。本体は `app/ui/controllers/edit_controller.py`）
    # ------------------------------------------------------------------

    def copy_selection(self) -> None:
        self._edit.copy_selection()

    def copy_region_to_clipboard(self) -> None:
        """選択範囲だけを高DPI画像としてクリップボードへコピーする（項目7契約）。

        未選択なら何もコピーせず、ステータスバーに短く案内するだけの no-op にする
        （成功ダイアログを出さない UI 最小主義と対称に、失敗時もダイアログにしない）。
        `region.isEmpty()` も未選択と同じ扱いにする（面積 0 のオブジェクト単体選択時、
        `scene.render` の `source` が `QRectF.isNull()` 相当になり Qt が全体を
        source にフォールバックして「1px にシーン全体が潰れた画像」が黙って
        コピーされる事故を避けるため。レビュー所見対応）。
        """
        region = self._export.selected_region()
        if region is None or region.isEmpty():
            self.statusBar().showMessage("コピーする範囲を選択してください", 2000)
            return
        self._export.copy_region_to_clipboard(region)

    def paste_clipboard(self) -> None:
        self._edit.paste_clipboard()

    def duplicate_selection(self) -> None:
        self._edit.duplicate_selection()

    def bring_to_front(self) -> None:
        self._edit.bring_to_front()

    def send_to_back(self) -> None:
        self._edit.send_to_back()

    def align_selected(self, mode: str) -> None:
        self._edit.align_selected(mode)

    def distribute_selected(self, axis: str) -> None:
        self._edit.distribute_selected(axis)

    def group_selected(self) -> None:
        self._edit.group_selected()

    def ungroup_selected(self) -> None:
        self._edit.ungroup_selected()

    # ------------------------------------------------------------------
    # キャンバス右クリックメニュー（P3契約 §3.3）
    # ------------------------------------------------------------------

    def _topmost_object_at(self, scene_pos: QPointF) -> BaseObject | None:
        """`scene_pos` の最上位アイテムから、`obj` を持つ祖先まで遡って返す（無ければ None）。

        task2（2026-09-25）: ヒット判定そのものは `app.scene.hit.topmost_item_at`
        （`ToolManager._topmost_item_at` と共有する 1 実装）に委譲する。以前は
        ここだけが厳密な 1 点クエリ（`scene.items(scene_pos, ...)`）のままで、
        `ToolManager` 側は round2 finding #3 でデバイスpx矩形クエリへ移行して
        いたため、図形の縁ぎりぎりでは左クリック（select ツール）と右クリック
        メニューが別のオブジェクトを拾うことがあった。`context_menu_requested`
        は `scene_pos` しか運ばないので `event` は渡さない（`topmost_item_at` は
        その場合 `view.mapFromScene(scene_pos)` で近似する——`CanvasView.
        contextMenuEvent` 自身も `mapToScene(event.pos())` で作った scene_pos な
        ので、同じ丸めを往復するだけで左右のクエリが揃う）。
        解決した item がハンドルやオーバーレイ等 `.obj` を持たない子アイテムで
        あれば、`.obj` を持つ祖先まで遡る（`ToolManager` 側は現状これを行わない
        ため、ここでは明示的に対応する）。

        `button=None` を渡す（レビュー4巡目 finding #1。レビュー3巡目 finding #1
        時点の `button=Qt.MouseButton.RightButton` から変更）: `_HandleItem`
        （リサイズ/回転ハンドル）は `acceptedMouseButtons()` が既定の
        `LeftButton` のみで、`RightButton` を渡すとハンドル自体がヒット候補から
        除外されてしまい、`parentItem()` を辿ってオーナーへ戻る前にハンドルの
        下に重なった**別オブジェクト**へフォールスルーしていた（回転ハンドルが
        隣接オブジェクトに重なる配置・低ズームでリサイズハンドルの外側半分が
        隣接オブジェクトへはみ出す配置で発生。選択中のオブジェクトではなく
        たまたま下にあったオブジェクトに削除等のメニュー操作が効く）。
        `button=None` は `NoButton` の装飾専用 item（`HighlightItem` 等）だけを
        除外し、ハンドルはヒット候補に残る（`_accepts_button` 参照）ため、
        ハンドルへの右クリックは `owner_item`（ハンドルは親子ではなくトップレベルの
        最前面レイヤー item。要望3・2026-10-30）経由でオーナーへ解決される。
        """
        item = topmost_item_at(self.scene, scene_pos, button=None)
        while item is not None:
            obj = getattr(item, "obj", None)
            if obj is not None:
                return obj
            # ハンドルはトップレベル item（最前面レイヤー）で親を持たないので、親ではなく
            # 明示属性 `owner_item`（ハンドルの所有者 item。曲線ノード/crop のように
            # 所有者がオーバーレイなら、さらにその親を辿る）で持ち主へ戻る。
            owner_item = getattr(item, "owner_item", None)
            item = owner_item if owner_item is not None else item.parentItem()
        return None

    def _waypoint_at(self, scene_pos: QPointF) -> int | None:
        """`scene_pos` の最前面が経由点ハンドルなら、その経由点の番号。"""
        item = topmost_item_at(self.scene, scene_pos, button=None)
        name, _, index = str(getattr(item, "role", "")).partition(":")
        return int(index) if name == "waypoint" else None

    def _set_waypoints(self, obj: BaseObject, waypoints: list[list[float]], text: str) -> None:
        old = [list(p) for p in obj.waypoints]
        self.undo_stack.push(
            SetGeometryCommand(
                self.scene.document, obj, {"waypoints": waypoints}, {"waypoints": old}, text=text
            )
        )

    def _add_waypoint_actions(self, menu: QMenu, obj: BaseObject, index: int | None) -> None:
        if index is not None and index < len(obj.waypoints):
            rest = [list(p) for i, p in enumerate(obj.waypoints) if i != index]
            menu.addAction(
                "この経由点を削除", lambda: self._set_waypoints(obj, rest, "経由点を削除")
            )
        menu.addAction(
            "経由点をすべて削除",
            lambda: self._set_waypoints(obj, [], "経由点をすべて削除"),
        )
        menu.addSeparator()

    def _build_canvas_context_menu(
        self, *, hit_obj: BaseObject | None = None, waypoint: int | None = None
    ) -> QMenu:
        """右クリックメニューを exec 直前まで組み立てて返す（ヘッドレス検証のため分離）。

        `hit_obj` は右クリック位置の最上位オブジェクト。ロック済みのときだけ
        ロック項目が「ロック解除」になる（ロック中は選択できないため、選択では
        なく当たった対象で決める）。`waypoint` は右クリックした経由点の番号。
        """
        selected = self.scene.selected_objects()
        n = len(selected)
        has_group = any(obj.group_id is not None for obj in selected)
        has_clipboard = bool(self._clipboard)

        menu = QMenu(self)
        if n == 1 and getattr(selected[0], "waypoints", None):
            self._add_waypoint_actions(menu, selected[0], waypoint)
        menu.addAction("コピー", self.copy_selection).setEnabled(n >= 1)
        menu.addAction("貼付", self.paste_clipboard).setEnabled(has_clipboard)
        menu.addAction("複製", self.duplicate_selection).setEnabled(n >= 1)
        menu.addSeparator()
        # 画像としてのコピー（項目7契約・発見性の主要動線）。0 引数呼び出しにする
        # 理由は `_build_menus` の同種コメントを参照（`checked` の意図しない伝播回避）。
        menu.addAction("画面を画像としてコピー", lambda: self._export.copy_canvas_to_clipboard())
        menu.addAction("選択範囲を画像としてコピー", self.copy_region_to_clipboard).setEnabled(
            n >= 1
        )
        menu.addAction("削除", self.delete_selected).setEnabled(n >= 1)
        menu.addSeparator()
        menu.addAction("前面へ", self.bring_to_front).setEnabled(n >= 1)
        menu.addAction("一つ前へ", self._edit.bring_forward).setEnabled(n >= 1)
        menu.addAction("一つ後ろへ", self._edit.send_backward).setEnabled(n >= 1)
        menu.addAction("背面へ", self.send_to_back).setEnabled(n >= 1)
        menu.addSeparator()

        align_menu = menu.addMenu("整列")
        align_menu.menuAction().setEnabled(n >= 2)
        align_menu.addAction("左揃え", lambda: self.align_selected("left"))
        align_menu.addAction("右揃え", lambda: self.align_selected("right"))
        align_menu.addAction("上揃え", lambda: self.align_selected("top"))
        align_menu.addAction("下揃え", lambda: self.align_selected("bottom"))
        align_menu.addAction("水平方向中央揃え", lambda: self.align_selected("center_h"))
        align_menu.addAction("垂直方向中央揃え", lambda: self.align_selected("center_v"))

        distribute_menu = menu.addMenu("分布")
        distribute_menu.menuAction().setEnabled(n >= 3)
        distribute_menu.addAction("水平方向に分布", lambda: self.distribute_selected("h"))
        distribute_menu.addAction("垂直方向に分布", lambda: self.distribute_selected("v"))

        menu.addSeparator()
        menu.addAction("グループ化", self.group_selected).setEnabled(n >= 2)
        menu.addAction("グループ解除", self.ungroup_selected).setEnabled(has_group)

        menu.addSeparator()
        if hit_obj is not None and hit_obj.locked:
            menu.addAction("ロック解除", lambda: self._unlock_object(hit_obj))
        else:
            menu.addAction("ロック", lambda: self._lock_selected()).setEnabled(n >= 1)

        menu.addSeparator()
        menu.addAction("全体表示", lambda: self.view.fit_to_artboard())
        return menu

    def _on_tool_action(self, name: str) -> None:
        """ツールのキー/ボタン。左ボタンを押している間の同じツールの再指定は何もしない。

        `set_tool` は押下中の切替でドラッグと下書きを破棄するので、引いている最中に
        同じキーを打つ（実 X では自動リピートが打鍵に化けることもある）と消えてしまう。
        """
        same = name == self.tool_manager.current_tool()
        if same and QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            return
        self.tool_manager.set_tool(name)

    def _show_canvas_context_menu(self, scene_pos: QPointF, global_pos: QPoint) -> None:
        """キャンバス右クリックメニューを表示する。

        右クリック位置の最上位オブジェクトが未選択なら、それだけを選択してから
        メニューを出す（標準挙動）。既に選択済み（複数選択の一部を含む）ならそのまま。

        「入っている」グループ（`scene.entered_group_id()`）の別メンバーを未選択の
        まま右クリックしたときは `select_exactly` でそのメンバーだけを選ぶ
        （左クリックと同じ挙動、グループ内個別編集契約 §F-2）。それ以外は従来どおり
        `clearSelection()` + `setSelected(True)`。この分岐が無いと
        `clearSelection()` が同期発火する `_expand_group_selection` によって
        「入っている」状態が（選択が一時的に空になったことで）自動解除され、続く
        `setSelected(True)` は「入っていない」状態からの選択としてグループ全体へ
        展開されてしまう——右クリックだけが左クリックと違うふるまいになり、
        削除/複製がそのメンバー1個ではなくグループ全体に効いてしまっていた
        （findings #7/#11）。
        """
        obj = self._topmost_object_at(scene_pos)
        if obj is not None:
            currently_selected = self.scene.selected_objects()
            if obj not in currently_selected:
                entered = self.scene.entered_group_id()
                if entered is not None and obj.group_id == entered and not obj.locked:
                    self.scene.select_exactly([obj])
                else:
                    item = self.scene.item_for(obj)
                    self.scene.clearSelection()
                    if item is not None:
                        item.setSelected(True)
        # hit_obj はロック済みのときだけ渡す（引数なしでビルダーを差し替えるテストがある）。
        waypoint = self._waypoint_at(scene_pos)
        if waypoint is not None:
            menu = self._build_canvas_context_menu(waypoint=waypoint)
        elif obj is not None and obj.locked:
            menu = self._build_canvas_context_menu(hit_obj=obj)
        else:
            menu = self._build_canvas_context_menu()
        menu.exec(global_pos)
        # 右 release はメニューが受け取るので、押した item に Qt のグラブが残る。
        # 残すと次の press がその item へ配られる。`ungrabMouse` だと Qt が「最後に掴んだ
        # item」を覚えたままになり、作図ツールで次のダブルクリックが編集を開かない。
        if self.scene.mouseGrabberItem() is not None:
            self.view.end_qt_press()

    def _lock_selected(self) -> None:
        """選択中の全オブジェクトをロックする（何個でも 1 undo）。"""
        # 最初のロックで選択が外れ始めるので、push の前に対象を確定しておく。
        objs = self.scene.selected_objects()
        if not objs:
            return
        self.undo_stack.beginMacro("ロック")
        try:
            for obj in objs:
                self.undo_stack.push(
                    SetPropertyCommand(
                        self.scene.document, obj, "locked", True, False, mergeable=False
                    )
                )
        finally:
            self.undo_stack.endMacro()

    def _unlock_object(self, obj: BaseObject) -> None:
        """`obj` 1 個のロックを解除して選択する（選択は undo 対象外）。"""
        self.undo_stack.push(
            SetPropertyCommand(
                self.scene.document,
                obj,
                "locked",
                False,
                True,
                text="ロック解除",
                mergeable=False,
            )
        )
        self.scene.select_exactly([obj])

    # ------------------------------------------------------------------
    # アートボード設定（P2契約 §5・M7契約 §9物理サイズプリセット）
    # ------------------------------------------------------------------

    def open_artboard_settings(self) -> None:
        """選択を解除して `PropertyPanel` を artboard モードへ切り替える。

        旧実装はモーダルダイアログ（`ArtboardDialog`）を開いていたが、P2 で
        プロパティパネルが「未選択時はアートボード設定フォーム」を表示する
        artboard モードを持つようになったため、ここでは選択解除だけ行えばよい
        （メソッド名はメニュー項目/テスト互換のため維持する）。
        """
        self.scene.clearSelection()

    # ------------------------------------------------------------------
    # 環境設定（B契約 §B-2）
    # ------------------------------------------------------------------

    def open_preferences(self) -> None:
        """環境設定ダイアログを開き、OK なら実行時反映してから保存する。

        `self.prefs` は `ToolManager`/`ExportController` が同一オブジェクトの
        参照を保持しているため、差し替えず中身だけ更新する（`_update_prefs_in_place`）。
        アートボード既定・新規オブジェクト既定は次回作成分から効くだけで、
        現在のドキュメントには一切触れない。

        - **sticky defaults のリセット**（所見）: `ToolManager._style_memory` は
          同種オブジェクトを一度でも作っていると、以後ずっと環境設定の既定値を
          上書きし続けてしまう。新規作成の既定に関わるフィールドが実際に変わった
          ときだけ `clear_style_memory()` を呼び、「設定を変えた直後の新規作成は
          変更後の値になる」を成立させる。
        - **実行時反映を保存より先に行う**（所見）: 保存（ディスク I/O）は失敗し得る
          が、パレットスウォッチ/自動保存間隔の反映はメモリ内操作なので失敗しない。
          先に保存していた従来の並びだと、保存失敗時に「OK を押したのに何も
          反映されない」が起き得た。
        - **保存はフィールド単位でマージ**（`update_prefs`、所見）: `self.prefs` を
          丸ごと `save_prefs` すると、ウィンドウジオメトリ等をこのインスタンスが
          読み込んだ後に他インスタンス（§15 のヘッドレス常駐等）が保存した分を
          後勝ちで消してしまう。ダイアログが実際に編集するフィールドだけを
          ディスクの最新値へ重ね書きする。
        - **数式フォントセット**（項目6-wiring契約）: `_update_prefs_in_place` は
          `self.prefs` の中身を丸ごと差し替えるため、比較は**その前**に行う。
          変わっていれば `set_math_fontset` でプロセス全体の現在値を切り替え、
          既存の math item を `_refresh_math_rendering()` で再描画する。モデルは
          一切書き換えない（undo エントリを作らない）。
        """
        dialog = PrefsDialog(self.prefs, on_register_styles=self._register_palette_styles)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_prefs = dialog.edited_prefs()
        defaults_changed = any(
            getattr(self.prefs, key) != getattr(new_prefs, key)
            for key in _CREATION_DEFAULT_PREF_KEYS
        )
        fontset_changed = new_prefs.math_fontset != self.prefs.math_fontset
        self._update_prefs_in_place(new_prefs)
        if defaults_changed:
            self.tool_manager.clear_style_memory()
        if fontset_changed:
            set_math_fontset(self.prefs.math_fontset)
            self._refresh_math_rendering()
        self.property_panel.refresh_palette()
        self.mask_edit_panel.refresh_palette()
        self._configure_autosave_timer()
        update_prefs(**{name: getattr(self.prefs, name) for name in _PREFS_DIALOG_FIELDS})

    def _refresh_math_rendering(self) -> None:
        """数式フォントセットの変更後、既存の math item のレンダラを作り直す。

        環境設定の変更は `DocumentListener` の通知を一切出さないため、
        `sync_from_model` 経由では再描画されない。`scene.items()` を走査し
        `invalidate_render_cache`（`MathItem` のみが持つ）をダックタイピングで
        呼ぶ（他の型の item には存在しないため `getattr` で静かに無視する）。
        モデルは触らない（環境設定は現在のドキュメントに触れないという既存契約）。
        """
        for item in self.scene.items():
            invalidate = getattr(item, "invalidate_render_cache", None)
            if callable(invalidate):
                invalidate()

    def _update_prefs_in_place(self, new_prefs: Preferences) -> None:
        """`self.prefs` の中身を `new_prefs` の値で丸ごと置き換える（参照は保つ）。

        `ToolManager.prefs` / `ExportController.prefs` はコンストラクタで
        `self.prefs` と同じオブジェクトを受け取っているため、参照自体を
        差し替えると配線し直しが要る。フィールドを書き換えるだけなら、
        既存の参照経由で即座に新しい値が見える。
        """
        for field in dataclasses.fields(Preferences):
            setattr(self.prefs, field.name, getattr(new_prefs, field.name))

    def _register_palette_styles(self, palette: Palette) -> None:
        """`palette_style_bundles` を `document.styles` にマージし、1 undo ステップで push する。

        `PrefsDialog` の「このプロジェクトに styles として登録」ボタンから呼ばれる
        コールバック。既存の同名キー（同じパレットを登録し直した場合等）は上書きする。
        マージ結果が既存の `document.styles` と完全一致する（＝既に登録済みで
        ボタンを再度押しただけ）なら push しない（所見: 空コマンドでも undo
        スタックに積むと、ダイアログを閉じて Ctrl+Z したときに「図は何も
        変わらないのに 1 手取り消される」という一見壊れた挙動になる）。
        """
        document = self.scene.document
        old_styles = {name: dict(values) for name, values in document.styles.items()}
        new_styles = dict(old_styles)
        new_styles.update(palette_style_bundles(palette))
        if new_styles == old_styles:
            return
        text = f"パレット登録 ({palette.name})"
        self.undo_stack.push(SetStylesCommand(document, new_styles, old_styles, text=text))

    def _on_grid_toggled(self, checked: bool) -> None:
        self._edit.toggle_grid(checked)
        self.prefs.grid_visible = checked
        # フィールド単位のマージ保存（`update_prefs`）。`self.prefs` を丸ごと
        # 保存すると、他プロセスが更新した無関係なフィールドを後勝ちで消し得る
        # （所見）。`save_prefs`/`update_prefs` は書き込み失敗時も例外を出さず
        # `warnings.warn` するだけなので、ここで try/except は不要。
        update_prefs(grid_visible=checked)

    def _on_snap_toggled(self, checked: bool) -> None:
        self._edit.toggle_snap(checked)
        self.prefs.snap_enabled = checked
        update_prefs(snap_enabled=checked)

    # ------------------------------------------------------------------
    # 自動保存（§9.6・M7契約 §9、間隔は環境設定 B契約 §B-2）
    # ------------------------------------------------------------------

    def _configure_autosave_timer(self) -> None:
        """`prefs.autosave_interval_s` に合わせてタイマーを設定する（0 なら停止）。"""
        interval_s = self.prefs.autosave_interval_s
        if interval_s <= 0:
            self._autosave_timer.stop()
            return
        self._autosave_timer.setInterval(interval_s * 1000)
        self._autosave_timer.start()

    def _temp_autosave_path(self) -> str:
        """project_dir 未設定時の一時領域(§9)。同一プロセス内で使い回す。

        本体は `ProjectIOController.temp_autosave_path()`。
        """
        return self._project_io.temp_autosave_path()

    def _autosave(self) -> None:
        """project_dir があれば project.json を保存し、常に autosave ファイルを書く。

        本体は `ProjectIOController.autosave()`（§9.6）。
        """
        self._project_io.autosave()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        # 先にサーバを止める。終了処理の途中（Qt が半分壊れた状態）で外部からの
        # リクエストが走らないようにするため。
        self.stop_agent_server()
        self._autosave()
        # ウィンドウジオメトリを環境設定へ記憶する（B契約 §B-2、自動記憶）。
        # 最大化中は `geometry()` が画面いっぱいの座標を返すため、次回はその
        # まま「画面いっぱいの非最大化ウィンドウ」で起動してしまう。
        # `normalGeometry()`（最大化前の通常状態のジオメトリ）を保存すれば、
        # スキーマ（`window_geometry: [x,y,w,h]`）を変えずにこの実害を防げる
        # （所見。最大化フラグ自体は保存しないので、次回はその正常サイズの
        # 非最大化ウィンドウで開く——現状の「最大化状態は復元しない」という
        # 契約上の制限はそのまま）。
        geo = self.normalGeometry() if self.isMaximized() else self.geometry()
        self.prefs.window_geometry = [geo.x(), geo.y(), geo.width(), geo.height()]
        # フィールド単位のマージ保存（`update_prefs`、上記 `_on_grid_toggled` と
        # 同じ理由）。書き込み失敗は `warnings.warn` に留まるため、終了処理
        # （`super().closeEvent(event)`）の手前で例外が飛ぶことはない。
        update_prefs(window_geometry=self.prefs.window_geometry)
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # エージェント制御サーバ（§15）
    # ------------------------------------------------------------------

    def start_agent_server(self, socket_path: str | None = None, exec_enabled: bool = True) -> bool:
        """Unix ドメインソケットで待ち受けを開始する。成功で True。

        `main.py` から起動時に呼ぶ。テストや `--no-agent-server` では呼ばれない
        ので、`MainWindow()` を作っただけではソケットを一切作らない。
        """
        from app.agent.host import AgentHost

        if self.agent_host is not None and self.agent_host.is_listening():
            return True
        self._agent_exec_enabled = exec_enabled
        host = AgentHost(self, socket_path=socket_path, exec_enabled=exec_enabled)
        if not host.start():
            _LOGGER.warning("エージェント制御サーバを開始できませんでした: %s", host.last_error())
            self._agent_indicator.setText("agent: ✕")
            self._agent_indicator.setToolTip(f"エージェント制御サーバ: {host.last_error()}")
            return False
        host.activity.connect(self._on_agent_activity)
        host.clients_changed.connect(self._on_agent_clients_changed)
        self.agent_host = host
        self._on_agent_clients_changed(0)
        _LOGGER.info("エージェント制御サーバ: %s", host.socket_path)
        return True

    def stop_agent_server(self) -> None:
        if self.agent_host is not None:
            self.agent_host.stop()
            self.agent_host = None
            self._agent_indicator.setText("")

    def _on_agent_clients_changed(self, count: int) -> None:
        """接続状態インジケータ（メニュー項目は増やさない、§15 の UI 方針）。"""
        host = self.agent_host
        if host is None:
            self._agent_indicator.setText("")
            return
        self._agent_indicator.setText("agent ●" if count else "agent ○")
        self._agent_indicator.setToolTip(
            f"エージェント制御サーバ: {host.socket_path}\n接続中のクライアント: {count}"
        )

    def _on_agent_activity(self, text: str) -> None:
        """直近のエージェント操作を数秒だけ表示する（人間が仕業を目で追えるように）。"""
        # crop / mask モードのヒントを上書きしない。
        if (
            self.scene.active_crop_item() is not None
            or self.scene.active_mask_session() is not None
        ):
            return
        self.statusBar().showMessage(text)
        self._agent_message_timer.start()

    def _clear_agent_message(self) -> None:
        if self.scene.active_crop_item() is None and self.scene.active_mask_session() is None:
            self.statusBar().clearMessage()

    # ------------------------------------------------------------------
    # File: new / open / save / save as（ProjectIOController に委譲）
    # ------------------------------------------------------------------

    def new_project(self) -> None:
        self._project_io.new_project()

    def open_project(self) -> None:
        self._project_io.open_project()

    def save_project(self) -> None:
        self._project_io.save_project()

    def save_project_as(self) -> None:
        self._project_io.save_project_as()

    # ------------------------------------------------------------------
    # File: 画像を取り込み（M2 契約 §4、ImageImportController に委譲。委譲メソッドは
    # テスト互換のため同名で MainWindow に残す。本体は
    # `app/ui/controllers/image_import.py`）
    # ------------------------------------------------------------------

    def import_image_action(self) -> None:
        self._image_import.import_image_action()

    def _import_dropped_images(self, paths: list[str], scene_pos: QPointF) -> None:
        self._image_import._import_dropped_images(paths, scene_pos)

    # ------------------------------------------------------------------
    # Edit: 削除（Delete キー / M6契約 §7、EditController に委譲）
    # ------------------------------------------------------------------

    def delete_selected(self) -> None:
        # ノード編集中の Del はノード編集の操作対象（ハンドル等）へ向けたものでは
        # なくオブジェクト削除に直結してしまうため、編集中はここで無視する
        # （誤爆防止。crop/mask は Delete キーの直接ハンドラを持たないため対称の
        # ガードは不要）。
        if self.scene.active_node_edit_item() is not None:
            return
        # テキストのインプレース編集中も同様に Del を無視する（編集用の Delete
        # キー入力に向けたものであり、オブジェクト削除ではない。ガードは
        # ShortcutOverride（第一防衛線、担当B）に次ぐ第二防衛線。`active_text_edit_item`
        # は CanvasScene 側の追加 API のため、未実装の scene でも壊れないよう
        # ダックタイピングで判定する。
        text_edit_getter = getattr(self.scene, "active_text_edit_item", None)
        if callable(text_edit_getter) and text_edit_getter() is not None:
            return
        self._edit.delete_selected()

    def _on_crop_mode_changed(self, active: bool) -> None:
        """crop モードの開始/終了に合わせてステータスバーの操作ヒントを出し入れする。"""
        if active:
            self.statusBar().showMessage(
                "クロップ: ハンドルで調整 / Enter か外側クリックで確定 / Esc でキャンセル"
            )
        else:
            self.statusBar().clearMessage()

    def _on_mask_mode_changed(self, active: bool) -> None:
        """SAM3 マスク編集モードの開始/終了に合わせてステータスバーの操作ヒントを出し入れする。"""
        if active:
            self.statusBar().showMessage(
                "SAM3 マスク: 左ドラッグ=正例 / 右ドラッグ=負例 / クリック=採否・ボックス削除"
                " / Enter か外側クリックで確定 / Esc でキャンセル"
            )
        else:
            self.statusBar().clearMessage()

    def _on_node_edit_mode_changed(self, active: bool) -> None:
        """曲線ノード編集モードの開始/終了に合わせてステータスバーの操作ヒントを出し入れする。"""
        if active:
            self.statusBar().showMessage(
                "ノード編集: ドラッグで移動 / 曲線上クリックで追加 / ノード右クリックで削除"
                " / Enter か外側クリックで確定 / Esc でキャンセル"
            )
        else:
            self.statusBar().clearMessage()

    def _on_text_edit_mode_changed(self, active: bool) -> None:
        """テキストのインプレース編集モードの開始/終了に合わせてステータスバーの操作ヒントを出し入れする。"""
        if active:
            self.statusBar().showMessage(
                "テキスト編集: Ctrl+Enter か外側クリックで確定 / Esc でキャンセル / Enter は改行"
            )
        else:
            self.statusBar().clearMessage()

    # ------------------------------------------------------------------
    # ドキュメント差し替え（open/new 時）
    # ------------------------------------------------------------------

    def _replace_document(self, document: Document) -> None:
        """新しい Document でシーン/ツール/パネルを再構築する（クラッシュしないこと）。

        Document 変更通知（Stage A/B）導入により、scene/view/tool_manager/panels の
        インスタンスは再生成せず、`CanvasScene.set_document()`（内部で listener の
        張り替えと item の再構築を行う）に一本化する。scene インスタンスが同一で
        あり続けるため、view への `setScene` 再設定・tool_manager の再生成・
        パネルの `QDockWidget.setWidget()` 再設定・`_connect_tool_changed()` の
        再接続はいずれも不要になった（scene/tool_manager/panels が保持する既存の
        signal 接続がそのまま有効なため）。旧実装が行っていた `deleteLater()` に
        よる旧インスタンス破棄も、新規インスタンスを作らないため不要になった。
        """
        self.undo_stack.clear()
        self.scene.set_document(document)
        self._update_artboard_label()

        self.layer_panel.refresh()
        self.property_panel.on_selection_changed()

        # tool_manager が保持し得る描画途中のプレビュー/フリーハンド軌跡等を破棄し、
        # select ツールへ戻す（set_tool の実装がキャンセル処理を兼ねる）。ヘッダー
        # バーのツールボタンのチェック状態は、他ツールから select への遷移では
        # tool_changed → _on_tool_changed（QActionGroup の排他制御で他ボタンも
        # 自動的に外れる）で追従するが、既に select だった場合は signal が
        # 発火しない（`tool_changed` は変化時のみ emit）ため、明示的に再同期する。
        self.tool_manager.set_tool("select")
        for name, action in self._tool_actions.items():
            action.setChecked(name == "select")
