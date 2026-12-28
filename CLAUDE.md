# CLAUDE.md — charta（単ページ・ベクター作図ツール、研究図向けローカル PowerPoint）

このファイルは Claude Code が **charta**（すべて小文字表記）を実装するための設計書である。実装時はこの文書を最優先の仕様とし、迷ったら「## 設計原則」に立ち返ること。

> **名称について**: 本ソフトの名前は `charta`（常に小文字）。ラテン語 *charta*「一枚の紙」に由来し、そこから英語 chart（図表）や日本語「カルタ」が派生した。単ページのキャンバス＝一枚の紙、その上に研究用の図（chart）を作る、というコンセプトを表す。パッケージ名・実行名・表示名すべてで `charta` を小文字統一で用いること（文頭でも大文字化しない）。

---

## 1. プロジェクト概要

**charta** は、技術・研究スライド／論文に載せる図を作成する、**単ページのローカル作図ソフト**。目標イメージは「1 ページ分だけの PowerPoint」。画像を取り込み、その上に矢印・図形・テキスト・数式で注釈を付け、各オブジェクトのプロパティを後から編集でき、出版品質のベクター形式で書き出せることを主眼とする。

- 対象 OS: Ubuntu 24.04（Python 3.12.3 が標準。検証済み）
- 利用者: 単一ユーザー、`python main.py`（または `uv run`）で起動する dev 実行のみ。パッケージ配布は不要。
- 最重要の価値: **出力画質**。画面表示の綺麗さより、SVG/PDF 出力がベクターとして正しく劣化なく出ることを最優先する。

---

## 2. 設計原則（実装判断の指針）

1. **保持モード（retained mode）のシーングラフ**を採用する。
   - 用語定義: すべてのオブジェクトを消えない構造化データ（`Document` 内のオブジェクトリスト）として保持し、プロパティを書き換えると再描画される方式。「後から編集」要件の根幹。
2. **描画・変形・当たり判定は Qt（C++ ネイティブ）に委譲する。** Python 側で毎フレームのループや大量点の座標計算を書かない。重い数値処理は必ず NumPy / `QPainterPath` などのネイティブ実装に渡す。
   - 注釈（速度に関する事実）: PySide6 の描画は Qt の C++ エンジンが処理するため、単ページ・数百オブジェクト規模で Python の実行速度は実質ボトルネックにならない。遅くなるのは「Python の for ループで 1 点ずつ処理する」設計にした場合であり、これは回避可能。
3. **モデルとビューを分離する。** データモデル（`model/`）は Qt 描画に依存しないプレーンな Python データ構造とし、シリアライズ（保存）とアンドゥの単一の真実源（single source of truth）にする。`QGraphicsItem` はモデルを描画・編集するためのビュー層に過ぎない。
4. **エクスポートはモデルから行う。** 後述の Qt 制約により、`QGraphicsScene` を直接 `QSvgGenerator` に流す方式は品質問題を起こす。SVG はモデルから自前シリアライズする（「## 8. エクスポート」参照）。

---

## 3. 技術スタックと依存

### コア（必須）
- **Python 3.12**
- **PySide6**（Qt6 系公式 Python バインディング）。中核は `QGraphicsScene` / `QGraphicsView` / `QGraphicsItem` 群。
- **依存管理: `uv`**（高速な仮想環境・依存解決）。`pyproject.toml` で管理。

### AI 機能（任意・SAM3 選択的マスキングのみ）
- **SAM3 選択的マスキング**（2026-07-27 に正式スコープ化。「## 9.5」参照）: transformers の `facebook/sam3`（`Sam3Model`+`Sam3Processor`）で対象物をセグメンテーションし、対象外領域を指定色+指定不透明度で覆う／透明化（切り取り）する。
  - 依存はオプション dependency-group **`sam`**（torch cu128 / torchvision / transformers / accelerate）。導入は `uv sync --group sam`。**素の `uv sync`（および `--group` を並べ忘れた sync）は sam / agent グループを venv から削除する**ので注意。両方要るなら `uv sync --group dev --group sam --group agent`。
  - `app/ai/` は torch/transformers を**関数内遅延 import**し、未導入時は `is_available()` が False → メニューをグレーアウトして本体は従来どおり起動する。
  - `facebook/sam3` は gated モデル（HF アカウントでのアクセス承認 + `hf auth login` が必要）。
- 自動背景除去（rembg 等のワンクリック全自動系）は **2026-07-23 に削除済み・スコープ外のまま**。専用の外部ツールの方が高品質なため、本ソフトには持たない（「## 12」参照）。

### 数式（必須）
- **matplotlib**: `mathtext` 機能で LaTeX 数式サブセットを描画。LaTeX 本体のインストール不要。SVG バックエンドで数式を SVG 化する。
  - 用語定義: **mathtext** = matplotlib 内蔵の、LaTeX 記法の一部を LaTeX を使わず描画する機能。
  - 制約（事実）: mathtext は LaTeX 完全互換ではない。`\usepackage` 系・任意マクロは不可。分数・上下付き・ギリシャ文字・総和・積分・行列など一般的な数式はカバー。将来 `usetex=True`（LaTeX 本体呼び出し）へ切替可能な抽象化を設けておく。

---

## 4. Qt の検証済み制約（実装前に必読）

Qt 公式ドキュメント・フォーラムで確認した、エクスポート品質に直結する事実。これらを踏まえて「## 8. エクスポート」を実装すること。

| 事項 | 挙動（事実） | 実装上の対応 |
|---|---|---|
| PDF 出力（`QPrinter(HighResolution)` + `PdfFormat`）に `scene.render(painter)` | ベクター図形はベクター保持。`QGraphicsSvgItem`（数式）もベクターで出力される | **PDF は `scene.render()` 方式でよい**（最も堅牢なベクター出力） |
| SVG 出力（`QSvgGenerator`）に `scene.render(painter)` | 単純図形はベクター化されるが、`QGraphicsSvgItem` はラスター化、`QPixmap` 画像は欠落/ラスター化、テキストのフォントが Arial に置換される | **SVG は `scene.render()` を使わず、モデルから自前シリアライズする** |
| テキストのベクター化 | `QPainterPath.addText()`＋`QFont.ForceOutline` でグリフをベクターパス化可能 | エクスポート時のテキストのアウトライン化に使用 |
| 画像の SVG 埋め込み | Qt の自動出力は不安定 | 自前 SVG シリアライザで `<image>` 要素に Base64 埋め込みする |

> 注釈（批判的観点）: 上記の SVG 制約は Qt バージョンにより挙動が変わる可能性がある（フォーラム報告は複数バージョンにまたがる）。自前シリアライザ方式にすることで Qt のバージョン差の影響を受けにくくなる、という設計上の保険でもある。PDF については公式に確立した経路なので `scene.render()` を信頼してよい。

---

## 5. アプリのディレクトリ構成

実装済みのため実構成はリポジトリ自体を参照する（`app/` 配下: model / graphics / scene / tools / commands / panels / export / math / ui / agent / ai / `prefs.py`）。層の依存規約（`model/`・`graphics/` の Qt 非依存等）は「## 13. コーディング規約・注意」を参照。

用語定義: **コマンドパターン** = ユーザー操作を「実行/取り消しができるオブジェクト（コマンド）」として表現し、履歴スタックで管理する設計。Qt では `QUndoStack` / `QUndoCommand` を使う。

---

## 6. プロジェクトファイル形式（ディレクトリ管理）

プロジェクトは 1 ディレクトリ。元画像とメタデータを内包する。

```
myproject/
├── project.json     # シーングラフ本体（全オブジェクト・プロパティ）
├── assets/          # 取り込んだ元画像を複製保管（原寸）
│   ├── img_001.png
│   └── img_002.jpg
└── exports/         # 書き出した SVG/PDF/PNG（任意）
```

- `project.json` は画像を `assets/<相対パス>` で参照する（Base64 埋め込みはしない。軽量・差し替え容易・Git 可搬）。
- 画像取り込み時、元ファイルを `assets/` に複製し、以後はそのコピーを参照する（外部ファイルの移動・削除に影響されない）。
- 読み込みでは、float のフィールドが有限の数でない値（null・文字列・NaN・真偽値）なら既定値にし、オブジェクトごとに
  id とキー名を 1 回警告する（`BaseObject._from_dict_own`。2026-12-28。手で書き換えたファイルで PNG / SVG の書き出しが
  例外になり、画面が壊れていた）。一覧のフィールド（`p1` / `points` など）とアートボードの数値は対象外。
- **project.json と autosave は、一時ファイルに書いてから差し替える**（`serialize.write_project_json`。全体を符号化 → 同じ
  ディレクトリの一時ファイル → fsync → `os.replace`。2026-12-28）。以前は開いたファイルへ直接書いていたので、書き出しの途中の
  失敗（保存できない文字など）で、それまでの project.json が壊れた。保存先のディレクトリに書き込み権限が要る。有効な文書の
  保存結果は 1 バイトも変わらない。project JSON を書く経路を増やすときはこの関数を通す。

### project.json スキーマ（トップレベル）
```json
{
  "version": 1,
  "artboard": {
    "width_px": 1920,
    "height_px": 1080,
    "physical": { "width_mm": 170.0, "target_dpi": 300 },
    "background": "#FFFFFF"
  },
  "objects": [ /* 下記オブジェクト定義の配列。配列順 = z順（後ろほど前面） */ ],
  "styles": { /* 名前付きスタイル登録（apply_style の save_as）。空なら省略される */ },
  "next_id": 42
}
```

- 用語定義: **DPI**（dots per inch）= 1 インチあたりの画素数。ラスター出力の解像度。物理サイズ(mm) × target_dpi でピクセル寸法が決まる。
- 注釈（研究図での有用性・事実）: 論文の 1 カラム幅は誌によって異なる（多くは 80〜90mm 前後）。`physical.width_mm` を持たせることで入稿寸法に合わせやすい。プリセットを設けるとよい。

---

## 7. データモデル（実装の中核）

全オブジェクトは共通の基底フィールドを持ち、種別ごとに固有フィールドを追加する。`model/objects.py` に Python の `@dataclass` として定義し、`to_dict()` / `from_dict()` を持たせる。

### 7.1 共通フィールド（全オブジェクト）
| フィールド | 型 | 説明 |
|---|---|---|
| `id` | int | 一意 ID |
| `type` | str | "image" / "rect" / "ellipse" / "line" / "arrow" / "freehand" / "text" / "math" / "connector" / "curve" / "grid" |
| `name` | str | レイヤーパネル表示名 |
| `x`, `y` | float | アートボード座標（オブジェクト原点） |
| `width`, `height` | float | バウンディングサイズ |
| `rotation` | float | 回転角（度） |
| `opacity` | float | 0.0–1.0 |
| `z` | int | 重なり順（配列順と同期） |
| `locked` | bool | 編集ロック |
| `visible` | bool | 表示/非表示 |
| `group_id` | int or null | 所属グループの ID。null（既定）はグループなし（§9.1a） |

### 7.2 種別固有フィールド

**image**
| フィールド | 型 | 説明 |
|---|---|---|
| `src` | str | `assets/` 相対パス |
| `crop` | [x,y,w,h] or null | クロップ矩形（元画像座標） |
| `brightness`, `contrast` | float | 表示補正（-1.0–1.0、0が原画） |
| `has_alpha` | bool | アルファ付き画像か（メタデータ） |
| `mask_src` | str or null | SAM3 マスク PNG の `assets/` 相対パス（mode "L"、**crop 前の元画像座標・同一寸法**。255=対象物（見せる）/0=対象外（覆う）。null=マスクなし） |
| `mask_color` | str or null | 対象外領域の覆い色 `#RRGGBB`。**null=透明=切り取り**（対象外の alpha を落とす） |
| `mask_opacity` | float | 覆い強度 0.0–1.0（切り取り時は透明化の強さ） |
| `mask_enabled` | bool | マスクの一時 ON/OFF（`mask_src` を保持したまま無効化） |
| `mask_prompt` | str | 最後に使ったテキストプロンプト（マスク再編集時の初期値。空可） |

**rect / ellipse**（塗り+線を持つ図形）
| フィールド | 型 | 説明 |
|---|---|---|
| `fill` | str or null | 塗り色 `#RRGGBB` / null=透明。**既定 `DEFAULT_SHAPE_FILL`（`#D9D9D9`）**（2026-09-25 要望9） |
| `stroke` | str or null | 線色。**null=線なし**（`fill` の塗りなしと対称。2026-08-21 項目12）。**既定 null**（2026-09-25 要望9） |
| `stroke_width` | float | 線幅。**0 も線なし**（画面・SVG ともに描かない。判定は `app/graphics/strokes.is_stroked` に一本化） |
| `dash` | str | "solid"/"dash"/"dot" |
| `corner_radius` | float | rect のみ・角丸半径 |

> 注釈（既定値・2026-09-25 ユーザー決定）: rect/ellipse の既定は「**線なし＋薄いグレー塗り**」。
> 線なし（stroke=null）と塗りなし（fill=null）の両立は新規図形を完全に不可視にするため、塗りを
> 既定で持たせた。既定は dataclass 側に置く（人間のツールとエージェントの `create_objects` が同じ
> 既定を使う。§9.3 の routing と同じ理由で tool_manager だけを変えない）。新規矩形は不透明なので、
> 画像の上に枠だけを描くときは塗りを「なし」にする。**curve は対象外**（開曲線が塗りの塊になる
> ため、従来どおり黒線・塗りなし）。環境設定の「新規図形の初期色」は **dataclass 既定が null の
> フィールドを色で埋めない**（`ToolManager._apply_pref_defaults`）ので rect/ellipse には効かない。
> 旧 project.json は fill/stroke を明示保存しているので見た目は変わらない。

> 注釈: line/arrow/freehand/connector の `stroke` は非 null（`str`）のまま。線そのものが
> 実体のオブジェクトを不可視にすると「削除すべきものが図に残る」だけになるため
> （`visible` と `stroke_width=0` に既に「線を消す」語彙がある）。curve は rect/ellipse と
> 同型（§7.2 curve の行を参照。`str or null`）。

**line / arrow**
| フィールド | 型 | 説明 |
|---|---|---|
| `p1`, `p2` | [x,y] | 始点・終点（回転はこの2点で表現、rotation は使わない）。**接着中（`pN_id` が非 null）は「最後に画面に出ていた座標」のキャッシュに過ぎない**。実効座標は `routing.line_endpoints_from_model` が毎回解き直す（下記・§9.3 参照） |
| `p1_id`, `p2_id` | int or null | 接着先オブジェクト ID。null なら固定端点（コネクタの `source_id`/`target_id` と同型。項目8・2026-08-21 追加） |
| `p1_anchor`, `p2_anchor` | str | 接着先のアンカー名。"start"/"center"/"end"（直線/矢印）または箱型9点 + "nearest"（コネクタの `source_anchor`/`target_anchor` と同型） |
| `stroke`, `stroke_width`, `dash` | — | 線プロパティ |
| `arrow_start`, `arrow_end` | str | 矢じり形状 "none"/"triangle"/"open"/"circle"/"bar"（**bar = 抑制を表す T 字**。2026-12-25 追加）。型名 `arrow` で新規に作ると `arrow_end` の既定は "triangle"（`new_object`。2026-12-28。以前はエージェントが作る arrow に矢じりが無かった）。`line` は "none" |
| `arrow_size` | float | 矢じりサイズ |
| `label` | str | **線に付いて動くラベル**の本文（2026-12-25 追加。§9.3a）。空・空白だけ＝ラベルなし。`\n` で複数行 |
| `label_position` | float | ラベルを置く経路上の点。全長に対する割合 0.0–1.0（既定 0.5） |
| `label_offset` | [dx,dy] | 経路上の点からラベル中心までのずれ（アートボード px、+y が下。既定 [0,0] = 線の上）。**相対ベクトル**なので、線の移動・複製・整列で値は変わらない |
| `label_font_family`, `label_font_size` | str/float | 文字（既定は text と同じ Noto Sans CJK JP / 18）。サイズの単位は text の `font_size` と同じ（ポイント） |
| `label_bold`, `label_italic` | bool | 太字・斜体（下線は持たない） |
| `label_color` | str | 文字色 |
| `label_background` | str or null | 背景色。**既定 `#FFFFFF`（線を隠す）**。null=背景なし（線が文字の下を通る） |

**freehand**
| フィールド | 型 | 説明 |
|---|---|---|
| `points` | [[x,y],...] | 筆跡点列。**bbox に対する [0,1] の正規化座標**（curve と同じ規約）。描画は `QPainterPath` に委譲（Python でループ補間しない）。複製・貼付で値は変えない（2026-12-28 まで、複製のずれを points に足していて、複製した線が紙の外に描かれていた）。エージェントは絶対アートボード px の `points_px` でも書ける（§15） |
| `smoothing` | float | スムージング係数 |
| `stroke`, `stroke_width` | — | 線プロパティ |

**text**
| フィールド | 型 | 説明 |
|---|---|---|
| `text` | str | 本文 |
| `font_family`, `font_size` | str/float | 既定は Noto Sans CJK（日本語可）。**`font_size` はポイント（96dpi）で、アートボード px ではない**。文字は `font_size × 4/3` を整数に丸めた px で描かれる（18 → 24px、20 → 27px。`text_item.font_for`）。下の注釈を参照 |
| `bold`, `italic`, `underline` | bool | — |
| `color` | str | 文字色 |
| `align` | str | "left"/"center"/"right" |
| `background` | str or null | 背景色。null=背景なし。**箱全体（0,0,width,height）**を塗る（2026-09-25 要望4）。名前を `fill` にしないのは styles.py の「text と図形の見た目キーを暗黙に読み替えない」方針と、複数選択パネルがキー名で共通行を作る（rect の「塗り」と統合されてしまう）ため |
| `valign` | str | "top"/"middle"/"bottom"（**既定 "middle"**。2026-09-25 要望7 で "top" から変更。`valign` キーの無い旧ファイル（2026-08-07 の導入前）は `TextObject._from_dict_own` が "top" で読む。vertical-align 語彙。align が CSS 語彙のため "center" は使わず、取り違えを避ける） |

**math**（数式）
| フィールド | 型 | 説明 |
|---|---|---|
| `latex` | str | LaTeX ソース（mathtext サブセット）。**再編集の真実源** |
| `font_size` | float | **ほぼそのまま px**（text と違い 4/3 倍されない。箱に合わせて拡縮する。text と大きさをそろえるなら 4/3 倍にする） |
| `color` | str | 数式色 |

> 注釈（文字の大きさの単位。2026-12-28）: text の `font_size` と線の `label_font_size` は**ポイント**で、
> 画面・SVG・PNG・PDF のすべてが「`font_size × 96/72` を整数に丸めた px」（`QFontInfo.pixelSize()`）で描く。
> math の `font_size` だけは、matplotlib の SVG を QSvgRenderer が読む都合で**ほぼ px** になる（`\mathrm{H}` の高さが
> font_size 100 で 68px。text の H は 97px）。以前は診断（`small_text`・`low_contrast` の 14pt 境界・ラベルの拡大率）が
> text の `font_size` を px とみなし、実寸より約 25% 小さく見積もっていた。換算は `app/graphics/legibility.py` の
> `text_font_px` / `font_size_for_px`（Qt の 2 段の丸めと同じ式。Qt 非依存）と `diagnostics.drawn_font_px`
> （math だけそのまま返す）に一本化してある。**描画側（`font_for`）は変えていない。** エージェントには
> `describe_schema` の `font_size` / `label_font_size` の note と MCP の説明文で単位を伝える。
> **上限は 5000**（`properties.FONT_SIZE_LIMIT`。text・math の `font_size` と `label_font_size`。2026-12-28）。Qt は描く px が
> 約 65000 を超えると文字のレイアウトで segfault する（約 49000pt）。エージェントの検証とパネルのスピンは `PropSpec.maximum` で
> 弾き、手で書いた project.json の巨大値は描画側（`text_item.font_for`・`svg_exporter._build_text_font`）で同じ値に頭打ちにする
> （2 か所は同じ上限にすること。片方だけだと画面と SVG の大きさが食い違う）。

**connector**（図形に追従する矢印）
| フィールド | 型 | 説明 |
|---|---|---|
| `source_id`, `target_id` | int or null | 接続先オブジェクト ID。null なら固定端点 |
| `source_anchor`, `target_anchor` | str | 箱型の接続先は "tl"/"top"/"tr"/"left"/"center"/"right"/"bl"/"bottom"/"br"、直線/矢印の接続先は "start"/"center"/"end"、共通で "nearest"（既定 "center"。コネクタツールとエージェントは "nearest" で作る）。orthogonal では辺・角から外向きに出入りし、"nearest" は辺の中点を選ぶ（§9.3b） |
| `source_point`, `target_point` | [x,y] | 固定端点の座標（`*_id` が null のとき有効） |
| `routing` | str | **既定 "orthogonal"**（直角折れ線。間にある図形を避ける） / "straight"（直線・何も避けない） |
| `corner_radius` | float | 折れ角を丸める半径（既定 0 = 直角。`orthogonal` の経路と、経由点つきの `straight` の折れ線に効く。2026-12-25 追加） |
| `waypoints` | [[x,y],...] | **経由点**（2026-12-28 追加。§9.3c）。線が順に通る点。アートボード px の**絶対座標**、始点側から順。既定は空（空なら保存形式にキーを書かず、経路・SVG は経由点の導入前と 1 バイトも変わらない）。上限は `MAX_WAYPOINTS` = 32（エージェントの検証と画面の追加が見る。読み込みと、接続先の削除時の焼き込みでは切らない） |
| `stroke`, `stroke_width`, `dash` | — | 線プロパティ |
| `arrow_start`, `arrow_end` | str | 矢じり形状（line/arrow と同じ 5 種。`arrow_start` は 2026-12-25 追加、既定 "none"。`arrow_end` の既定は "triangle"） |
| `arrow_size` | float | 矢じりサイズ（既定 12.0） |
| `label` ほか `label_*` | — | 線に付いて動くラベル。line/arrow と同じ 9 フィールド（§9.3a） |

用語定義: **アンカー（接続点）** = コネクタが図形の縁のどこに接続するかを示す定義済み点。

**curve**（Catmull-Rom 曲線・塗り可）
| フィールド | 型 | 説明 |
|---|---|---|
| `points` | [[x,y],...] | bbox に対する [0,1] 正規化座標（freehand と同一規約）。接線ハンドルは持たず描画のたび `app/graphics/curves.py` で計算。エージェントは絶対アートボード px の `points_px` で書ける（§15）。**多角形・台形という型は無く、`closed=true`・`tension=0` の curve で作る** |
| `closed` | bool | 閉じるか（既定 False） |
| `tension` | float | Catmull-Rom の張力 0.0–1.0（既定 0.5。0 で折れ線） |
| `fill` | str or null | 塗り色 `#RRGGBB` / null=透明 |
| `stroke`, `stroke_width`, `dash` | — | 線プロパティ（rect/ellipse と同型） |

**grid**（色のついたセルの行列を 1 オブジェクトで描く。2026-12-28 追加。`GEOMETRY` は box）
| フィールド | 型 | 説明 |
|---|---|---|
| `cells` | [[str or null,...],...] | `cells[行][列]` の色。形が行数・列数を決める。null = 塗らない。既定は 3 × 3 の `DEFAULT_SHAPE_FILL` |
| `cell_gap` | float | セルの間のすき間(px)。既定 2 |
| `cell_radius` | float | セルの角丸(px)。既定 0。セルの半分で頭打ち |
| `cell_stroke`, `cell_stroke_width` | str or null / float | 全セル（null のセルを含む）の線。既定は線なし・幅 1 |
| `stroke`, `stroke_width` | str or null / float | **外枠**（rect の輪郭と同じ意味）。既定は線なし・幅 2。dash・fill・corner_radius は持たない |

> 注釈（grid）: 行列・ヒートマップ・表の下地を、矩形を 1 個ずつ並べずに描くための型（Transformer の説明図で、マス 1 個 = rect 1 個に
> していて 2,900 個のオブジェクトになっていた）。数値はセルに持たせず、text を重ねる（v1）。作成ツールは無く、エージェントの
> `create_objects` と複製・貼付で作る。
> - `cell_*` という名前は `label_*` と同じ理由（rect の `corner_radius` は外側を丸めるので、同じキー名だと複数選択や
>   `apply_style` で意味が混ざる）。すき間は縦横で共通の 1 つの値。
> - 大きさを省いて作るとセルは 24px 角（`grid.DEFAULT_CELL_PX`）、片方だけ省くとセルが正方形になる。リサイズするとセルが伸縮し、
>   すき間・角丸・線幅は px のまま。大きすぎる `cell_gap` は、軸ごとにセルへ `長さ / n` の 1 割が残るところで頭打ちにする。
> - `cells` は破壊的に書き換えず、新しいリストで差し替える（undo が旧値を持つ）。上限 `MAX_GRID_CELLS`（10000）は
>   エージェントの検証だけが見る。読み込みは `normalize_grid_cells` で矩形にそろえ、切り詰めない。行列を読む入口は
>   `app/graphics/grid.py::rows_of` だけ（検証を通らない値でも例外を出さない）。
> - コネクタと吸着では普通の箱で、セルの辺はアンカーにならない。

---

## 8. エクスポート（品質の要）

Qt 検証結果（「## 4」）に基づき、形式ごとに経路を分ける。

### PDF（第一推奨・出版品質ベクター）
- `QPrinter(QPrinter.HighResolution)` + `setOutputFormat(PdfFormat)`、`QPainter(printer)` に対し `scene.render(painter)`。
- 用紙サイズは `artboard.physical`（mm）から設定。`QPainter.Antialiasing` を有効化。
- 数式（`QGraphicsSvgItem`）もこの経路でベクター保持される（検証済み）。
  - **数式の SVG は `math_item.svg_for_qt` で直してから `QSvgRenderer` に渡す**（2026-12-28）。Qt の PDF 出力は、
    線を持たないパスも既定の太さ 1 の黒い線で縁取る（画面・PNG では描かれない）。matplotlib の SVG は図全体の
    背景矩形（塗りなし）を必ず含むので、PDF では数式 1 個ごとに黒い枠が付き、文字にも縁が付いて太っていた。
    背景矩形を除き、線の太さを 0 にして渡す（画面のラスターは 1 画素も変わらない。分数の横線・根号は塗りの
    パスなので残る）。SVG 書き出しは元の文字列を入れ子にするので通らない。**PDF の見た目は、ファイルを画像に
    して確かめること**（`pdftoppm`。内容ストリームの命令を数えるだけでは、この種の縁取りは「塗り」として
    出るので見分けにくい）。`tests/test_math_pdf_stroke.py` が固定する。
- テキストはこの経路でベクター（フォント埋め込み or アウトライン）で出る。既定は**アウトライン化OFF**（テキストを編集可能なまま出力。Nature 等の投稿規定が "Text must remain editable—no outlining permitted" と編集可能テキストを要求するため、2026-08-02 ユーザー決定で ON→OFF に反転）。アウトライン化はフォント埋め込みを受け付けない入稿先向けのオプションとして残す。

### SVG（自前シリアライザ・`scene.render` は使わない）
`export/svg_exporter.py` で `Document` を走査し、オブジェクトごとに SVG 要素を生成する。理由は Qt の `QSvgGenerator` が SVG アイテム・画像・フォントで劣化/欠落を起こすため（検証済み）。
- rect/ellipse/line/arrow/freehand/curve → ネイティブ SVG 要素（`<rect>`,`<ellipse>`,`<path>` 等）。矢じりは `<marker>` 定義。curve は `<path fill-rule="evenodd">`（画面の `QPainterPath` 既定 `OddEvenFill` と一致させるため。`app/graphics/curves.py` の `curve_segments`/`path_d` を画面（`CurveItem`）と共有し、d 属性の食い違いを構造的に防ぐ）。
- text → 既定は `<text>`（編集可能なまま。フォント依存の警告を出す）。アウトライン化 ON 時は `QPainterPath.addText` → パスの `d` 属性（2026-08-02 に既定を反転。上記 PDF 節の経緯参照）。
  背景色（`background`）は両分岐とも `<rect>` を先頭に出す（空テキストでも背景は出す）。
  **背景あり＋不透明度 < 1 のときだけ、opacity を `<g>` ではなく子要素（背景 `<rect>` と文字）ごとに
  付ける**——Qt（画面/PNG/PDF）はアイテムの不透明度を描画命令ごとに合成するため、`<g opacity>`
  （グループを 1 回合成）だと文字色が画面と食い違う。背景なし・不透明度 1 の出力は従来とバイト単位で同一。
  rect/ellipse の塗り＋線で同種の差が残っている（既存・範囲外）。
- line/arrow/connector のラベル → 軸と矢じりの後ろに `<g transform="translate(x,y)">` で text と同じ出力
  （`_compose_line` → `_render_text`。既定は `<text>`、アウトライン化 ON ならパス）。位置と寸法は画面と同じ
  `label_text_object` の結果だけを使う（§9.3a）。**線に不透明度 < 1 があるときは、軸＋矢じりだけを
  `<g opacity>` で包み、ラベルは背景 `<rect>` と文字の要素ごとに opacity を付ける**（text の背景と同じ理由。
  全体を 1 つの `<g opacity>` にすると、画面では半透明の背景越しに見える線が SVG では隠れる）。
  ラベルの無い線の出力は、ラベル導入前とバイト単位で同じ。
- image → `<image>` に Base64 埋め込み。クロップ・補正を反映した最終ビットマップを埋める。
- math → matplotlib が生成した数式 SVG を `<g transform=...>` として**そのまま入れ子挿入**（ベクター保持）。
- z順は要素の出力順で表現。回転・不透明度は `transform` / `opacity` 属性。
- grid → 画面・PNG・PDF・SVG はすべて `app/graphics/grid.py::grid_ops` の結果だけを描く（塗り → セルの線 → 外枠）。
  セルの位置を別の式で計算しない（2026-12-28）。
  - `cell_gap <= 0`・角丸 0・`opacity >= 1` のときは、行優先に描きながら、右と下の隣の下へ「半セルと 2px の小さい方」だけ
    伸ばして塗る（はみ出し塗り。`_BLEED_PX`）。PDF の継ぎ目に背景の筋が出ないようにするためで、外すと rect を並べるより悪くなる。
    右と下が塗りで斜めが null のセルは、右へ伸ばす矩形と下へ伸ばす矩形の 2 枚に分ける。null のセルの上と箱の外へは伸ばさない。
    伸ばす量を半セルにしていた初版は、同じ色が並ぶ所（対角だけ黒い行列など）に隣のセルの色の細い筋が出た。
  - `cell_gap <= 0`・角丸 0・回転が 90 度の倍数のときは、塗りのアンチエイリアスを切る（SVG は `shape-rendering="crispEdges"`）。
  - SVG の外側の `<g>` は不透明度を持たず、要素ごとに `opacity` を出す（text の背景と同じ理由）。セルの線が重なり不透明度が
    1 未満のときと角丸のときは、セルごとの `<rect>` にする。画面も、不透明度が 1 未満のときはセルの線（すき間 0）を輪郭にして
    1 回で塗り、重なるセルの枠（すき間 < 線幅）は 1 個ずつ描く（画面・PNG・PDF・SVG の濃さがそろう）。
  - **多数のセルを 1 つの `QPainterPath` にまとめない**（100 × 100 の角丸で 1 回の描画が数秒になる）。
  - 既知の制約: すき間 0 の grid は、角のそば約 2px に下の色が透ける。縮小表示（約 1/4 以下）の PDF や斜めに回した grid では
    継ぎ目がわずかに見えることがある。不透明度が 1 未満のすき間 0 は継ぎ目が出ることがある。すき間 0 の書き出しを
    ベクターエディタで 1 セルだけ動かすと、隠れていたはみ出しが見える。
- 線なし（`stroke=null` または `stroke_width=0`）は `stroke="none"` を明示出力する（`stroke-width`
  属性自体は省略する）。`QPen.setWidthF(0)` は画面では cosmetic 1px のヘアラインを描くが SVG は
  `stroke-width="0.000"` で線を消してしまう不一致があったため、画面/SVG 双方の判定を
  `app/graphics/strokes.is_stroked` に一本化してある。
- **line/arrow/connector の線端・角は画面が真実**（2026-10-30）。line/arrow は `pen_for` の Qt 既定
  （SquareCap / BevelJoin）に合わせて SVG も `stroke-linecap="square" stroke-linejoin="bevel"`
  （`svg_exporter._LINE_CAP_JOIN`。open 矢じりの V 字を含む）。connector 本体は画面が 1 本の
  `QPainterPath` を **`SvgMiterJoin`** で描き（区間ごとの `drawLine` は破線の位相が角で途切れて SVG と
  ずれる。`MiterJoin` は 180° の折り返しでスパイクが矢じりを突き抜ける）、SVG は
  `stroke-linejoin="miter"`。open 矢じり（V 字）は破線の線に付いても画面・SVG とも実線。
  freehand/curve は両方 round。旧実装は line/arrow が round で画面と食い違っていた
  （`tests/test_svg_line_cap_parity.py` が固定）。
- **矢じりと軸の規則は `app/graphics/polyline.py::arrow_axis` 1 つ**（2026-12-25）。line/arrow/connector の
  画面（`arrow_paint.paint_line`）・当たり判定（`line_hit.ink_path`）・SVG（`_render_line` /
  `_render_connector`）がこの関数の `(縮めた軸, 始端の矢じり, 終端の矢じり)` だけを使う。新しい矢じり形は
  `arrows.py` の幾何＋`paint_arrowhead`・`line_hit.add_head`・`_render_arrowhead` の 3 分岐に足す。
  - 経路は先に `simplify_polyline` する（整列した orthogonal は `[p1, 中点, 中点, p2]` で、そのままだと
    端のセグメントが全長の半分しかなく straight と結果が食い違う）。SVG の `d` にも直進するだけの
    中間点は出ない。
  - 短縮量は端のセグメント長で頭打ち（超えると軸が角や反対の端を越えて折り返す）。縮めて軸が
    残らなければ軸は**空**で、矢じりだけを描く。長さ 0 の線は矢じりを描かない（向きが無い）。
  - **bar（T 字）は tip から `0.4 × arrow_size ＋ 線幅` 手前**に置く（`arrows.bar_setback`）。tip は
    接続先の輪郭線の上にあるので、tip に置くと棒が輪郭線に重なって T 字が見えない。軸は棒の中心で
    止める。open と bar は線で描く矢じりで、破線の線に付いても実線（`arrows.STROKED_HEADS`）。
  - connector の角丸は `polyline.rounded_path`（3 次ベジエ近似。各角は隣接セグメントの半分まで）。
    画面は `segments_path`、SVG は `segments_to_svg_d` で同じセグメント列を使う。
  - **半透明（opacity < 1）で矢じりがあるとき、画面は軸と矢じりを 1 つの塗り（WindingFill）にまとめて
    描く**（`paint_line`）。Qt はアイテムの不透明度を描画命令ごとに合成するので、別々に描くと重なり
    （T 字の交点・三角の底辺）だけ濃くなる。SVG の `<g opacity>` は 1 回で合成するので、こちらは画面を
    SVG に合わせた（text の背景とは逆向き。重なりが濃いのは意図した見た目ではないため）。

> 注釈（批判的観点・トレードオフ）: テキストのアウトライン化は「他環境・入稿で確実に再現」できる反面、出力後にテキスト編集できず SVG が重くなり、**投稿規定（Nature: "no outlining permitted"）に抵触する**。このため既定は OFF（編集可能なテキスト）とし、フォント埋め込みを受け付けない入稿先向けに ON を選べるようにする（2026-08-02 反転）。

### PNG（高DPIラスター）
- `QImage(w_px, h_px, Format_ARGB32)` を作り `scene.render()`。`w_px = physical.width_mm/25.4 × target_dpi`。
- 透明背景対応（アートボード背景を透明にできるオプション）。
- ファイル書き出しの PNG（`export_png`。エージェントの `export_file(kind="png")` も同じ経路）は、
  pHYs に**実効 dpi**（書き出し px の幅 / (width_mm / 25.4)）を書く（2026-12-24。以前は 300 dpi の図が
  96 dpi と記録され、dpi を読むソフトで物理寸法が約 3 倍に見えていた）。`QImage` の dots-per-meter は
  描画に影響しうるので**必ずレンダリング後に設定する**。クリップボードコピーと `render_canvas` には
  設定しない。`tests/test_png_dpi.py` が固定。

---

## 9. 主要機能の実装仕様

### 9.1 選択・変形
- `base_item.py` で `ItemIsSelectable | ItemIsMovable | ItemSendsGeometryChanges` を設定。
  ただし **Qt の既定ドラッグ（`ItemIsMovable` による移動）は使わない**（2026-12-26。§9.1c）。
  `BaseItem.mouseMoveEvent` は accept するだけで、本体の移動は `ToolManager._select_move` が
  対象を `setPos` して行う。
- 選択時に 8 方向リサイズハンドル＋回転ハンドルを表示（`handles.py`）。
- 複数選択・グループ化（`QGraphicsItemGroup` ではなくモデル側のグループ概念を持ち、ビューはそれに従う）。
- **Shift 修飾（2026-08-21 時点の割り当て）**: box 系のリサイズハンドルでは**縦横比維持**
  （`BoxHandleSet._drag_resize`。基準はドラッグ開始時の比）、line/arrow の**作図中と端点ハンドル
  ドラッグ**では **0/45/90/135° への角度制約**（項目2）。制約は `app/graphics/constraints.py` の
  `constrain_to_axis_or_diagonal`（Qt 非依存）に一本化し、**プレビュー（`_draw_move`）と確定
  （`_draw_release`）の両方が同じ関数を通る**——片方だけだと「見た目は 45° なのにできた線は斜め」に
  なる（`_draw_release` では `_cancel_preview()` が `_draw_start` を None にする前に適用すること）。
  射影（内積）で実装する: 成分を 0 に丸める素朴な実装だと 45° でマウスから線が離れて見える。
  rect/ellipse の Shift（正方形/正円）は割り当てていない（同じ修飾キーに 2 つの意味を持たせない）。
  **Alt はドラッグ中の吸着をすべて無視**（§9.1b）。
- **選択ハンドルは最前面のトップレベル item**（2026-10-30 要望3）。リサイズ/回転/端点ハンドル・
  アンカードット・曲線ノード・crop 枠のハンドル（`_HandleItem`）は所有者の**子ではなく**、
  `HANDLE_LAYER_Z`（1e6。端点ハンドルは +1 でアンカードットより手前）のトップレベル item。
  子の z は兄弟の間でしか効かないため、以前は所有者より上に重なった別オブジェクトの下にハンドルが
  隠れ、見えているのに押せなかった（2 本の矢印の結合部で下の矢印の端点が掴めない、矩形の br ハンドルが
  隣の矩形に取られる）。所有者は `parentItem()` ではなく **`_HandleItem.owner_item`** で引く
  （右クリックの持ち主解決 `MainWindow._topmost_object_at`・編集モードの外側クリック判定
  `CanvasView._belongs_to`）。位置は `place(local)` が `owner.mapToScene(local)` で決め、追従と後始末は
  `BaseItem.itemChange`（位置/回転/変形/表示/シーン）→ `_sync_handle_layer()` と `CanvasScene` の
  明示破棄が担う（ズーム時の `refresh_handles` も `_sync_handle_layer` を通り crop 枠・曲線ノードも
  置き直す）。ハンドルは常に不透明（子のときは親の不透明度を継承していた）。**例外は線のラベルの
  掴み用 item（`_LabelGrabItem`）だけで、最前面ではなく持ち主の線の z の直上に置く**（§9.3a。手前の
  図形の操作をラベルが奪わないため）。crop 枠は回転を持たない
  ので `BoxHandleSet(rotatable=False)` で回転ハンドルを作らない。
- **左 release の取りこぼし**（モーダルダイアログがグラブを奪う等）は `CanvasView` が
  「`_left_down` なのに実際の buttons に Left が無い」ことで検知し、`_discard_lost_left_press()` で
  破棄する: `ToolManager.abort_lost_left_press()`（選択ドラッグ破棄＋押下フラグ解除。エージェントの
  busy ゲートを開く）、`CanvasScene.cancel_handle_drag()`（`_HandleItem` が press で登録した
  `active_handle_owner` の `cancel_drag()` がライブ寸法/端点をモデルへ戻す。undo なし）、
  `cancel_grip_drag()`、`end_qt_press()`（Qt のマウスグラブを外す）。検知する場所は 3 つ:
  move（`_route_mouse_move`）と、**move を挟まずに来た次の press・ダブルクリックの入口**
  （2026-12-26。ダイアログを閉じた後にマウスを動かさず押すと、前のドラッグのハンドルへ press が
  配られ、線の端点が画面だけ動いたまま残っていた）。新しいドラッグ種別を足すときは cancel 経路も
  用意すること。`ToolManager.is_interacting()` は破棄済みでボタンが実際に押されていなければ False
  （`QApplication.mouseButtons()` を読む。テストは `_left_button_down` を差し替える）。
  修飾キーの読み取りは `_event_modifiers` の getattr ガード経由（テストの疑似イベントは
  `modifiers()` を持たない）。
- **ドラッグ中のハンドル破棄の後始末**（2026-12-24）: ドラッグ中にハンドルセットが破棄される
  （ドラッグ中の Ctrl+D、選択が外れる undo）と、`*HandleSet.destroy()` が `cancel_drag` と同じ
  後始末を行う。`update_positions`/`_AnchorDotSet.sync` は破棄済みなら no-op
  （孤児ハンドル R5-1 を再発させない）。
- **ロックと解除の導線**（2026-12-24）: ロック中は選択不可のまま。解除の導線はレイヤーパネルの
  錠ボタンと、キャンバス右クリックメニューの「ロック解除」（当たったロック済みオブジェクト 1 個を
  解除して選択）。同じ位置の項目は、ロック済みに当たっていないとき「ロック」（選択中をまとめて
  1 undo でロック）。レイヤーパネルは、scene で選択できない行（ロック済み/非表示）から
  `ItemIsSelectable` を外す。行クリックの後、行ハイライトと scene の選択が食い違うとき
  （複数グループの一部を選ぶと `select_exactly` がグループ全体へ展開する）だけ、1 個の
  `QItemSelection` でハイライトを合わせる。**毎回・行ごとの `setSelected` で書き戻さない**
  （Qt が進行中の範囲選択を確定してしまい、Shift / Ctrl+ドラッグで範囲を縮められなくなる）。
- **操作の途中で対象がロック済み/非表示になったら、その操作を破棄する**（2026-12-24）。対象は
  選択ツールの本体ドラッグと 4 つの編集モード（curve ノード / crop / SAM3 マスク / テキスト）。
  モデル変更なし・undo push なしで、redo 履歴を消さない（以前はドラッグ中の Ctrl+Z でロックに
  戻ると、release や確定がロック済みオブジェクトを書き換えていた）。フックは `sync_from_model`
  ではなく、編集モードは `CanvasScene.on_object_changed` → `_cancel_modes_for`、本体ドラッグは
  `ToolManager` の DocumentListener（`_discard_uneditable_select_drag`）にある。各 commit の入口にも
  同じ防御がある。**新しい編集モードを足すときは `_cancel_modes_for` と `commit_edit_modes_for` の
  両方に足す。** 選択が外れただけ（ドラッグ中の Ctrl+D）では破棄しない。
  - **本人がパネルでロック/非表示にした場合は破棄ではなく確定が先**: レイヤーパネルの表示/錠ボタンと
    プロパティパネルの「ロック」「表示」は、コマンドを push する前に
    `CanvasScene.commit_edit_modes_for(obj)` を呼ぶ（外側クリック＝確定と同じ扱い。確定 → ロックの
    順で undo 2 回）。呼ばないと入力中の本文が黙って消える。プロパティパネルは
    `_commit_edit_modes` 経由で呼ぶ（`_push_depth` で囲む。マスクの確定はフォームの行構成を変えるので、
    囲まないとクリックされたチェックボックス自身がシグナル処理中に破棄されて segfault する）。
  - 破棄後は左ボタンを離すまで move を消費する。`_reset_qt_move_table`（使い捨て item へ release を
    配り、Qt の「移動開始位置の表」を空にする）と `_resync_discarded_drag`（release 時に対象をモデルへ
    同期し直す）は、Qt の既定ドラッグを使っていた頃の対策で、既定ドラッグをやめた今は**保険**として
    残してある（§9.1c）。
  - **破棄の条件はほかに 2 つある**（2026-12-26）。(a) ドラッグ中に対象の幾何がモデルで変わった
    （ドラッグ中の Ctrl+Z・エージェントの書き換え。`canvas_scene.DRAG_GEOMETRY_KEYS`。接着先の id は
    含めない）。本体ドラッグは `ToolManager` の DocumentListener、ハンドルドラッグは
    `CanvasScene._cancel_stale_handle_drag` が破棄する。(b) **ドラッグ中のツール切替**
    （`ToolManager.set_tool` → `_discard_press_for_tool_switch`）。以前は図形が画面だけ動いたまま
    残り、モデルと書き出しは元の位置だった。確定ではなく破棄にしたのは、release の取りこぼし・
    ロックと同じ扱いにそろえるため。
  - `ToolManager._select_start` の値はそのまま `SetGeometryCommand` の旧幾何になる。キーを足さない。
  - テキスト編集中の実キー Ctrl+Z はエディタ自身の undo に行き、アプリの undo には届かない。
- **当たり判定（2026-08-21 項目11）**: `RectEllipseItem.shape()` は**塗りの有無で分岐**する——
  塗りあり（`fill` が非 None）は輪郭パスと帯の和、**塗りなしは輪郭沿いの帯（最小 8px）だけ**。
  Illustrator / Inkscape の標準挙動で、注釈用の枠に重なった線を掴めるようにするのが目的。
  2026-09-25 に rect/ellipse の `fill` 既定が `#D9D9D9` になったため（要望9）、この素通しが
  効くのは**ユーザーが塗りを「なし」にした矩形/楕円**（画像の上の枠など）だけになった。
  楕円は `addEllipse` なので bbox 四隅の外側はヒットしない（副次バグの解消）。
  z 順を無視した「線を常に優先」は**入れない**（塗りありの矩形が上にあるならそれが選ばれる）。
  - **`boundingRect` は帯の半分（最小 4px）を下限にする**。さもないと Qt の BSP インデックスが
    item を候補から落として縁のクリックを取りこぼす。このマージンは**ヒット判定専用**なので、
    インク境界が必要な用途（選択範囲の画像コピー）は `RectEllipseItem.ink_rect()` を使う。
  - **コネクタツールの拾いは箱の内包判定**（`app/graphics/boxes.point_in_obb` ＋
    `logical_box_for_item`）。「選択は辺のみ・接続は箱全体」と役割で分ける——さもないと
    塗りなし矩形の中央からコネクタを引き始められなくなる。ただし line/arrow は箱にすると
    退化する（水平線の AABB は高さ 0、斜め線は外接矩形が広大）ので `shape()` 判定のまま。
  - **line/arrow/connector の `shape()` は実際のインク＋画面 4px**（2026-10-30 要望3。ユーザー決定で
    画面 px）。インク＝矢じりの下で縮めた軸（SquareCap。connector は `SvgMiterJoin`）∪ 矢じりの形
    （`app/graphics/arrows.py` の幾何＝`paint_arrowhead` と同じ）。`app/scene/items/line_hit.py`
    （`LINE_HIT_TOLERANCE_SCREEN_PX`）。旧来の「`max(stroke_width, 8)+arrow_size` の帯を全長に掛け、
    SquareCap で両端の先へ 10px はみ出す」方式は結合部で一方の矢印だけが触れる原因だったので廃止。
    許容幅はズームで変わるので item が `_hit_tol` を持ち、**`boundingRect`/`shape` はビューを直接
    読まない**——`refresh_hit_shape()` が `prepareGeometryChange()` → `_hit_tol` 更新の順で変える
    （ズームで先に矩形が縮むと BSP に古い参照が残り、削除後に segfault した）。`ink_rect()` は許容幅を
    含まない（選択範囲コピーがズームで変わらない）。curve/freehand/rect/ellipse の帯は従来どおり
    シーン px（`_MIN_HIT_WIDTH`）。当たり判定のパスは WindingFill（軸と矢じりは重なるので、既定の
    OddEvenFill だと重なりが穴になって掴めない）。
  - **item は `boundingRect` ではなく `_current_bounds` を実装する**（2026-12-25。
    `base_item.StableBoundsMixin`）。Qt の BSP は登録時と除去時に `boundingRect()` を読む。モデルを
    直接読んで矩形を作る item は、`Document` の書き換えだけで通知前に矩形が縮み、
    `prepareGeometryChange()` が外側の葉を見落として古い参照が残る（その item を削除した後の
    問い合わせで segfault。線幅を細くして削除、本文を短くして削除、で実際に落ちていた）。mixin の
    `boundingRect` は「前回の `prepareGeometryChange()` 以降に返した矩形すべて ∪ 現在値」を返す。
    `boundingRect` を直接実装すると保護が黙って外れるので、`tests/test_arrowheads_fixes.py` が
    登録済みの全 item クラスについて固定している。経路（＝矩形）を変える箇所は代入の前に
    `prepareGeometryChange()` を呼ぶ（`ConnectorItem._recompute_points`）。
  - grid は、塗ったセルかセルの線が 1 つでもあれば箱全体、どちらも無ければ外周の帯（最小 8px）だけで掴む。
  - critique の `overlap` も、塗りなしの図形を同じ「輪郭線だけ」として扱う（§15。`strokes.is_unfilled`）。
  - ラバーバンド選択（`IntersectsItemShape`）は**囲めば従来どおり選択できる**（帯に交差するため）。
    矩形の内部だけを通るマーキーでは選択されない。
  - **左クリック（選択ツール）と右クリック（コンテキストメニュー）の拾いは `app/scene/hit.py` に
    一本化**（2026-09-25）。右クリックは `topmost_item_at`、**左の press・ラベルのホバー・
    ダブルクリックは `press_target_item_at`（ロック済みを飛ばす。2026-12-26）**で、候補の列挙は
    `_items_at` を共有する。ロック済みの図形が手前にあると Qt は press を下の item へ流すので、
    最前面だけを見ると「`ToolManager` は何も掴んでいないのに Qt が下の図形を掴む」食い違いになる
    （右クリックはロック済みに当たったことを知りたい＝「ロック解除」を出すので飛ばさない）。Qt の press 配送と同じデバイス px 矩形のクエリ
    （`view.items(view.mapFromScene(pos))` 相当）で、厳密な点クエリとは縁の近傍で結果が違う。
    左クリックはそのボタンを受け付ける item に絞るが、右クリックは `button=None`（NoButton の装飾
    だけを除外）で引く——選択ハンドルは LeftButton しか受け付けないので、右ボタンで絞ると
    ハンドルを飛ばして下の別オブジェクトにメニューが効いてしまう（親をたどって持ち主へ戻す）。
    エージェントのハイライト（`HighlightItem`）は `shape()` を空にして当たり判定から外してある
    （さもないとハイライト中のオブジェクトをドラッグすると画面だけ動いてモデルが動かない）。
- **クリックとドラッグの判定は画面 px**（`ToolManager._DRAG_START_SCREEN_PX = 3.0` を
  `scene_threshold` でシーン距離へ換算）。`_MOVE_EPS`（シーン 1px）は作図/フリーハンド/
  コネクタの縮退判定にだけ残る。縮小表示で「ただのクリック」が吸着で 20px 動く事故を防ぐ。

### 9.1a グループ内の個別編集（2026-09-25 要望10）
- **PowerPoint 式**: グループのメンバーを 1 回クリックするとグループ全体が選択され、**選択中の
  メンバーを動かさずにもう一度クリックすると、そのグループに「入り」そのメンバーだけが選択**される
  （プロパティパネルはそのメンバーの単一フォームになる）。入っている間は同じグループの別メンバーの
  クリックでそのメンバーに絞り込み、ドラッグは選択中のものだけを動かす（`group_id` は保たれる）。
  グループ外をクリックすると自動的に出る。ダブルクリックの既存動作（テキスト編集・crop・
  ノード編集・LaTeX）は変えていない。編集を開かないダブルクリックは 2 回のクリックと同じなので、
  未選択のメンバーを素早く 2 回押すとグループに入る（§9.1c）。
- 状態は `CanvasScene.entered_group_id()` / `set_entered_group()` / シグナル
  `entered_group_changed`。`_expand_group_selection` は入っているグループを展開しない。
  選択にそのグループのメンバーが無くなる・`set_document`・グループ構成の変化（undo を含む）で
  自動解除。`CanvasScene.select_exactly(objs)` は選択をちょうどその集合にする（1 つのグループの
  一部だけならそのグループに入る）——レイヤーパネルの行クリックとエージェントの
  `set_selection` がこれを使う。
- 入っている間はグループ全体の外接矩形を破線で `CanvasView.drawForeground` に描く（書き出しに
  写らない）。**Esc の優先順位**: テキスト編集 > crop > マスク編集 > ノード編集 > アートボードの
  グリップドラッグ > curve 下書き > ドラッグ中（マウスボタン押下中は Esc でグループを出ない）>
  グループから出る（グループ全体の選択に戻る）。
- グループ解除（UI の `ungroup_selected`）はメンバーが 1 個だけ選択されていても**グループ全体**を
  解除する（エージェントの `order_objects("ungroup")` は従来どおり一部だけ解除できる）。
  **単独メンバーのグループを作らない**: 入った状態での Ctrl+G・削除・一部の複製/貼付の後に
  1 個だけ残ったグループは解除する。複製/貼付のクローンは z 順で積む。
- **非表示メンバー（Option A・主セッション決定）**: ロックされていない非表示メンバーは選択も
  当たり判定もできないが、グループの一員として**移動・パネルの X/Y・複製・貼付・削除・
  グループ化・z 順操作で可視メンバーと一緒に動く**。ロックされたメンバーは従来どおり動かない。
  判定は `Document.selectable_group_members`（ロックなし＋可視＝「選べる/入れる」）と
  `Document.movable_group_members`（ロックなし＝「動く」）の 2 つに一本化し、人間の操作経路は
  `CanvasScene.rigid_group_targets` を通す。吸着の幾何と破線枠は可視メンバーだけで作る。
- エージェントが `create_objects` の `group` で作るグループも「単独メンバーのグループを作らない」規則に従う
  （新しい名前は 2 要素以上。1 要素は `single_member_group`。§15）。
- グループ全体（ちょうど 1 グループの全メンバー）を選んだときのパネルの X/Y はグループの外接矩形の
  左上を示し、編集すると全メンバーを同じ差分だけ平行移動する（`TranslateGroupCommand`、1 undo）。
  グループに**入っている間**は、ドラッグと同じく選択中のメンバーだけを動かす。
  幅/高さ/回転の行は出さない（以前は X を書くと全メンバーの x が同じ値になりグループが崩れた）。

### 9.1b 吸着（スマートガイド、2026-09-25 要望13）
- 閾値は**画面 px**（`app/scene/snapping.py::ALIGN_SNAP_SCREEN_PX = 8`）をビューの拡大率で
  シーン距離へ換算（`anchor_snap.scene_threshold` と同じ換算）。以前のシーン 6px 固定は、
  アートボード自動フィット後の縮小表示で画面 2〜3px しかなく「吸着しない」原因だった。
- 軸ごとに**オブジェクト/アートボードの線（左/中央/右・上/中央/下）を優先し、閾値内に無いときだけ
  グリッド**。吸着に使う矩形は移動側・対象側で同じ関数（`CanvasScene.snap_rect_for_item`）:
  回転した box は回転後の外接矩形、text は**背景色があれば箱、無ければ見えている文字ブロック**
  （`TextItem.snap_rect_local`）、line/arrow は実効端点の外接矩形。コネクタ・非表示・移動中の
  もの自身・移動中のものに接着している線（`binding_reaches`）は対象外。
- **移動は 1 回だけ計算した差分を全員に適用**（押下時に移動セッション、全体の外接矩形で吸着）。
  複数選択・グループ・line/arrow の本体ドラッグ（両端が自由なとき）も吸着する。プレビューと
  確定は同じ差分から作る。リサイズは動いている辺だけを吸着（回転 0 のとき。縦横比固定は主辺を
  吸着して他方を比から計算）。rect/ellipse のドラッグ作成の角も吸着（プレビューと確定が同じ関数）。
- ガイド `("v", x)` / `("h", y)` は `drawForeground` に描くので書き出しに写らない。吸着 OFF
  （表示メニュー/環境設定）ですべて無効。
- **Alt を押しながらのドラッグはすべての吸着を無視**（2026-10-30 要望2）。判定は
  `CanvasScene.snap_bypassed`（`CanvasView` が press/move の先頭＝`super()`/tool_manager より前と、
  Alt の key イベントで更新。`BaseItem._maybe_snap_position` は `itemChange` の中で走りイベントの
  修飾キーを見られないため scene の状態にする）と、述語 `app/scene/snapping.py::guides_active`
  （snap_enabled かつ非バイパス: ガイド・グリッド・リサイズ辺・作成角）/ `magnet_active`（非バイパス:
  line/connector 端点の磁石・作図の始点終点・コネクタの胴体ドロップ自動接続）に一本化。
  吸着 OFF でも磁石は止まらない従来の挙動は維持し、Alt だけが磁石も止める。**Alt で接着済み端点を
  離すと接着が外れる**（仕様）。ドラッグ中の Alt 押下/解放は最後のマウス位置を合成 `MouseMove` で
  再評価し（press 後に実際に動いてからのみ。押しただけのハンドルを Alt でドラッグ化しない）、
  ホバー中は作図ヒントだけを更新する。release は release イベント自身の修飾キーでは結果を変えず、
  見えていたプレビューを確定する。吸着候補（移動セッション・リサイズ・作図角）は Alt と無関係に
  `snap_enabled` だけで集める（ドラッグ中に Alt を離して吸着へ戻れるように）。focusOut でバイパス解除。
  GNOME のウィンドウ移動の修飾キーは Super（Alt ではない）、キャンバスは IME 無効なので fcitx5 の
  左 Alt 切替（§9.9）とは衝突しない想定（実機確認はユーザー）。

### 9.1c マウス入力の振り分け（2026-12-26）

**原則: `ToolManager` が把握していないドラッグを Qt に始めさせない。** Qt は press を受けた item を
掴み、`ItemIsMovable` なら move で自分で動かす。`ToolManager` が arm していない経路でそれが起きると、
図形が画面だけ動いてモデルと書き出しは元のまま、という食い違いになる（ドラッグ中のツール切替・
ダブルクリックの 2 回目の押下・ドラッグ中の右/中クリック・ロック済みが手前にある図形・ドラッグ中の
Ctrl+D でできた複製、で実際に起きていた）。入口は `CanvasView` の press / double-click / move / release。

- **本体は Qt の既定ドラッグで動かさない**（`BaseItem.mouseMoveEvent` は accept だけ）。動くのは
  `ToolManager._select_move` が press で決めた対象だけ。**新しい `BaseItem` の派生は既定ドラッグに
  頼らないこと。**
- **ボタンは 1 つずつ扱う**（`_swallow_second_button`）。先に押したボタンのジェスチャが終わるまで、
  別のボタンの press / release はどこにも配らず、move / release の `buttons` からも外す。判定は
  イベントの実際の `buttons` から毎回やり直すので、release を取りこぼしても残らない。左ドラッグ中の
  右クリックはメニューを出さず、ドラッグは続く。
- **中ボタンと Space+左は常にパン**。編集モードの確定・紙のグリップ・`ToolManager` より先に分岐し、
  図形やハンドルの上でも始まる。Space を先に離しても、ボタンを離すまでパンは続く
  （`is_panning` は `_pan_button` も見る。パン中は `_update_drag_mode` が dragMode を触らない——
  触ると Qt のハンドスクロールが止まり、以後ハンドルが反応しなくなる）。左/右のドラッグ中の中ボタン、
  左ドラッグ中の Space ではパンを始めない。パンは `is_interacting()` に含めない（エージェントの
  busy ゲートは `QApplication.mouseButtons()` で閉じる）。`QGraphicsView` のハンドスクロールへ渡す
  間は `setInteractive(False)` にする（item に press が届かない）。フォーカスを失うと Space のパンを解く。
- **ダブルクリックは、編集を開くとき以外は普通の press**（`mouseDoubleClickEvent` →
  `_double_click_opens_editor`。開かないなら `MouseButtonPress` に作り直して `mousePressEvent` へ）。
  実 X では 2 回目の押下は DblClick だけが届く（Press は来ない）ので、素通しすると `ToolManager` を
  通らずに Qt が item を掴む。編集を開くのは、左ボタンで、当たった item（ロック済みは飛ばす）のクラスが
  `mouseDoubleClickEvent` を持つとき（text・math・curve・image・線。線は Ctrl 付きを除く）。
  右・中ボタンのダブルクリックは編集を開かない。**`BaseItem` に
  `mouseDoubleClickEvent` を足さないこと**（全型が「編集を開く」になり、クリック直後の押下からの
  ドラッグが始まらなくなる）。curve ツールはダブルクリックをすべて自分で受ける（確定）。本文の
  編集中は、エディタの上だけを item に配る（単語選択）。箱の余白は普通の press。
  - 受け入れた差: 素早い 2 回押しは 2 回のクリックと同じ結果になる。未選択のグループのメンバーを
    素早く 2 回押すと、そのグループに入る（§9.1a の「選択中のメンバーをもう一度クリック」と同じ）。
    ノード編集中に曲線上を素早く 2 回押してもノードは 1 個（既存ノードから画面 8px 以内には足さない）。
    マスク編集中の候補の素早い 2 回押しは採否が 2 回切り替わり、ノードが密な所の素早い右 2 回は
    ノードが 2 個消える。作図ツールでのダブルクリックは、編集を開く図形を選択し、開かない図形は
    選択しない（Ctrl 付きは選択ツールと同じく選択が反転する）。
  - **作図ツールで編集を開くときは、先に、開く item へ press と release を 1 回ずつ Qt に渡す**
    （`CanvasView._remember_double_click_target`。2026-12-28）。Qt は、最後に掴んだ item と違う相手への
    ダブルクリックを普通の press に格下げする。作図ツールの 1 回目の press は `ToolManager` が消費して Qt に
    届かないので、選択ツールで最後に押した item が残り、「選択ツールで何かをクリック → 作図ツールへ切替 →
    text をダブルクリック」で編集が開かなかった。図形には**右ボタン**で配る（左だと Qt が選択を変え、Ctrl の
    反転が打ち消される）。本文のエディタは右 press を受けないので、本文の編集中だけ左で配る。release は
    ボタンなしにして掴みを残さない。
  - 数式は、作図ツールでは開く前に選択する（`_select_dialog_target`。クリックと同じ結果: グループのメンバーなら
    グループ全体、入っているグループのメンバーならその数式だけ。Shift / Ctrl 付きは触らない）。ほかの型は release で
    選択が付くが、数式の release は LaTeX のダイアログが受け取る。選択を変えないと、直前に選んだ別の図形に
    ハンドルが出たままになり、ダイアログを閉じた後の Delete がそちらを消す。
- **編集モードの対象そのものの上では本体ドラッグを arm しない**（`ToolManager._is_edit_target`）。
  編集中の item はプレビューが動かないので、arm すると release で箱が急に飛ぶ（本文の箱の余白・
  ノード編集中の塗り）。
- **左以外のボタンの press は、選択できる item が accept する**（`BaseItem.mousePressEvent`。2026-12-28）。accept しないと Qt が
  press を下の item・シーンへ流し、入っているグループのメンバーや複数選択の上の右クリックで選択が消えていた。
- **ハンドル（`_HandleItem`）は左ボタンだけ**。右クリックのメニューが閉じた後は
  `view.end_qt_press()` で Qt のグラブを外す（右 release はメニューが受け取るので、押した item に
  グラブが残り、次の press がそこへ配られる）。`ungrabMouse` は使わない（Qt が「最後に掴んだ item」を
  覚えたままになり、作図ツールで次のダブルクリックが編集を開かない）。作図ツールが move を消費する
  間も、ボタン無しの move で残ったグラブを外す。`end_qt_press` とホイールズームは Qt に move を
  配らせ、Qt はその位置の item のカーソルを viewport に付ける。作図ツールは以後の move を消費して
  Qt が戻せないので、`_drop_item_cursor` が作図ツールのときだけカーソルを外す。
- **ツールのキー**: ツールの QAction は自動リピートしない。**左ボタンを押している間の、いまと同じ
  ツールのキーは何もしない**（`MainWindow._on_tool_action`。V を含む。作図中・ドラッグ中に同じキーを
  打っても下書きやドラッグは消えない）。別のツールへの切替は、押下中のドラッグ・下書きを破棄する
  （§9.1）。プログラムからの `ToolManager.set_tool` は同じツールでも従来どおり破棄する。
- 既知の制約: 実 X では、負荷が高いと押しっぱなしのキーの自動リピートが「離して押した」として届く
  ことがある（Qt が自動リピートと見分けられない）。ツールのキーを押したまま別のツールで図形を
  描き終えると、その後にツールがキーの方へ戻ることがある。右クリックメニューを**窓の外のクリック**で
  閉じると、その release は charta に届かず、`QApplication.mouseButtons()` が次のマウスイベントまで
  古いまま残る（エージェントの busy ゲート `host.busy_state` が「ボタンが押されています」を返し続け、
  同じツールのキーも効かない。変更前からある。Xvfb で再現、ウィンドウマネージャの下では未確認）。
- 検証の道具: offscreen では Qt がイベントを作る経路が実機と違う（2 回目の press が Press として
  届く、等）。この節の挙動は、画面の無い X サーバ（Xvfb）へ XTEST で実イベントを入れて確かめた。
  `tests/test_mouse_gesture_routing.py` は実 X と同じ順序のイベント列を固定している。入口を変える
  ときは、ボタン 3 種 × 順序、ダブルクリック × 型 × ツール、編集モード 4 種を総当たりで見ること
  （1 経路をふさぐと隣の経路が開く。今回 2 回やり直した）。

### 9.2 プロパティパネル
- 選択オブジェクトの型に応じてフィールドを動的生成。**数値直接入力**（x/y/幅/高さ/回転/線幅）を必須とする（ドラッグに加え厳密指定できることが研究図で重要）。
- 変更は必ず `QUndoCommand` 経由でモデルに適用（パネルから直接モデルを書き換えない）。
- **行の並びとグループ（2026-09-25 要望5・6）**: セクション見出し（「変形」「スタイル」
  「アートボード」）は**廃止**した（ユーザー要望: 何の助けにもならない）。代わりに各
  `PropSpec.group`（`GROUP_*` 定数、`app/model/properties.py`・Qt 非依存）の変わり目に
  **1px の区切り線**（objectName `propertyPanelSeparator` のスパン行）を入れる。判定は
  「隣接する**可視**行の group が変わる位置」（先頭・末尾には入れない。`requires` で隠れた行は
  無視）で、単一選択・複数選択・artboard の 3 モードが同じ行生成関数を共有する。並びは
  名前 | 位置と形 | 内容（文字・数式） | 見た目（色・線・**不透明度は末尾＝色の行の下**）|
  矢じり/マスク | 表示・ロック。型をまたいで同じ group 定数を使うので、複数選択の積集合でも
  区切りが一貫する。`PropSpec.section` と `section_rows()` は削除済み。
  見出しを独立スパン行にしていた旧方式の教訓（ラベル欄に縦 2 段で埋め込むと、その行だけ
  **ラベル文字の中心が入力欄より 22px 下にずれる**。`QFormLayout` は行がフィールドより高いと
  フィールドを上寄せする）は区切り行にもそのまま当てはまる。
- **見た目の違いは `kind` を増やさず `PropSpec.widget` で表す**（`kind` は値の型で、エージェントの
  スキーマ生成と `validate.coerce` が読む。未知の kind は検証を素通りする）。
  `widget="font_family"`（kind=text）はインストール済みフォントのドロップダウン
  `FontFamilyCombo`（`app/ui/widgets/font_family_combo.py`。項目は `app/model/fonts.py::
  unique_families` でファウンドリ接尾辞 ` [urw]` 等を落として重複除去。**`activated`＝ユーザー
  操作でだけコミット**、未インストールの値は「〇〇（未インストール）」として別フォントに
  黙って置き換えない。複数選択でも出す）。`widget="toggle"`（kind=bool）はアイコンの
  トグルボタン（太字/斜体/下線。同じ `row` の連続 spec を 1 行にまとめ、行ラベルは
  `row_label`「書式」。qtawesome に off 版グリフが無いので、オフ=灰色／オン=アクセント色＋背景）。
  dataclass のフィールドではない合成キーを `PROPERTIES` に入れてはいけない
  （`schema.properties_for` がエージェントへ書き込み可能キーとして公開してしまう）。
  `widget="stepper"`（kind=number。text と math の `font_size` と、線のラベルの `label_font_size`。
  2026-10-30 要望1）はスピンの右に
  縦 2 段の ▲▼ `QToolButton`（`mdi6.triangle`/`triangle-down`。chevron 系は em 箱の半分しか使わず
  見えない。objectName `propertyStepperButton` で padding 0）。QSS の `::up-button` は Fusion で
  角括弧に化けるので戻さない。ボタンは `stepUp`/`stepDown` を呼ぶだけで、コミットはスピンの
  `valueChanged`（mergeWith・箱の追従）を通る。`field_widget_for` は従来どおりスピン、ボタンは
  `stepper_buttons_for(key)`。
- **複数選択で値が混在のときのステップ**（▲▼・↑↓・PageUp/Down・ホイール）は各オブジェクトの
  現在値を**相対的に**増減する（PowerPoint 式。`_MixedDoubleSpinBox.stepBy` が `stepped` を出し、
  `stepEnabled` は混在中は上下とも有効）。以前は隠れた内部値 0 から増え、全員が同じ値にそろっていた。
- **混在した数値欄に、隠れた内部値と同じ値を打った場合も適用する**（2026-12-25。`typed_same` シグナル）。
  以前は「全員を 0 にする」つもりで 0 と打っても、内部値が 0 なら `valueChanged` が出ず無視されていた。
  打っていないのに書く経路（フォーカスを外しただけ・Tab で通過・打ちかけで表示が「混在」へ戻った後）は無い。
- **複数選択でも `requires` 付きの行を出す**（2026-12-25）: 選択中の全員がその spec を持ち、かつ全員の
  `requires` の値が真のときだけ共通行にする（全員がラベルを持つ線のフォント・サイズ・書式・色・位置・ずれ、
  全員がマスクを持つ画像の mask 行）。`requires="label"` の判定は `has_label`（空白だけはラベルなし）。
  途中で誰かのラベルが空になる/付くと行構成が変わるので、複数選択モードも共通 spec の集合で作り直しを
  判定し、遅延再構築を通す（シグナル処理中に自分のウィジェットを破棄しない）。本文の「ラベル」行は出さない。
- スピンの最小/最大は `_spin_bounds` が表示精度（decimals）へ切り上げ/切り捨てる（`font_size` の
  minimum 0.01 が小数 1 桁で 0.0 に丸まり、▼ で不正値 0 を書けていた）。
- **ホイール**: パネル内のコンボ/スピンは、フォーカスが無い間のホイールで値を変えない
  （`app/ui/widgets/wheel_guard.py`。パネルをスクロールしただけで値が変わり undo が積まれていた）。
- **undo の粒度**: スピンのティック・スクラブは 1 ジェスチャ 1 undo に統合（mergeWith。
  複数選択は `SetMultiPropertyCommand`、グループ X/Y は `TranslateGroupCommand`）、色・列挙・
  チェック・トグル・フォントの選択は**離散操作なので 1 回 1 undo**（統合すると「赤→青」が
  1 エントリに潰れて途中の値へ戻れない）。text/math の本文・フォント変更は箱の追従
  （§9.4a）を同じ undo に添える（`SetPropertyWithFollowCommand`）。
  行高は `Theme.control_h`（32px）と `#propertyPanelForm` スコープの QSS の種別別 `min-height`
  で全行揃える（Qt の QSS の `min-height` は内容矩形の高さなので、種別ごとの固有余白を
  差し引いた値を与える。実測値の根拠は `qss.py` のコメント参照）。
  **検証は `tests/test_panel_row_metrics.py` が全 10 型 + multi + artboard で
  「ラベルと入力欄の中心が ±1px」「行高が全行同一」を実測で固定する。**
- **行番号を外から引くのは公開ヘルパ経由**（`row_for_key` / `field_widget_for` /
  `label_widget_for` / `keys_in_form` / `separator_rows` / `groups_in_form`）。区切り行と
  B/I/U のまとめ行があるため、「`PROPERTIES[type]` の並び順 == 行番号」は成り立たない
  （`field_widget_for("bold")` はそのキーのトグルボタンを返す）。
- **色の指定は単一のスウォッチボタン `ColorSwatchButton`**（`app/ui/widgets/
  color_swatch_button.py`。プロパティパネルの全色行・artboard 背景・環境設定の背景色・マスク編集
  パネルの覆い色の共通部品）。以前の「透明」`QCheckBox` + ボタンの 2 部品は 2026-08-21 に廃止
  （行高不揃いと、トグル往復で色を失う回帰の原因）。
  - **面**（2026-09-25 要望8）: 背景はテーマの通常色のまま、左に色のチップ（null は赤の斜線）、
    大文字 hex / `null_label` / 「混在」、右端に ▾。**`setStyleSheet` を一切使わない**——以前は
    ボタンの stylesheet に背景色を入れており、子の QMenu とツールチップまで黒くなって読めなかった
    （要望8の直接原因）。`sizeHint` は値に依存しない（色を変えても行高・行幅が揺れない）。
  - **メニュー**（要望11）: `app/model/palettes.py::dropdown_colors(palette)` = 環境設定の
    パレット 8 色（未設定なら `BASIC_COLORS`）＋黒・白（重複除去）、区切り、`null_label`
    （null 可のみ）、区切り、「色を選択…」。現在値の項目は checked（`QMenu::icon:checked` の QSS）。
    `color_chosen` シグナルはユーザー操作でだけ出る。パレット変更は `PropertyPanel.
    refresh_palette()` / `MaskEditPanel.refresh_palette()` で反映（`MainWindow` が環境設定の確定後に呼ぶ）。
  - 同値判定は大文字小文字を無視する。
  複数選択では `color` と `color_opt` を互換扱いにし、実効 kind を狭い方（`color`）へ寄せる
  ——rect と line を同時選択したときに「線色」行が消えるのを防ぐため。

### 9.3 コネクタ（図形追従）
- コネクタは端点座標ではなく `source_id`/`target_id`＋アンカーを保持。
- 接続先の `itemChange`（`ItemPositionHasChanged`/ジオメトリ変更）を**シグナル/スロット**で購読し、コネクタの `connector_item` が再計算・再描画する。
  - 用語定義: **シグナル/スロット** = Qt のオブジェクト間イベント通知機構。あるオブジェクトの変化を別オブジェクトが受け取る。
- 接続先削除時の既定挙動: **その端点を最後の座標で固定化**（`*_id` を null にし `*_point` に座標を焼き込む）。孤立させない。
- ルーティングは `orthogonal`（直角折れ線・**既定**）と `straight`（直線）の 2 つ。
  **既定を `straight` から `orthogonal` に変えた**（2026-08-07 ユーザー判断）。
  `straight` は設計上どの図形も避けないので、既定のままだと線が図形を貫通し、
  しかも**コネクタは重なり判定の対象外**（bbox が斜めの包絡なので意図的に除外）
  なので診断も何も言わない、という穴があった。「既定で正しい図になる」を優先した。
  - モデルの既定（`ConnectorObject.routing`）**と** `tool_manager` の両方を直すこと。
    後者が `routing=` を固定していると「エージェントが引いた線は避けるが人間が
    引いた線は避けない」という分裂が生まれる（`tests/test_routing_avoid.py` が
    実際にツールで線を引いて両方を守る）。
  - 保存済み project.json は `routing` を明示的に書き出すので**既存プロジェクトの
    見た目は変わらない**（読み込み時に既定は使われない）。
  **`orthogonal` は間にある図形を避ける**（2026-08-07。それまでは中点で 1 回折れるだけで
  図形を平気で貫通していた）。実装は `app/graphics/avoid.py`（Qt 非依存の純関数）。
  - **端が向きを持つかどうかで経路の作り方が分かれる**（2026-12-26。§9.3b）。辺・角のアンカーと
    `nearest`（箱型）は向きを持ち、§9.3b の規則で解く。以下の 2 項目は、**両端とも向きを持たない**
    経路（箱型の `center`・固定点・line / arrow の `start` / `end`）の規則で、2026-08-07 から変えていない。
  - **後方互換の要件**: 素の肘曲がり経路がどの障害物とも交差しないなら、
    従来と**同一の点列**を返す（`build_orthogonal_route` の早期リターン）。
    障害物のない単純な図は 1px も変わらない。
  - 近似である。候補経路（L 字 2 種・素の肘 2 種・各障害物の辺を通る HVH/VHV）を
    列挙し `(交差数, 貫通長, 折れ数, 総長)` の辞書式最小を採る。A* も可視グラフも使わない。
    避けきれない配置では「交差の最も少ない経路」に劣化し、**例外は投げない**
    （`svg_exporter` にエラー経路が無いため、これは要件）。
  - 障害物から除外するもの: コネクタ自身とその接続先／箱型でない型（line・arrow・
    他のコネクタ。斜めの線の外接矩形は広大で 2px の線が画面の 1/4 を塞ぐ）／不可視／面積 0／
    接続先の箱に接したキャプション（§9.3b）。
  - **キャンバスと SVG のパリティ**が最も壊れやすい。障害物の収集は
    `collect_obstacles` を、端の解決と経路は `routing.connector_route` を、全消費者（画面・SVG・
    ラベル・診断・エージェント）で共有し、回転の適用を関数内に閉じ込めてある。
    `tests/test_routing_avoid.py` と `tests/test_connector_route_export.py` が固定する。
  - 接続先以外の図形が動いたときの経路更新は `CanvasScene._schedule_connector_reroute`
    が担う（`QTimer.singleShot(0)` で同一ターン内の変更を 1 回にまとめる）。
    人間のドラッグ中はモデルが更新されないため（§9.6）、**更新はドロップ時**。
    選択ドラッグがモデルを変えずに終わったとき（元の位置へ戻す・release の取りこぼし）も予約する
    （画面だけ古い経路が残り、書き出しと食い違っていた）。動かないクリックでは予約しない。
  - **シーンの一括構築中（`CanvasScene` の構築・`set_document`・`rebuild`）は、コネクタの
    引き直しを全 item を足し終えた後の 1 回にまとめる**（2026-12-26）。以前は item を 1 個足すたびに
    全コネクタを引き直していて、図形 200・コネクタ 100 の図を開く・`render_canvas`・PNG 書き出し
    （どれも使い捨てのシーンを作る）に 15 秒かかっていた（→ 0.9 秒）。1 個ずつの追加・削除では、
    その図形につながるコネクタだけをすぐ bind し直し、残りは上の予約に任せる（`tests/
    test_connector_rebind_batch.py` が回数の上限とモデルの経路との一致を固定）。
- **line/arrow も同じ規約で接着できる**（項目8・2026-08-21 追加）。`pN_id`/
  `pN_anchor`/`pN` は connector の `source_id`/`source_anchor`/`source_point` と
  完全同型（`pN` は接着中は上記のキャッシュ、実効座標は `routing.
  line_endpoints_from_model` が毎回解き直す）。line は connector と違い**自分
  自身も接着先になり得る**（弦: 両端を同じ図形に接着／line 同士の接着）ため、
  接着成立は**表示されたアンカーへの磁石吸着時のみ**（`EndpointHandleSet` の
  ドラッグ、または作図中の吸着ヒント）で、connector にある「図形の胴体上へ
  ドロップしたら nearest で自動接続」は line には持ち込まない——線は図形の上を
  通過するのが普通で、通過を接続と解釈されると事故になる。削除時の端点固定化は
  `binding_slots(type_name)` を索引に connector/line を型を問わず同一実装で扱う
  （`EditController._fix_bound_endpoints`）。生の `pN`/`source_point`/
  `target_point` を読む消費者（整列/複製/診断の修正案提示）は実効座標
  （`resolved_bounding_box`・`line_endpoints_from_model`・
  `connector_endpoints_from_model`）側へ寄せること。

### 9.3a 線に付いて動くラベル（2026-12-25 追加）

line / arrow / connector は 1 本につき 1 個のラベルを持てる（§7.2 の `label` と `label_*`）。文字は常に水平
（線の向きに回転しない）。新しいオブジェクト型ではなく線のフィールドなので、接続先や端点を動かすと付いてくる。

- **位置は「経路上の点（`label_position`）＋画面座標のずれ（`label_offset` = [dx, dy]）」**。ラベル中心 =
  `polyline.point_at_fraction(経路, position)` ＋ ずれ（`polyline.label_anchor`）。逆変換は
  `project_onto_polyline`（最も近い経路上の点の割合と、そこからのベクトル。**往復は常に元の点に戻る**）。
  ずれを「線の法線方向の 1 つの数」で持つ初版は、orthogonal 経路の中央の短い段（接続先が 1px ずれるだけで
  できる）で法線が横を向き、「線の上」のラベルが「線の横」へ飛んだ。しきい値で隣のセグメントの向きを借りる
  修正を 2 回入れても別の跳びが残ったので、法線を使う設計ごとやめた。**法線・進行方向に依存する式を
  戻さないこと**（`tests/test_polyline_geometry.py` が段差 0/±1/6/20 × 間隔 40/60/63/165 で固定）。
  経路は矢じりの短縮や角丸を掛ける**前**の点列（line/arrow は実効端点 2 点、connector は経路計算の結果）。
- **レイアウトの真実源は `app/export/line_label.py::label_text_object`**。ラベルを「その場限りの
  `TextObject`」（中央揃え・背景つき・余白 `LABEL_PAD_X/Y`）に変換し、画面（`LineLabelMixin._paint_label`）・
  SVG（`_compose_line`）・診断の全部がこの結果だけを使う。位置や寸法の式を別に書かない。
  ラベルの有無の判定は `has_label`（空白・改行だけはラベルなし）に一本化。行末の空白（全角・NBSP を含む）は
  配置に影響させない（中央揃えが空白の分だけずれ、SVG の `<text>` とも食い違うため）。
  モデルから経路を解く入口は `label_path` / `model_label_box` / `visual_bounding_box`（幾何とラベルの箱の和）。
  エージェントの render の切り出し・`get_scene(intersecting)`・highlight は `visual_bounding_box` を使う
  （整列・配置に使う bbox は幾何のまま）。
- **画面**（`app/scene/items/line_label_item.py::LineLabelMixin`。`LineItem` と `ConnectorItem` が `BaseItem` より
  前に継承）: 軸と矢じりの後に背景 → 文字の順で描く。`_current_bounds()` / `ink_rect()` / `shape()` は
  ラベルの箱を含む（ラベルをクリックすると線が選択される）。**`connect_shape()`（コネクタの接続先の
  拾い用）はラベルを含まない**——含めると、線から離したラベルの上でコネクタを離したとき端点が線へ飛び、
  ラベルの下の矩形への接続を横取りする（§9.1「選択と接続は役割で分ける」）。
- **編集**: 線をダブルクリックすると、プロパティパネルの「ラベル」欄へフォーカスが移り全選択される
  （`CanvasScene.label_edit_requested` → `MainWindow` → `PropertyPanel.focus_field("label", return_to=…)`。
  新しい編集モードは作らない）。この経路で入った編集は **Enter で確定・Esc で取消してキャンバスへ
  フォーカスを戻す**（残すと Ctrl+Z や Delete が欄に吸われる）。欄は 1 行表示のままで、Shift+Enter が改行。
  ラベルが空の間は「ラベル」の 1 行だけが出て、非空になると残りの行（フォント・サイズ・書式・文字色・
  背景色・位置・ずれ）が現れる。行構成が変わる作り直しは既存の遅延再構築を通し、同じオブジェクトの
  作り直しではフォーカスを元の行へ戻す。
- **ラベルは箱そのものを掴んで動かす**（専用の丸ハンドルは廃止）。線が単独で選択されている間
  （グループなし、または入っているグループのメンバー）、ラベルの箱と同じ形の掴み用 item
  `_LabelGrabItem`（1px の枠だけ。書き出しに写らない）を置く。ドラッグは画面 3px 動いてから始まり、
  `目標 = 開始時の中心 + ポインタの移動量` を `project_onto_polyline` に通す。ずれの長さが画面 6px 未満なら
  線の上へ吸着（Alt で無効）。吸着していない間、ラベルはポインタと同じ量だけ動く（角の外側・端の先でも
  跳ばない）。release で `label_position` と `label_offset` を 1 undo で確定（`SetGeometryCommand`）。
  - **未選択の線のラベルを押してそのままドラッグしても、ラベルだけが動く**（`ToolManager._is_label_press` /
    `_press_on_label` が press の時点で線を選択し、同じ press を Qt に掴み用 item へ配送させる）。
    **ラベルを掴んだドラッグで線全体が動くことはない。** 複数選択にその線が含まれるとき・入っていない
    グループのメンバーは、従来どおり全体が動く。Shift / Ctrl 付きは選択操作のままで何も動かない。
  - **掴み用 item は最前面ではなく「持ち主の線の z ＋ 0.5」**。最前面に置くと、ラベルの上に重なった
    手前の図形のクリック・ドラッグ・右クリック・ダブルクリックを、見えていないラベルが取る。手前の形を
    `QPainterPath` のブール演算で引く方式は、手描きの筆跡が重なると数秒〜数分固まり、斜めの線では
    結果が欠けたので使わない。z の変化に付いていくよう、`BaseItem` のハンドル追従は
    `ItemZValueHasChanged` も見る（掴み用 item の z だけを更新する。ハンドル全部を置き直すと多数選択の
    z 順操作が遅くなる）。**この方式は「item の z が並び順どおりの連番」であることに依存する**ので、
    `CanvasScene.resync_z()` は並べ替えだけでなく追加・削除の後にも呼ぶ（削除で残った item が古い z の
    ままだと、次に足した図形と線の z が重なり、掴み用 item が手前の図形より上に出た。画面の重なりが
    書き出しと食い違う既存の不具合も同じ原因だった）。SizeAll カーソルは item に常設せず、**選択ツールで**
    掴める所にホバーしている間だけ `CanvasView` が付ける（Qt は覆われた item のカーソルも使う。作図ツールは
    move を消費するので Qt がカーソルを戻さず、キャンバス全体に残る）。ロック済みの図形が手前にあるときは
    press が下へ流れるので、カーソルとダブルクリックの判定もロック済みを飛ばす（`_label_grab_at`）。
    ハンドルやラベルにホバーしたままショートカットでツールを替えたときは、`CanvasView._on_tool_changed` が
    ビューポートのカーソルを戻す（リサイズハンドルでも同じ残り方をしていた）。
  - 未選択の線では 1 回目のクリックで掴み用 item が現れ、2 回目の押下がそれに当たるので、Qt は item の
    ダブルクリックではなく通常の press にする。ラベル上のダブルクリックは `CanvasView.
    mouseDoubleClickEvent`（`_double_click_on_label`）が拾う。経由点の中点ハンドル（§9.3c）の上も同じ扱いにする
    （未選択の線の真ん中をダブルクリックすると、1 回目で中点が現れて 2 回目がそれに当たる）。
  - 後始末（release の取りこぼし・ドラッグ中の undo/削除/ロック/非表示/ラベルを空にする・`destroy()`）は
    既存のハンドルの経路（`_LabelHandle.cancel` / `destroy`）に乗る。
- **書き出し**: PNG / PDF は `scene.render()` なので画面と同じ。PDF のアウトライン化は
  `pdf_exporter` が `LineLabelMixin` にも `set_export_outline` を呼ぶ。SVG は §8。
- **診断**（§15）: `small_text` / `low_contrast` / `clipped` / `offscreen` / `occluded`（不透明な背景が自分の線と
  矢じりをほぼ隠す）/ `overlap`（不透明な背景が他の箱型オブジェクトに**部分的に**掛かる。完全に内側なら
  黙る）を `part="label"` で出す。
  - **`overlap` は、他の線・他のラベルに掛かるラベルも出す**（2026-12-26。
    `diagnostics.check_label_crossing`）。所見は `other_part` を持つ: `"line"` は線 × ラベルで、
    `relation` が `"struck"`（文字の上を線が通る）か `"covers"`（ラベルが線を隠す）。`"label"` は
    ラベル同士で、1 組 1 件（`id` は奥の方）。図形への `overlap` には `other_part` が無い。
    線の実際のインク（線幅つき）が箱の中へ x・y とも 1px を超えて入ったときだけ出す。
  - 出さない場合: 箱の中の線が持ち主の経路と重なっている（往復の線。見た目は普通のラベルと同じ）。
    ただし不透明なラベルより手前の線は出す。下が透けるラベルでは、自分の線が描かれていて、相手が
    2px を超えて太くないときに限る。箱の中の線が、手前の回転していない不透明な rect / 背景つき text に
    隠れて見えないときも出さない。**画像は隠すものに数えない**（画素が透明かどうかはモデルから
    分からない。`has_alpha` はどこも設定していない）ので、不透明な画像の下に隠れた線の所見は余分に出る。
    同じグループでも免除しない。
  - 重なりの判定（箱と箱・箱と線分・経路までの距離）は `diagnostics.py` の述語 1 組を、検出と
    修正案（§15）が共有する。別々に書くと、「案を送ったのに同じ所見が残る」ずれができる。
- 既知の制約: 不透明度 < 1 の線では、半透明の背景越しに線が文字を貫いて見える。既定フォント
  （Noto Sans CJK JP）は斜体の字形を持たないので、SVG の `<text>` の斜体は Inkscape では傾かない
  （画面・PNG・PDF・アウトライン化した SVG は傾く。text オブジェクトも同じ）。`overlap`（label）は回転した
  図形と楕円を外接矩形で判定するので、触れていないラベルに出ることがある。

### 9.3b コネクタの経路: アンカーの向きと辺の選び方（2026-12-26 追加）

orthogonal のコネクタは、**辺・角のアンカーから外向きに出て、外向きの逆で入る**。自分の接続先の中を通らない。
それまでは端点の座標だけから経路を作っていたので、線が箱の辺に沿って走り、矢じりが辺の上に寝て、
`right → right` などは接続先の箱を横切っていた。既定の `nearest` は 9 点から選ぶので、斜めの配置では角につながっていた。
この変更は破壊的で、**保存済みの図でも、辺・角のアンカーと `nearest` を使うコネクタの経路は変わる**（ユーザー許可済み）。
`straight`、両端とも向きを持たない orthogonal（`center`・固定点）、line / arrow の接着は 1 バイトも変わらない。

- **入口は `app/graphics/routing.py::connector_route` 1 つ**（端の解決 → stub → 経路）。画面
  （`ConnectorItem._recompute_points`）・SVG・ラベル（`label_path`）・診断・エージェントが同じ関数を通る。
  モデルから解く側は `model_connector_route` / `connector_endpoints_from_model`。**端点は経路を解かないと決まらない**
  （下の「選び直し」で障害物に依存する）ので、端点だけが欲しいときもこの入口を使う。`compute_endpoints` は
  line / arrow 用で、コネクタに使うと画面と違う端点になる。接続先を削除するときの端点の固定化は、画面の item が
  表示している経路の両端を焼き込む（`EditController._fix_bound_endpoints`）。
- **端の向き**（`resolve_connector_ends` が点・解決後の名前・向き・自分の形を 1 回で決める）:
  辺（top / bottom / left / right）= 外向き。角 = 相手に近い方の軸。**箱型の `center`・固定点・line の `start` / `end` は
  向きを持たない**。line / arrow の `center` は線に直角（斜めの線を除く）。
- **`nearest`（箱型・orthogonal）は辺の中点から選ぶ**。`straight` と line / arrow では従来どおり 9 点（3 点）の最寄り。
  - 相手が点（固定点・`center`）: 相手に向いた辺。相手が明示の辺・角: 4 辺を障害物なしで解いて採点が最小の辺。
  - **両端 nearest**: 片方の軸にしかすき間が無ければ向かい合う辺の組（右 → 左、下 → 上）。**両方の軸にすき間がある
    （斜めに並んだ）ときは「すき間の大きい軸の辺から出て、もう一方の軸の辺に入る L 字」**（`NEAREST_PAIR_MODE = "scored"`）。
    常に向かい合う組にすると、同じ辺の中点に行きと帰りが集まり、戻りの線が行きの線に重なって双方向の矢印に見えた
    （フローチャートの差し戻し・フィードバック）。L 字は総長ではなく**出る軸**で決める——総長で選ぶと、同じ 2 つの箱の
    行きと帰りが同じ折れ線になって完全に重なる。箱が重なっているときは変更前と同じ（9 点・向きなし）。
  - **選び直し**（`_reselect_pair`）: 既定の組は障害物を見ずに決める（無関係な図形を動かしただけで辺が変わらないように）。
    その経路が**ふさがれている**（本体を通る・障害物なしより折れが多い）ときだけ、別の組（同じ側どうし・もう一方の L 字・
    向かい合う組）のうち「障害物なしの素直な形がどの本体にも当たらない」ものへ替える。横一列のパイプラインの戻り線は、
    これで上辺 → 上辺のコの字になる（向かい合う辺から出ると隣の矢印に重なる）。候補を障害物つきで解いて採点で比べる方式は、
    層の枠のように横切るしかない図形があると図の外周を回る大回りが勝ち、しかも遅かったので使わない。
    回転した箱では選び直さない。
- **経路の採点**（`avoid.directed_route`。候補を列挙して辞書式最小）:
  `(向きの違反数, 本体の交差数, 本体の貫通長, 折れ数, 矢じりが収まらない終端の数, 総長 + 48 × 短い終端の数 + 余白の貫通長)`。
  - **本体と余白を分ける**。本体（図形そのもの。当たり判定は 2px 太らせる＝辺の真上を走る線も「通る」と数える。
    `BODY_GRAZE`）は最優先で避け、余白（`DEFAULT_PADDING` = 12px）をかすめる長さは総長への加点にする。
    太らせた本体ではどの候補も当たるとき（箱を 1〜3px のすき間で敷き詰めた図）は、実際の本体で選び直す
    （そのままだと、すき間を通る線より箱の真ん中を 1 個だけ貫く線が勝つ）。余白を独立した順位にすると、
    狭いすき間を通る線と箱を貫く線の区別が付かず（すき間 13〜24px の格子で 132 本中 74 本が箱を貫いた）、
    総長より先に置くと隣の通路を使わず 1〜2 列先まで大回りした。
  - 候補の座標は、端点と中点・本体の外側 13px の線・**狭いすき間の中央線**（すき間が 26px 未満のとき）。
  - stub（辺から垂直に出る長さ）は `max(24, arrow_size + stroke_width)`。前方 `2 × stub` 以内に本体があれば、そこまでの半分。
  - 「矢じりが収まらない終端」は折れ数より後（先に置くと、向かい合う辺が近いときに素直な HVH より大回りのループが勝つ）。
    辺の選択（`_side_rank`）では折れ数より先。
  - 自分の接続先は、回転した実形状（アンカー集合の 4 隅）で数える。
  - 範囲の外の本体を通ったら、それを足して選び直す（`MAX_RESELECT` 回まで）。**例外は投げず、必ず 2 点以上を返す。**
  - 素直な形（L 字・コの字・直線／中点で折れる形）が余白にも当たらず、stub も縮まないなら、候補を列挙せずにそれを返す。
    辺の組の近道（`_NEAREST_PAIR_SHORTCUT`）と合わせて、**近道ありと全列挙が同じ結果になること**を
    `tests/test_routing_anchor_sides.py` が乱数で固定している。条件を緩めるときはこのテストを先に見る。
- **接続先の箱に接したキャプションは、その箱から出入りする区間だけ通過を許す**（`collect_obstacles` が返す
  `Obstacles.attached`。判定は `avoid._is_caption`）。対象は、背景が無く、ちょうど片方の接続先の箱から 12px 以内にある text で、
  (a) 箱 ＋ 24px に収まる（箱に重ねたラベル・小さいキャプション）か、(b) 中心の x が箱の幅の範囲に入り、高さが
  `max(箱の高さ, 60) + 24` 以下のもの（箱のすぐ上・下の、箱より広いキャプション）。**(b) は幅では切らない**（既定の 18pt では
  「n = 20, p < 0.05」が 163px あり、幅 120px の箱より広い。幅で障害物に戻すと、線が箱とキャプションの 2〜4px のすき間を這った）。
  見出し・背の高い注記・背景つきの text・2 つの接続先に挟まれた text は普通の障害物。箱の横の小さい text に向かって
  明示のアンカーで線を出すと、線が文字の上を通る（すき間を這うよりまし、という判断。避けたいときは text を動かす）。
  - キャプションを障害物にすると、辺の中点の真ん前をふさぐので、線が箱の縁を這って矢じりが収まらない。逆に全部見逃すと、
    コの字の横線や L 字の横の区間がキャプションの中を文字に沿って走る（取り消し線に見える）。そこで、**始点側のキャプションは
    最初の区間だけ、終点側のキャプションは最後の区間だけ**見逃し（`avoid._forgive_ends`）、それ以外の区間では本体として数える。
  - **経路が text の `background` に依存する**ので、`canvas_scene._REROUTE_TRIGGER_KEYS` に `background` が入っている。
    `collect_obstacles` が読むプロパティを増やしたら、このキー集合にも足すこと（忘れると、そのプロパティを変えたとき
    画面の経路だけが古いまま残り、書き出しと食い違う。`tests/test_connector_rebind_batch.py` が背景色で固定）。
  - `Obstacles` は `list` の派生なので、**複写やスライスで素の list にすると `attached` が落ち、画面と書き出しが食い違う**。
    `collect_obstacles` の戻り値はそのまま `connector_route` に渡す。
- **外接矩形は 2 つある**。`resolved_bounding_box` は端点 2 点の矩形（整列・`move_objects` の `to` / `relative`・グループの
  X/Y・`get_scene` の bbox）。`connector_route_bounding_box` / `visual_bounding_box` は経路全体（render の切り出し・
  `get_scene(intersecting)`・highlight・診断の clipped / offscreen）。経路全体の矩形を配置に使うと、経路がグループ外の
  障害物で決まるときに「動かしても矩形が動かない」ので、グループの X/Y や修正案が収束しなくなる。
  コネクタの clipped / offscreen の修正案は、移動後の経路を解き直して所見が消える場合だけ付ける。
- **コネクタ同士は避け合わない**（既知の制約）。横一列・縦一列の行きと帰り、1 つの図形から上下 2 つへ分かれる線、
  同じ通路を通る線は重なる。木（親 1・子が横に並ぶ）では、子によって上から入るものと横から入るものが混ざることがある。
  そろえたい・分けたいときはアンカーを明示する（戻りは top → top、分岐は right → left、木は bottom → top）。
  エージェント向けの説明（`schema._ORTHOGONAL_ANCHOR_NOTE`・`methods.py`・`tools/charta_mcp.py` の 3 か所。同じ文面）にも書いてある。
- ほかの既知の制約: 接続先を削除する・コネクタだけを複製すると、固定点は向きを持たないので経路の形が変わり、
  残った `nearest` の端も別の辺へ移ることがある（undo で戻る）。すき間 26px 以下の通路を通る線は、最後の区間が
  矢じりより短い。経路計算はアートボードを知らないので、端の図形で戻り線が外へ出ることがある（critique の clipped が検出する）。
  同じ箱への `nearest` どうしは長さ 0 になる。明示アンカーで相手が逆側にあるとき、すき間 24px 未満の格子では 300〜400px の
  大回りが残る（`nearest` では起きない）。キャプションが箱から 12〜20px 離れた行では、戻り線が箱とキャプションの間を走る。
  全コネクタの引き直しは、障害物だらけの図で変更前の約 2 倍（100 本で 139 → 約 300 ms。ふさがれた経路だけが候補を列挙する）。
- 検証の道具: 経路の品質は見た目では判断がぶれるので、変更前後を同じ指標（無関係な箱の貫通・自分の箱の横断・
  向きの違反・矢じりが収まらない終端・大回り・線同士の逆向きの重なり）で数えて比べた。採点や候補を変えるときは、
  現実的な図（フローチャート・層の図・パイプライン・密な格子・キャプション付き）を変更前後で描いて並べて見ること。
  1 枚の図だけを見て規則を足すと、別の図を壊す（今回、採点を 3 回作り直した）。

### 9.3c コネクタの経由点（2026-12-28 追加）

コネクタは、通る点を `waypoints`（§7.2）で指定できる。自動の経路（§9.3b）が意図と違うとき・線同士を分けたいときに、
人間はハンドルで、エージェントは `waypoints` キーで置く。きっかけは、エージェントが枠の中の図形から別の枠の中の図形へ
線を引いたとき、線が枠の辺に沿って走り、折れる位置を指定する手段が無かったこと（見えない 2px の矩形を置いて 2 本に分けていた）。

- **経路**（`app/graphics/waypoints.py::solve_waypoint_legs`。入口は従来どおり `routing.connector_route`、分岐は
  `_solve_ends` の先頭）: straight は `[始点, w1, …, wn, 終点]` の折れ線。orthogonal は点と点の間を直角に結ぶ。
  端のアンカーの向き（辺から外向きに出る・逆向きに入る）は保つ。`nearest` の辺は、隣の経由点を「相手の点」とみなして選ぶ。
  - **経由点つきの線は障害物を見ない**。見ると、無関係な図形を動かしただけで置いた線の形が変わる。
    間の図形を貫いても critique は何も言わない（`straight` と同じ穴。エージェント向けの説明文 3 か所に書いてある）。
  - 区間ごとの候補（直線・L 字 2 種・HVH / VHV）を、全区間まとめて動的計画法で選ぶ（状態は経由点への到着方向）。採点は
    `(向きの違反＋経由点での折り返し, 自分の接続先を通る回数, その貫通長, 矢じりが収まらない端, 折れ数, 総長, 新しく作った座標の数, …)`。
    「新しく作った座標の数」があるので、**置いた点が曲がり角になる**（例: 上へ出て y=896 で右へ、x=755 で下へ → `[[755, 896]]`）。
  - 1px 未満の折り返しは違反に数えない（`HAIR_LENGTH`）。数えると、接続先や経由点が 1px 未満ずれただけで線が数十 px 跳んだ。
  - **向きの無い端（`center`・固定点・line の `start` / `end`）から 1px 未満の経由点は、端と同じ点とみなして飛ばす**（`waypoints._used`）。
    通ると、1px 未満の最後の区間が矢じりの向きを決め、線の進む向きと 90° 違う矢じりになる（エージェントが `route` を両端ごと
    整数に丸めて書き戻すと 75% で起きていた）。orthogonal だけの規則で、向きのある端（辺・角・`nearest`）には掛けていない
    （掛けると別の跳びが増えた）。飛ばした点の区間は、始端側なら始端の点 `[p, p]`、終端側なら終端の点に置く（経路の上。
    画面のハンドルは区間の端を経路の頂点として読むので、`[w, w]` だと最初の直線と中点が 1px 未満ずれた）。
    **straight は直していない**: 端から 1px 未満の経由点があると、その短い区間が矢じりの向きを決める。
  - `ConnectorPath`（`connector_path` / `model_connector_path`）は点列と区間（`legs`）を返す。`legs` は常に
    `len(waypoints) + 1` 個で、飛ばした点（直前の点・終点と同じ）の区間は `[w, w]`。画面のハンドルはこれを読む。
  - 経由点を読むときは `getattr(conn, "waypoints", ())`（テストの conn は属性を持たない）。値は常に新しいリストで差し替える。
- **経由点は絶対座標なので、接続先の片方だけを動かしても動かない。両端の接続先が同じ量だけ動くときは一緒に動く**
  （`app/model/geometry.py::carried_waypoints(document, deltas)`。判定はこの関数 1 つで、選択ドラッグ・整列・分布・layout・
  グループの X/Y・複数選択のパネル X/Y・エージェントの `move_objects` が全部これを通る）。運ぶ条件: 経由点が空でない・
  コネクタ自身が移動対象でない・両端の動きが等しく 0 でない（接続先が line / arrow なら、その接着先まで見る）・**ロックされていない**
  （ロックはモデルを書き換えない。非表示は運ぶ）。コネクタ自身を動かす操作（本体ドラッグ・`move_objects`・複製・貼付）では、
  固定端と一緒に経由点が動く（`translate_geom`）。単一図形のパネル X/Y・リサイズ・回転では運ばない（両端が同じ図形の
  自己ループだけは単一の X/Y でも運ぶ）。**新しい「図形を動かす」経路を足すときは `carried_waypoints` を呼ぶこと**
  （忘れると、図形だけ動いて線が古い位置を通る）。
- **接続先の削除・片側だけの複製**で端が固定点になると、向きが消えて経路の形が変わる。すでに経由点を持つコネクタは、
  その端の区間の折れ点を経由点として焼き込み、それでも形が変わるときだけ全部の折れ点を焼き込む
  （`routing.detached_waypoints`。ドラッグ中の削除では画面の live の値で焼く）。経由点の無いコネクタは従来どおり。
- **画面**（`app/scene/handles.py::_WaypointHandles`。線が単独で選択されている間だけ出る。条件はラベルの掴みと同じ）:
  - 経由点のハンドル（青い丸）はドラッグで自由に動く。中点のハンドル（白い丸）は、**orthogonal では「その直線をつまんで
    法線方向へずらす」**（release で、経路が変わらない点を落とす。前からあった経由点は落とさない）、straight ではその位置に
    1 点できる。「中点に 1 点置く」だけだと、orthogonal では置いた瞬間に残りの経路が別の形へ跳ぶ（思った形になるのが 17%）。
  - 1 ドラッグ = 1 undo（`SetGeometryCommand`）。モデルは release まで変えない。プレビュー = 確定 = `model_connector_route`。
    中点ドラッグで経路が変わらなければ積まない。吸着は前後の点と x / y がそろう位置（スナップ ON かつ Alt なし）で、
    吸着した位置に線を置けないとき（接続先の辺の高さなど）は吸着なしでやり直す。
  - 削除は右クリックメニューの「この経由点を削除」「経由点をすべて削除」（曲線ノードのような右クリック即削除にしない。
    通常の選択状態の右クリックは持ち主のメニュー、という §9.1c の規則を保つ）。
  - 破棄の経路は既存のハンドルと同じ（§9.1）。加えて、ドラッグ中に接続先の幾何やコネクタの routing・接続先・アンカーが
    変わったら破棄する（押下時の形を前提にしているため）。`DRAG_GEOMETRY_KEYS` に `waypoints` が入っている。
  - **選択中のコネクタの直線の真ん中（中点ハンドル）を引くと、線全体の移動ではなく経由点の操作になる**（経由点の無い
    コネクタでも）。中点以外の場所と、未選択からの押下は従来どおり。中点の上のダブルクリックはラベル編集へ送る
    （中点の下が持ち主の線ではなく手前の図形なら、その図形を対象にする。text なら本文の編集が開く）。
    **Shift / Ctrl 付きの押下は中点・経由点を通り抜ける**（下の item の選択操作になる。下に何も無ければハンドルが受けて何もしない）。
    経由点の上のダブルクリックは普通の押下（その点が同じ線のラベルの箱の中にあるときだけラベル編集）。
- **書き出し**: 経路は `connector_route` を通るので、SVG・PNG・PDF・ラベル・診断は自動で一致する。経由点つきの straight は
  鋭い角ができるので、SVG に `stroke-miterlimit="2"` を出す（画面の Qt は miterLimit 2、SVG の既定は 4）。経由点の無い線には出さない。
- 既知の制約:
  - **接続先や経由点を少し動かしただけで、線の形が別の形へ跳ぶことがある**（経由点は動かないので、端の出方が変わる）。
    折れ点を全部置いた線は、1px 未満の移動では跳ばないが、ずれが 1px（`HAIR_LENGTH`）を超えた所で跳ぶものがある（150 本中 13 本）。
    中点をつまんで作った線は、0.01px の移動でも跳ぶものが残る（明示の辺 16%・`nearest` 8.5%。大半は経由点が自分の接続先の箱の中に
    ある線で、箱の外なら約 2%）。原因は、採点の折れ数が 1px 未満の段差も数えること。採点を変えると別の配置で別の跳びが出るので
    （§9.3b と同じ事情）、変えるときは同じ図集で前後を数えること。
  - 1px 未満の段差が角に付くと、その角の `corner_radius` が効かない（隣の区間の半分までしか丸めないため。`corner_radius` 0 なら見えない）。
    エージェントが `route` の折れ点を整数に丸めて `waypoints` に書くと起きやすい。
  - 接続先の削除・片側だけの複製での焼き込みは、両端 `nearest` の一部で形が変わる（約 1%）。終端の区間が 1px 未満だった線は、
    端が固定点になるとその手前の経由点が飛ばされ（上の規則）、形が 1px 未満変わって矢じりが 90° 回ることがある（つまんだ線の 0〜3%）。
  - 向きのある端のすぐ後ろ（1px 未満）に経由点があると、線が 24px 出て戻る。端数の違う座標の図形を複数選択してパネルの ▲ で
    動かすと、図形ごとに表示桁へ丸めるので両端の移動量が 0.05px 以内で食い違い、角に 1px 未満の段差ができる。
  - 同じ線を何度もつまむと、点と小さなコの字（ひげ）がたまる（「経由点をすべて削除」でやり直せる）。経由点が 28 個前後の線では、
    中点のドラッグが上限（32 点）を超えて、黙って元に戻ることがある。内角がちょうど 60° の角は、画面と SVG で面取りの有無が
    食い違うことがある。経由点の上に手前の text が重なっていても、線の選択中は 2 度押しでその text の編集は開かない（線の選択を外せば開く）。

### 9.4 数式
- `math/mathtext_render.py`: LaTeX 文字列 → matplotlib SVG バックエンドで SVG 文字列を生成 → `math_item.py`（`QGraphicsSvgItem`）に読み込み表示。
- ダブルクリックで LaTeX 再編集ダイアログ → SVG 再生成 → 差し替え（`latex` が真実源）。
- 生成失敗（不正な LaTeX）時はエラー表示し、直前の有効表示を維持。

### 9.4a text のインプレース編集（2026-08-15、ダイアログ廃止）

text オブジェクトの編集は旧 `QDialog` 方式（`TextItem.edit_text()`）を廃止し、
**crop / SAM3 マスク編集 / 曲線ノード編集と同じ設計文法**（オンキャンバス直接編集・
専用の子アイテム・確定/キャンセルの対称 API）の4例目としてキャンバス上の
インプレース編集に統一した。math（数式）は LaTeX 検証があるためダイアログのまま
（対象外。「## 9.4」参照）。

- **起動**: text をダブルクリック → `TextItem.begin_text_edit()` が子アイテム
  `TextEditorItem`（`QGraphicsTextItem` 派生、`app/scene/items/text_editor_item.py`）
  を生成し、以後の表示を担わせる（locked は無視。他アイテムの crop/mask/
  ノード編集/テキスト編集は先に確定してから入る）。
- **キー割り当て**（変更禁止のユーザー向け仕様）: **Enter=改行**（複数行のため確定
  ではない）／**Ctrl+Enter・外側クリック・ツール切替=確定**／**Esc=キャンセル**
  （破棄）。確定は `commit_text_edit()` → 既存の `commit_text()` に委譲し、undo
  1 マクロ・高さ再採寸・valign アンカー維持は従来どおり。
- **見た目完全一致（方針b）の実現方式**: テキストの折返し・整列・行送り・採寸は
  `app/export/text_outline.py` の **QTextLayout 共有エンジンに一本化**されている
  （2026-08-15）— 画面は `draw_text_block`、採寸は `measure_text`、SVG/PDF
  アウトラインは `text_to_path`、SVG `<text>` の tspan 行分割は `wrapped_lines`、
  エディタは同一の折返しモード定数 `WRAP_MODE` を使う。折返しモードは
  **`WrapAtWordBoundaryOrAnywhere`**（単語境界優先・箱幅に収まらない長い 1 トークン
  は途中で折る。2026-08-15 ユーザー決定で WordWrap から変更、既存図の折返しが
  変わることは承知の上）。このモードは `drawText` のフラグでは表現できないため、
  `TextItem.paint` は `drawText(rect, flags, ...)` ではなく `draw_text_block`
  （行単位の点描画）を使う。行送りは `QTextLine.height()` の累積・ベースラインは行ごとの
  `QTextLine.ascent()`（いずれも Qt ネイティブの値）。`lineSpacing()`/`ascent()`
  固定だった旧実装の「画面と SVG/PDF アウトラインの 1 行あたり ~0.3px ドリフト」
  「フォールバックフォント（欧文フォント指定＋日本語）でのベースラインずれ」も
  この統一で解消した。タブは全経路でスペース 1 個に正規化して扱う。2026-12-25 からは
  `text_outline.normalize_text` が改行の異体（CR・垂直タブ・U+2028/2029）を `\n` にそろえ、XML に書けない
  制御文字を除く（PowerPoint から貼った段落内改行＝垂直タブで SVG 全体が不正な XML になっていた）。
  画面・採寸・SVG・エディタが同じ関数を通る（SVG だけで落とすと、画面に代替字形が出て書き出しに出ない）。
  `TextEditorItem` には同一条件（documentMargin 0／同一 `QFont`／同一
  `QTextOption`／同一折返し幅／同一文字色／`valign_offset()` の手動 y オフセット）
  を与える。**一致することはピクセル比較テストで固定する**
  （`tests/test_text_editor_parity.py`: 通常描画と編集中描画を同一シーンで
  `QImage` へ render し不一致画素を 0.5% 未満に固定。日本語複数行 ×
  align/valign/bold/font_size の代表ケース・箱幅超過トークン・空テキストの
  プレースホルダ破線一致を収録）。編集中は親 `TextItem.paint` が本体テキストを
  描かず、エディタが唯一の描画源になる（空テキストのプレースホルダ破線のみ、
  親が編集中/非編集で共通に描く）。
- **編集中の外部モデル変更**: プロパティパネル等で font/color/align/幅高さが
  変わればエディタへ即座に再適用する。`text` 自体が外部から変わった場合は
  エディタの下書きで上書き確定せず、そのままキャンセルする（`TextItem._on_sync_geometry`）。
- **フォーカス**: `TextEditorItem` の bounding rect はテキストブロック高さ分
  しかなく、箱の残り（余白）は親 `TextItem` が受ける。`TextItem.mousePressEvent`
  が余白クリックでもエディタへフォーカスを同期的に戻し、キャレットも
  クリック位置に置く。`CanvasView` の ShortcutOverride ガードは
  `active_text_edit_item()`（`scene.focusItem()` ではない）を条件に印字可能
  キー等を accept し、QAction のショートカットに奪わせない。
- **保存/書き出し中の扱い**: crop/mask/ノード編集と同じ立場で、編集中でも
  Ctrl+S/Ctrl+E/自動保存は確定済みのモデルをそのまま書き出す（詳細は
  `.claude/working/architecture/export.md`）。
- **変換中の文字列（IME の preedit）**: `commit_text_edit` は先に
  `QGuiApplication.inputMethod().commit()` を呼び、それでも preedit が残っていれば確定文字列として
  エディタへ送ってから本文を読む（Ctrl+Enter・ツール切替・外側クリックで変換中の日本語が消えない）。
  キャンセルは `inputMethod().reset()`。

### 9.4b テキストの箱の寸法・余白・背景（2026-09-25 要望3・4・7）
- **上だけ字面まで詰める**（ユーザー決定）: `text_outline._layout_lines` が最初の行について
  ベースラインより上の字面の高さ `top_extent = max(その行の各フォントの typo ascender（OS/2
  sTypoAscender）, その行のインク上端)` を求め、`trim = first_line.ascent() - top_extent` だけ
  **ブロック全体を上へ詰める**（行間と下端のディセンダ余白はそのまま＝g/y が箱からはみ出さない）。
  字面が行の上端を超えるフォント（アクセント付き大文字など）では trim が負になり、箱が字面を
  含むまで広がる。全消費者（`measure_text` / `draw_text_block` / `text_to_path` / `wrapped_lines` /
  `valign_offset`）が同じ関数を通り、エディタは `valign_offset - text_top_trim` に置く。
  レイアウト結果は `_LAYOUT_CACHE`（上限 1024、超過で全消去）でメモ化。
- **コード上の余白 `TEXT_MARGIN`（8px）は縦横とも撤廃**。幅 = `ceil(自然幅) + 1`（折返しの丸め
  誤差に対する安全余裕）、`MIN_TEXT_WIDTH/HEIGHT` は空テキスト（プレースホルダ）のときだけ。
  既存図のテキストは箱の中で最大 trim ぶん（middle なら trim/2）上へ動く（要望どおりの変化）。
- **箱の追従**（`app/scene/items/box_follow.py::box_follow_geometry` が text/math の唯一の入口。
  パネル単一/複数・`update_objects`・`apply_style` が共有、`commit_text` も同じ高さ規則
  `refit_text_height` を使う）: 高さは「ちょうど内容に合っていた箱なら伸縮、ユーザーが手で広げた
  箱ならあふれるときだけ伸びる（縮まない）」——背景色の余白を作る手段が箱を広げることだけなので、
  後の編集で潰さない。本文の変更では幅を保つ（入力は固定幅で折り返す）が、**1 行ラベルの
  太字/斜体/フォント変更では幅も内容に合わせる**（`TEXT_MARGIN` 撤廃で余裕が 1px になり、太字を
  押しただけで単語が途中で折れる退行があったため）。整列（align）と縦位置（valign）のアンカー辺を
  保つので x/y も動くことがある。呼び出し側が x/y/width/height を明示したらそちらを優先する。
- **背景色**: `TextItem.paint` が最初に箱全体を塗る（編集モード・アウトライン分岐の前。編集中は
  エディタの内容に合わせて背景も伸びる）。SVG は §8 の text 参照。診断の `low_contrast` は自前の
  背景を最優先の背景色として扱う（白文字＋紺背景を誤警告しない）。
- **空テキストのプレースホルダ破線**は画面だけに描き、書き出し（PNG/PDF/クリップボード/エージェントの
  render）には出さない（`paint` の `widget is None` で判定。`scene.render()` は常に None を渡す）。
- **エージェントの `update_objects` で本文を変えるときだけ、内容ちょうどの 1 行ラベルは幅も測り直す**（2026-12-28。
  `api._remeasured_label`）。幅の指定が無く、箱がいまの本文の自然な大きさ（幅 0.5px・高さ 1px 以内）のときに限る。align の辺と
  valign の規則を保ち、同じ undo に入る。大きさを省いて作った「Q」を「Attention」に変えると、幅 19px のまま 1 文字ずつ
  折り返していた。手で大きさを変えた箱・複数行・パネル・インライン編集は従来どおり幅を保つ。
- 縦位置の既定は middle（§7.2）。作成直後は箱＝ブロックなので top と同じ見た目で、複数行を確定すると
  箱の垂直中心が保たれる（上下対称に伸びる）。

### 9.5 SAM3 選択的マスキング（旧: 背景除去の削除経緯）

**経緯**: かつて rembg（自動）＋ OpenCV GrabCut（手動補正）の2段構えの背景除去を実装していたが、専用の外部ツールの方が高品質・高使い勝手のため **2026-07-23 に全削除**した（自動背景除去は今もスコープ外。「## 12」参照）。その後、**「対象物以外を覆う/切り取る」選択的マスキングは 2026-07-27 にユーザー指示で正式スコープ化**し、SAM3 で実装した。

**仕様**（非破壊・SAM3 推論はマスク生成時のみ。**オンキャンバス編集モード方式** — 当初のダイアログ方式は 2026-07-27 に廃止し、crop モードと同じ設計文法でキャンバス直接編集に統一）:
- 起動: 画像を 1 つ選択 → オブジェクトメニュー「SAM3 マスク…」で**マスク編集モード**へ（`Sam3MaskController.start_mask_edit_action` → `MaskEditSession`。`app/ui/controllers/sam3_masking.py`）。
- キャンバス操作（`app/scene/items/mask_edit_overlay.py`、ImageItem の子オーバーレイ）: **左ドラッグ=正例ボックス（緑）/右ドラッグ=負例ボックス（赤）**、ボックス枠クリックで削除、候補ティントのクリックで採否トグル。モード中は画像をマスク非適用の素の表示にし、移動・ハンドルを無効化（crop モードと同じ）。
- パネル（`app/ui/mask_edit_panel.py`、プロパティドック最上部にモード中のみ表示）: テキストプロンプト・ステータス・覆い色（透明=切り取り）/不透明度・確定/キャンセル/マスクを解除。
- **自動検出**: ボックス変化・テキスト確定のたび `Sam3Worker`（QThread、generation カウンタで古い結果を破棄）が非同期推論。テキストとボックスは併用可。
- 確定/キャンセル: Enter・対象外側クリック・ツール切替・パネル確定で commit、Esc/キャンセルで破棄（`CanvasScene.active_mask_session` / `mask_mode_changed`、`CanvasView._handle_mask_key`/`_commit_mask_on_outside_press`、`ToolManager._commit_active_mask` — いずれも crop 追跡と対称）。
- 確定処理: 採用候補の論理和マスクを `assets/mask_NNN.png`（mode "L"、crop 前の元画像座標、255=対象物）として保存し、undo マクロ「SAM3 マスク」で `mask_src`/`mask_color`/`mask_opacity`/`mask_enabled`/`mask_prompt` を `SetPropertyCommand` 群として push（`Sam3MaskController.commit_mask` — ヘッドレステスト可能な公開 API）。キャンセル時はファイルを残さない。
- 合成: `app/graphics/image_pipeline.py` の `apply_mask_overlay()`（crop → brightness/contrast → mask の順、`apply_mask_if_any()` で共有)。**覆い色 null = 透明 = 切り取り**（対象外 alpha を落とす)。キャンバス表示・SVG・PNG/PDF の全経路が同一関数を通るため出力が一致する。
- 事後編集: プロパティパネル（`mask_color`=color_opt。単一の色スウォッチのメニューから「色を選択…」/
  `PropSpec.null_label`「透明（切り取り）」を選ぶ。`mask_opacity`、`mask_enabled`。
  `PropSpec.requires="mask_src"` で mask 保有時のみ表示）。再推論なしで変更可能。
- 推論層: `app/ai/sam3.py`（`Sam3Engine` シングルトン、`is_available()`、遅延 import、Qt 非依存）。CLI 検証は `scripts/smoke_sam3.py`。

### 9.6b 図形が多い図での応答（2026-12-26）

図形 300 個の図で、図形 1 個の追加・削除・z 順変更のたびに約 0.35 秒、300 個の複製・貼付・削除に
4〜9 秒かかっていた（→ 1 個の操作は約 10 ms、300 個のまとめ操作は 0.2〜0.5 秒）。原因は 3 つで、
どれも「1 個の変化に対して全部を作り直す」形だった。同じ形を戻さないこと
（`tests/test_bulk_edit_performance.py` が、時間ではなく**回数**で固定する）。

- **レイヤーパネルは変わった行だけを差し替える**（`LayerPanel._apply_row_diff`）。以前は並びが
  変わるたびに全行のウィジェットを作り直していた。並びが変わらない行（最長増加部分列）は残し、
  行の出し入れは連続する範囲ごとに 1 回にする（1 行ずつだと、そのたびに Qt が残りの全ウィジェットを
  配置し直す）。行の同一性は `obj.id` ではなく **`obj` のインスタンス**で比べる（行が `obj` を握って
  いるので、同じ id の並びを持つ別の文書へ差し替えた後、行の目・錠が前の文書を書き換えていた）。
  追加・削除・並べ替えでスクロール位置は保たれる（新しい行を自動で表示する処理は無い）。
  並べ替えで動いた行が現在行（Shift の範囲選択と矢印キーの起点）なら、動いた先を現在行にし直す
  （`NoUpdate`。自動スクロールは止める）。
- **選択中の item をまとめて除去するとき、`selectionChanged` を 1 個ごとに出さない**
  （`CanvasScene._remove_selected_item`）。選択がまだ残る間の通知は次のイベントループの 1 回に
  まとめ、選択が空になる除去はその場で出す。「入っているグループ」の解除は常に同期。
  その場で出すのをやめると、undo を通らない削除（`indexChanged` が来ない）の後、パネルが消えた
  対象の欄を持ち続け、直後のフォーカス移動で入力途中の値がその対象へ書かれる。
  - 選択が残る除去では、次のイベントループ（または `indexChanged`）までパネルが古い対象のフォームを
    持つ。`charta_exec` は全体を 1 マクロで包むので、その中の削除では `indexChanged` も閉じるまで来ない。
    この間に欄が確定されても書かないよう、**プロパティパネルは、対象が 1 つでも document から消えて
    いたら、その確定を丸ごと捨てる**。
- **全コネクタの引き直し 1 回につき、障害物の箱の収集は 1 回**（`CanvasScene.shared_obstacle_boxes`。
  `_reroute_connectors` の間だけ list で、最初のコネクタが集めた箱を残りが使い回す）。
- 経由点つきのコネクタ（§9.3c）は障害物を見ないので、無関係な図形の変更による全体の引き直しでは飛ばす。
  両端の図形と一緒に運ぶ移動では、経由点の有無によらず 1 本につき 3 回解く（図形 300・コネクタ 290 のグループ X で、
  経由点 0 / 1 / 3 個とも約 2 秒）。32 点の線 1 本を解くのは約 11 ms。
- **まとめて削除するときは、手前（並びの後ろ）から消す**（`EditController.delete_objects`。2026-12-28）。奥から消すと、消すたびに
  残り全部の z が 1 つずつずれ、`resync_z` が全 item の z を付け直す（2,000 個の削除が 12 秒 → 4 秒。全部を消すなら付け直しは 0 回）。
  残りの時間は、1 個ごとに全オブジェクトを見る `_rebind_dependents` と、dataclass の `__eq__` で探す `list.remove` / `index_of`。
- 残件: 新しいコネクタ 1 本につき経路を約 6 回解いている。`opacity` だけの `update_objects` でも
  コネクタ 1 本につき 3 回解く。コネクタ入りの 300 個の複製・貼付はまだ約 2 秒かかる。

### 9.6a 曲線とノード編集モード（2026-08 追加）

- クリックで通過点を置き、Catmull-Rom で自動スムーズされる曲線（`curve`、塗りつぶし可）。
- 作成 UX: ツール "curve"（ショートカット B）。左クリックで点を追加、Enter/ダブルクリック=開いたまま確定、
  始点付近クリック（3 点以上時）=閉じて確定、右クリック=開いたまま確定、Esc=キャンセル。
- 事後編集はダブルクリックで**ノード編集モード**に入る。**crop / SAM3 マスク編集と同じ設計文法**
  （オンキャンバス直接編集・専用オーバーレイ・確定/キャンセルの対称 API）で、アンカーをドラッグ移動、
  曲線上左クリックで追加、ノード右クリックで削除、Enter/外側クリック/ツール切替=確定（1 undo マクロ）、
  Esc=キャンセル。
- `app/graphics/curves.py`（Qt 非依存）が Catmull-Rom→ベジエ変換・SVG パス文字列生成の**唯一の真実源**。
  画面（`CurveItem._build_local_path`）と SVG（`svg_exporter._curve_path_d`）が同一関数を通ることで、
  画面と出力の食い違いを構造的に防ぐ。

### 9.6 その他 Must 機能
- Undo/Redo（`QUndoStack`）。ドラッグ移動は「離した時点」で 1 コマンドに集約（毎フレーム記録しない）。
- 整列・分布（align/distribute）、グリッド、スナップガイド。
- コピー/複製、z順操作 UI。
- 自動保存: 一定間隔＋終了時に `project.json` 保存、クラッシュ用 `.autosave` を別途書き出し。
- **画面/選択範囲を画像としてコピー**（2026-08-21 追加。項目7）: 「画面を画像としてコピー」
  （`Ctrl+Shift+C`）と「選択範囲を画像としてコピー」（`Ctrl+Alt+C`。発見性の主要動線は
  キャンバス右クリックメニュー）の 2 系統。どちらもクリップボード先はプロジェクト保存を
  伴わないので **undo エントリを作らない**。`app/export/png_exporter.py` の
  `render_artboard_image`/`render_region_image` が共有する `_render_scene_rect`（使い捨て
  `CanvasScene` render・不透過時の全面先塗り・`artboard_export_scale` による実効 DPI 一致）
  を経由するため、全面書き出しと領域コピーの見た目は構造的に揃う。選択範囲は
  `ExportController.selected_region()`（選択中アイテムの `sceneBoundingRect()` の和。
  矢じり・線幅のはみ出しを含む）。ヘッダーバーのコピーボタンはドロップダウンに
  「選択範囲をコピー」「透過背景でコピー」を持つが、そのメニューは**共有 QAction では
  なく `QToolButton.setMenu()`**（ボタン専用）に付ける——QAction が `menu()` を持つと
  Qt はその項目（編集メニュー内の同名項目）を常にサブメニュー扱いにしてクリックで
  `triggered` を出さなくなるため。

### 9.8 アートボードの自動フィットと直接リサイズ（2026-08-21 追加。項目9・10）

**px を変えたら dpi 維持・mm を再計算**（ユーザー決定）。`artboard_pixel_size` が書き出し px を
`mm/25.4*dpi` で出すため、mm をその逆算で置いたときだけ「**アートボード px = 書き出し px**」が
成立する。換算は `app/model/document.py` の `px_from_mm` / `mm_from_px` / `clamp_artboard_px` /
`artboard_with_pixel_size`（Qt 非依存）に一本化した（以前は同じ式が 5 箇所にコピーされていた）。
適用範囲は **px を変える経路だけ**: 初回画像の自動フィット / 紙のグリップ / 右パネルの px スピン。
**mm・dpi の手入力は px を変えない**（入稿寸法の指定を尊重し、キャンバスを勝手に拡縮しないため。
この場合だけ px ≠ 書き出し px に戻る）。既定アートボード（1920px / 170mm @ 300dpi = 2008px）と
既存プロジェクトの不整合は**そのまま残す**（既定を直すと新規ドキュメント全部の書き出し寸法が変わる）。

- **初回画像でアートボードを合わせる**（`ImageImportController`）: 「まだ何も始まっていない空
  ドキュメント」に限り、画像を原寸で (0,0) に置きアートボードを画像の px に合わせる
  （`SetArtboardCommand` → `AddObjectCommand` の **1 undo マクロ**）。発火条件は
  `objects` が空 / `next_id == 1` / `undo_stack.index() == 0` / `project_dir is None` の 4 つすべて。
  `document.base_dir` は判定に使えない（未保存でも一時ディレクトリが黙って入る）。
  `undo_stack.count()` ではなく `index()` を見るのは、複数同時ドロップの外側マクロが開いた時点で
  `count()` が 1 個分予約されてしまい 1 枚目が常に不発になるため。
  **アートボードを先に変えれば `compute_default_size` の縮小はバイパス不要**（収まるなら原寸を
  返す実装なので原寸がそのまま返る）。巨大画像は `ARTBOARD_PX_MAX` 以内へ**アスペクト維持で**縮める。
  `import_image_file(..., autofit_artboard=False)` の**既定 False は必須**——エージェントの
  `place_image` が同じ関数を呼ぶので、既定を True にすると明示 `set_artboard` を持つ
  クライアントの期待と衝突する（人間経路の 2 つだけが True を渡す）。
- **紙の右下グリップでドラッグリサイズ**（`CanvasView`）: グリップは
  **`CanvasView.drawForeground`** に描く。`drawBackground` に置くとアートボード全面を占める画像
  （項目9 の主要ケース）に隠れ、シーンに item として置くと `scene.render()` 経由で
  PNG/PDF/SVG に写り込む。`scene.render()` はビューの `drawForeground` を呼ばないので
  構造的に書き出しへ漏れない（**`super().drawForeground()` を必ず先に呼ぶこと**——既定実装が
  `scene.drawForeground`＝スナップガイドへ委譲している）。ドラッグ中は**モデルも `sceneRect` も
  変えず破線プレビューだけ**を描き、release で `SetArtboardCommand` を 1 個 push する
  （寸法が変わっていなければ push しない）。サイズはデバイス px 固定（ズーム非依存）、
  Shift で開始時の縦横比維持、下限は UI 側の 16px、上限は `ARTBOARD_PX_MAX`。
  crop / SAM3 マスク / ノード編集 / テキスト編集中は**押下も hover もアイコン描画も**抑止する
  （反応しないのに操作できそうに見えるのはアフォーダンスの嘘）。`ZoomPill` と重なる位置では出さない
  （浮遊ウィジェットがクリックを食う）。

### 9.9 日本語入力（IME）と Alt キー（2026-09-25 要望2）
- **主因は IME 未接続**: PySide6 の wheel に同梱の Qt には fcitx 用の入力メソッドプラグインが
  無く、`QT_IM_MODULE=fcitx`（im-config の fcitx5 環境）では Qt が compose にフォールバックして
  IME に一度もつながらない（左 Alt の切替も日本語入力もできない）。`main.py::
  _configure_input_method` が `QApplication` 生成の直前に、同梱プラグインに fcitx が無ければ
  `QT_IM_MODULE=ibus` に書き換え、fcitx5 の IBus フロントエンド経由で接続する（ibus-daemon が
  無く fcitx5 がある環境では `IBUS_USE_PORTAL=1`。空でない `QT_IM_MODULES` が設定済みなら尊重）。
  システムの fcitx5 プラグインを `QT_PLUGIN_PATH` で読ませる案は Qt の private ABI 不一致で不可。
- **副因は Alt 単押しのメニューバー移動**（Fusion の `SH_MenuBar_AltKeyNavigation`）。
  `app/ui/theme/__init__.py` の `_ChartaStyle(QProxyStyle)` を**アプリ全体に**設定して無効化した
  （ウィジェット単位の `setStyle(QProxyStyle)` は終了時に segfault するので禁止）。副作用: Alt で
  メニューバーをキーボード操作できない、Alt で開いているポップアップが閉じない（Esc は閉じる）。
  メニュー項目に `&` ニーモニックは元から無い。
- IME が有効になるのはテキスト入力欄にフォーカスがあるときだけ（編集していないキャンバスでは
  `ImEnabled=False` なので、V/R などのツールショートカットを IME が横取りしない）。

### 9.7 環境設定（Preferences）とカラーパレット（2026-08-15 追加）

`project.json`（プロジェクト固有）とは別に、**プロジェクトを跨いで生きるユーザー
環境設定**を `app/prefs.py`（Qt 非依存）が管理する。

- **置き場所**: `$CHARTA_CONFIG_DIR` > `$XDG_CONFIG_HOME/charta` > `~/.config/charta`
  の `prefs.json`。`load_prefs()`/`save_prefs()` はどちらも例外を外に出さない
  （壊れたファイル・非 UTF-8・権限エラー・書き込み不能は `warnings.warn` 1回に
  留め、既定値へフォールバックする。無音にしてよいのはファイルが無い＝初回起動
  のときだけ）。値は `from_dict()` で値域クランプ/列挙ホワイトリスト/色形式検証
  まで行う（px 1–20000・dpi 72–1200・font 6–128・stroke 0–50・autosave 0–600秒・
  routing∈{orthogonal,straight}・色は `^#[0-9A-Fa-f]{6}$`）。手編集や旧/他機の
  ファイルの不正値で本体（Qt の C++ 層）が落ちないことがここでの責務。
- **複数プロセス間のマージ**: `save_prefs()` は渡された `Preferences` を丸ごと
  書き戻すため、GUI とヘッドレス常駐（§15）が同時に動いていると後勝ちで消し合う。
  ウィンドウジオメトリ/グリッド/スナップの自動記憶、環境設定ダイアログの確定は
  `update_prefs(**changes)`（ディスクを読み直し→指定フィールドだけ上書き→保存）
  を使い、無関係なフィールドを巻き戻さない。
- **カラーパレット**: `app/model/palettes.py`（Qt 非依存）に 6 種ビルトイン
  （material/apple/seaborn_deep/tableau10/okabe_ito/kusumi、各 8 色）。
  環境設定で選ぶと (a) 色のドロップダウン（`ColorSwatchButton`、§9.2）と「色を選択…」の
  ダイアログのパレット行に載る、(b) 新規図形の初期色（線を既定で持つ型の線色と文字色。
  塗りと、線なしが既定の rect/ellipse の線には介入しない）、(c) 「このプロジェクトに styles として
  登録」ボタンで `document.styles` へ 1 undo ステップで登録できる。
- **色ダイアログは `SimpleColorDialog`（`app/ui/widgets/simple_color_dialog.py`）だけ**
  （2026-09-25 要望12）。パレット 8 色の行（主）・基本色 8 色（`palettes.BASIC_COLORS`）・HEX 入力・
  OK/キャンセルのみで、スペクトル/明度ピッカー・HSV/RGB スピン・カスタム色は無い。アプリ内で
  色ダイアログを開く経路はすべて `SimpleColorDialog.get_color(initial, palette, parent, title)`
  （テストの差し替え口）を通る。Qt 標準の色ダイアログとそのカスタム色（`setCustomColor`）は
  廃止し、`app/` に名前が残らないことをテストで固定している
  （`tests/test_prefs_dialog.py::test_qcolordialog_is_not_used_anywhere_in_the_app`。コメント中の
  言及も検出するので、説明で旧名に触れるときは書き方に注意）。
- **新規オブジェクト/アートボードの既定**: `ToolManager._apply_pref_defaults`
  がフォント/線幅/コネクタ routing/初期色を、`_default_document()` がアートボード
  既定を適用する（`prefs` を渡さない 0 引数呼び出しは互換のため残しつつ、
  `MainWindow`/`ProjectIOController` は `self.prefs` を明示的に渡す）。
  text/math は生成直後に**実際に使うフォント**（prefs/sticky defaults 適用後）
  で再採寸してから push する（採寸を先にしてしまうと、大きい既定フォントサイズで
  作った瞬間から文字があふれる／math は箱にフィット描画のため設定が無効になる）。
- **sticky defaults（style memory）とのリセット**: `ToolManager._style_memory`
  は同種オブジェクトを一度でも作ると以後その値を優先し続ける。環境設定で作成
  既定（フォント/線幅/routing/初期色）を実際に変更して確定したときだけ、
  `ToolManager.clear_style_memory()` を呼んで「設定変更直後は新しい既定が効く」
  を成立させる（無関係な設定変更では sticky defaults を消さない）。
- **書き出しの確認レス化**: `export_confirm=False` なら `ExportController` は
  アウトライン化/PNG透過の確認ダイアログを出さず prefs の既定値をそのまま使う。
  確認する場合も既定ボタンを prefs 値に合わせる。エージェント経由の
  `export_file`（`app/agent/api.py`）は意図的にこれらの prefs を参照しない
  （明示引数のみで完結させる方針）。
- **ウィンドウジオメトリの復元**: 前回終了時の `[x,y,w,h]` を復元する際、
  最小サイズ（640×480）未満・タイトルバー相当の帯がどの画面とも交差しない
  場合は既定ロジックへフォールバックし、それ以外は交差した画面の利用可能領域へ
  クランプする（4K モニタ後にノート単体で開いても画面外に出ない）。最大化中の
  終了は `normalGeometry()` を保存する（スキーマは変えず「次回が画面いっぱいの
  非最大化ウィンドウになる」実害だけ防ぐ）。
- **設定ダイアログ**: `app/ui/prefs_dialog.py`（house style は `math_item.
  edit_latex` と同じ QDialog + QDialogButtonBox）。フォント欄はプロパティパネルと同じ
  `FontFamilyCombo`（§9.2）で、ユーザーが実際に選んだ（`family_chosen`）ときだけ新しい family を
  採用し、未操作なら渡された値をそのまま持ち越す（未インストールフォントの環境で開いた
  だけで既定フォントが別名に化けるのを防ぐ）。背景色ボタンは**ダイアログ内で選択中の**パレットを使う。
- **`math_fontset`**（2026-08-21 追加。既定 `"cm"` = Computer Modern、論文標準）:
  選択肢は `"cm"/"stix"/"stixsans"/"dejavusans"/"dejavuserif"`。ホワイトリストは
  `app/prefs.py` の `MATH_FONTSET_VALUES` と `app/math/mathtext_render.py` の
  `MATH_FONTSETS` の**二重管理**（`app/math/` を設定層に依存させない既存の境界を
  守るため prefs を import しない。値を変えるときは両方直すこと）。不正名は
  matplotlib が `ValueError` を投げると `MathRenderError` に化けて**全数式が
  プレースホルダになる**ため、このホワイトリストが防波堤。環境設定の変更は
  `set_math_fontset()`（プロセス全体のモジュールレベル現在値。`app/ui/theme/
  tokens.py` の `_set_current_theme` と同じ立場）→ `MainWindow.
  _refresh_math_rendering()`（シーンの全 `MathItem` を `invalidate_render_cache()`
  で再レンダリング）の経路で反映する。**モデル（`latex`/`font_size`）は触らない**
  ため undo エントリは作らない。fontset で数式の自然アスペクト比は変わるが、
  画面は `MathItem._natural_fit_rect` の箱内センターフィットで歪まず、SVG 出力側も
  `preserveAspectRatio="xMidYMid meet"`（`"none"` ではない）で同じ扱いになる。
- **`copy_transparent`**（2026-08-21 追加。既定 `False`）: 「画面/選択範囲を画像として
  コピー」時の透過背景。`export_transparent_png`（ファイル書き出し用）とは**別
  フィールド**——貼り付け先の PowerPoint は不透過が欲しい／ファイル書き出しは
  透過が欲しい、が普通に併存するため。設定ダイアログに UI を持たず、コピー用
  ドロップダウンメニューの「透過背景でコピー」トグルから `update_prefs(
  copy_transparent=...)` で直接マージ保存する。

---

## 10. 単位系・座標の規約
- **内部座標は px で一本化**。アートボードが `physical(width_mm, target_dpi)` を持ち、UI 表示や出力時に px↔mm を換算する。
- 混乱防止のため、モデル内では mm を持たない（アートボードの物理設定のみ）。

---

## 11. 実装フェーズ（Claude Code はこの順で段階実装する）

各フェーズ末で動作確認できる状態にすること。

1. **土台**: `Document` モデル＋`objects.py`（rect/ellipse/line だけ）＋`CanvasScene`/`CanvasView`（ズーム/パン）＋矩形の追加・選択・移動・リサイズ。`project.json` 保存/読込。
2. **アンドゥ＋プロパティパネル**: `QUndoStack` 導入、rect/ellipse/line のプロパティ編集（数値入力含む）。
3. **画像**: 取り込み（`assets/` 複製）、表示、クロップ、明るさ/コントラスト。
4. **矢印・フリーハンド・テキスト**: 矢じり形状、`QPainterPath` 筆跡、テキスト編集。
5. **エクスポート**: PNG（高DPI）→ PDF（`scene.render`）→ SVG（自前シリアライザ、テキストのアウトライン化）。この順。
6. **数式**: matplotlib mathtext → SVG → `QGraphicsSvgItem`、再編集。PDF/SVG 出力での埋め込み確認。
7. **コネクタ**: アンカー・追従・接続先削除時の固定化・orthogonal ルーティング。
8. **仕上げ Must**: 整列/分布、グリッド、スナップ、グループ化、レイヤーパネル、自動保存、物理サイズプリセット。
9. ~~背景除去（任意依存）~~ → 実装後、2026-07-23 に削除（スコープ外化。「## 12」参照）。
10. **SAM3 選択的マスキング（任意依存 `sam` グループ）**: 2026-07-27 追加（「## 9.5」参照）。

---

## 12. 既知の制約・将来拡張（スコープ外）
- SVG 出力のフォント/画像/SVG アイテムの Qt 標準経路は不安定 → 自前シリアライザで回避する（本設計の前提）。
- mathtext は LaTeX 完全互換ではない → 将来 `usetex=True` 切替を用意する余地を残す。
- 将来拡張（v1 では実装しない）: サブ図ラベル自動採番 (a)(b)(c)、簡易レイヤーの高度化。
- **明示的にスコープ外**: `.pptx` 取り込み/書き出し、スケールバー、**自動背景除去（rembg 等のワンクリック全自動系）**。自動背景除去は一度実装した（rembg + GrabCut）が、最先端の外部ツールに品質・使い勝手で劣るため 2026-07-23 に全削除した。再実装しないこと。ただし **SAM3 選択的マスキング（「## 9.5」）は 2026-07-27 に正式スコープ化済みで、この除外に含まない**。

---

## 13. コーディング規約・注意
- モデル層（`model/`）に PySide6 を import しない（テスト容易性・分離のため）。
- `app/graphics/`・`app/model/` は PySide6 を import しない（Qt 非依存の共有層。`app/graphics/` は model のみに依存可）。
- `app/ai/` も PySide6 を import しない（model のみに依存可）。torch/transformers は**関数内遅延 import**とし、`import app.ai.sam3` 自体は sam グループ未導入環境でも成功し軽量であること（起動時に重い import を走らせない）。
- モデルへの変更は必ず `QUndoCommand` 経由。ビューやパネルからモデルを直接変更しない。
- 重い数値処理を Python の for ループで書かない（NumPy/QPainterPath に委譲）。
- 型ヒントを付ける。`ruff` / `black` を CI 相当のローカルチェックに使う。

---

## 14. 新オブジェクト型追加手順書

新しいオブジェクト型の追加は各レイヤへの **加法的登録のみ** で完結する（すべて追記のみ・既存分岐の編集不要）。登録のほかに確認する表・集合（アイコン・診断の型集合・テストの表など。2026-12-28 の grid の追加で分かったもの）もスキルに書いてある。具体的な 5 ステップの手順はスキル `add-object-type`（`.claude/skills/add-object-type/SKILL.md`）を参照 — 型追加の作業時に自動ロードされる。

---

## 15. エージェント制御サーバ（MCP、2026-07-28 追加）

外部の AI エージェント（Claude Code 等）が **動作中の charta を操作し、キャンバスを画像として読める**ようにする層。設計判断の詳細は `.claude/working/architecture/agent.md`。

### 構成: MCP は本体に埋め込まず、別プロセスの stdio ブリッジにする

```
Claude Code  --stdio(MCP)-->  tools/charta_mcp.py   ← ここだけが mcp SDK に依存
                                    |  JSON-RPC 2.0 / 改行区切り
                                    |  Unix ソケット $XDG_RUNTIME_DIR/charta/<pid>.sock (0600)
                              charta 本体（app/agent/host.py → api.py → commands/）
```

**なぜ分離するか**（実装時の判断根拠。安易に「1 プロセスに寄せる」リファクタをしないこと）:
- Blender / Krita / Unity / Godot MCP はすべてこの形（本体は素の IPC、MCP は外のプロセス）。埋め込みは Figma だけ。
- **本体の依存が 1 個も増えない**。`QLocalServer` は導入済みの QtNetwork。`mcp` は starlette / uvicorn / cryptography など 13 個を引き連れてくるが、それは `[dependency-groups] agent` に隔離される（`sam` と同じ流儀）。
- HTTP トランスポートは Claude Code 側にリクエスト単位 60 秒の上限があり、人間がモーダルダイアログを開くと落ちる。stdio には無い。
- ローカル HTTP ポートは DNS リバインディングの CVE 対象（CVE-2025-66416, mcp SDK）。**0600 の Unix ソケットならブラウザから到達できず、この脆弱性カテゴリが構造的に消える。**
- MCP 仕様と SDK が移行期。ブリッジ 1 ファイルに隔離しておけば `app/` は無傷。

### 不変条件（破ると壊れる）

1. **`QLocalServer` は GUI スレッド上で動かす。** `readyRead` は Qt のイベントループから来るので、ワーカースレッドもフューチャも要らない。`Document` / `QUndoStack` / `QGraphicsItem` への同時アクセスがそもそも起きない。長時間処理（SAM3）だけを `app/agent/jobs.py` でジョブ化する。
2. **1 RPC = 1 undo マクロ**（ラベル `AI: …`）。空マクロを作らない（`_LazyMacro` は最初の push で開く）。`begin_undo_group` / `end_undo_group` のような跨ぎ API は提供しない（閉じ忘れで人間の Ctrl+Z が恒久的に死ぬ）。
3. **検証が全件通るまで 1 つも適用しない**（`app/agent/validate.py` は純粋関数）。エラーには `allowed` / `suggestion` / `corrected_call` を付ける。
4. **`render_canvas` はファイルパスを返す。** MCP のインライン base64 画像はクライアント側でテキスト扱いになり数万トークン消費し、出力上限にも掛かる。
5. **busy ゲート。** モーダルダイアログはネストしたイベントループを回すのでキューされたイベントは配送され続ける。「ダイアログ中は自然に止まる」は成り立たないため、変更系 RPC はモーダル / ポップアップ / ドラッグ中 / 曲線の下書き / crop / マスク編集 / 曲線ノード編集 / テキスト編集を明示的に弾く（読み取り系は通す）。
6. **サーバ側は int の id しか持ち越さない。** `_replace_document` 後は同じ id が別オブジェクトを指す（`Document.uid` / `revision` で検知できる）。
7. `app/agent/schema.py` は `OBJECT_REGISTRY` + `PROPERTIES` + dataclass フィールドから**拒否リスト方式**でスキーマを生成する。「## 14」の手順で型を足せば、サーバに手を入れずにエージェントが新型を操作できる。

### 起動と登録

```bash
uv run --no-sync python main.py                              # 既定で自動 listen（UI はステータスバーの表示のみ）
uv run --no-sync python main.py --no-agent-server            # 無効化
uv run --no-sync python main.py --no-agent-exec              # charta_exec だけ無効化
QT_QPA_PLATFORM=offscreen uv run --no-sync python main.py    # ヘッドレスのエージェント常駐サービス

uv sync --group dev --group sam --group agent      # agent は他グループと並べて sync（「## 3」の注意）
claude mcp add charta -- uv run --directory <リポジトリ絶対パス> --no-sync python tools/charta_mcp.py
```

> 登録コマンドの注意（2026-08-15 修正）: 以前の記載 `uv run --group agent python tools/charta_mcp.py`
> は使わないこと。`uv run` は暗黙に **exact sync**（指定グループ以外の削除）を行うため、
> ブリッジが起動するたびに sam グループ（torch ≒ 数 GB）が venv から消える。`--no-sync` で
> ブリッジ起動を venv 無改変にし、mcp 依存は上の `uv sync` 行で入れておく。`--directory` は
> Claude Code がどの cwd からブリッジを起動しても動くようにするため。登録は
> セッション開始時に接続されるので、追加した**次のセッションから** `mcp__charta__*` が使える。

手打ちデバッグ:
```bash
printf '{"jsonrpc":"2.0","id":1,"method":"describe_state","params":{}}\n' \
  | nc -U $XDG_RUNTIME_DIR/charta/<pid>.sock
```

### 引数形の統一と往復削減（2026-08-07、破壊的変更）

外部エージェントが実際にこの API で図を描いたところ、**11 RPC 中 3 回が引数形の取り違えによる往復**だった。その実測に基づく改修:

- **全バッチメソッドの配列引数は `items`、要素はフラット**（`create_objects` / `update_objects` / `move_objects` / `connect_objects`）。`update_objects` の `{id, set: {...}}` は廃止。旧引数名で呼ぶと `renamed_argument`、旧要素形なら `legacy_shape` が `corrected_call` 付きで返る。**`items` は既定 `None`** にしてある — 必須位置引数のままだと「旧引数名だけを送る」という現実の呼び方が素の `TypeError` に潰れ、用意した誘導が届かないため。
- **「作る → つなぐ」は 1 往復**: `create_objects(items=[{"ref": "A", ...}], connections=[{"source_ref": "A", "target_ref": "B"}])`。検証は items も connections も全件先行（不変条件 3）、適用は 1 マクロ（不変条件 2）。`connect_objects` は `_plan_connections` / `_apply_connections` を共有する薄いメソッド。
- **`render` の既定を軽く**: `path` / `view` / `warnings` のみ。可視オブジェクト全件の bbox は `include=["objects"]` で opt-in。
- **エラーが誤誘導しないこと**を最優先する。他の型に実在するキーには difflib の曖昧候補を出さず `key_not_on_type` で「持っている型」を返す（近い名前を正解と信じて再送 → また失敗、という往復を生むため）。`corrected_call` が実シグネチャに通ることは `tests/test_agent_methods.py::test_corrected_calls_bind_to_the_real_signature` が恒久的に守る。

### メソッド引数スキーマと発見性（`app/agent/methods.py`、2026-08-07 追加）

`describe_schema` はオブジェクトのプロパティしか返さず、メソッドの引数形（バッチ
要素はフラットか・配列引数の名前・廃止された引数名）が機械可読で引けなかったのが
実地の往復増加の原因だった。`app/agent/methods.py`（Qt 非依存。`app/agent/api.py`
を import しない——`schema.py` と同じ循環回避の向き）に `METHOD_SPECS` として
全 RPC メソッド（`charta_exec` を含む）の要約・バッチ要素の形・実例・廃止された
引数名をまとめ、`AgentAPI.describe_schema(type=None, method=None)` の `method` 引数
で 1 メソッドに絞って引けるようにした。`describe_state` の `capabilities.exec` は
`charta_exec` の名前空間・タイムアウトを開示する。詳細は
`.claude/working/architecture/agent.md`「## メソッド引数スキーマ」を参照。

### 図の破綻を機械可読に点検する: critique / layout_objects / apply_style / move_objects の relative（2026-08-07 追加）

エージェントが `render_canvas` で目視するしかなかった「画面外・切れ・重なり・文字あふれ」等の
点検と、「座標を計算して並べる」「見た目をまとめて配る」を宣言的 API に落とし込んだ。

**診断層は 2 段構え**（速度とスレッド安全性のための分離）:
- `app/graphics/diagnostics.py`: Qt 非依存の純関数。`Document` のスナップショット
  （dataclass。bbox・テキスト採寸済みの寸法などを先に確定させたもの）を受け取り、
  `CHECK_NAMES` の 9 種を検出する: `offscreen`（完全に外で描かれない）/ **`clipped`**
  （一部がはみ出しており書き出すと切れる。2026-08-07 追加 — 画面上は「端に寄って
  いる」ようにしか見えないのに論文図では実害がある、最も気づきにくい破綻）/
  `degenerate` / `overlap` / `occluded` / `text_overflow` / `low_contrast` /
  `small_text` / **`invisible`**（rect/ellipse/curve が塗りも線も持たず完全に不可視。
  2026-09-25 追加）。`invisible` の修正案は**塗りではなく線（stroke/stroke_width）を戻す**
  ——塗りを戻すと、開曲線が塗りの塊になり（曲線は既定の塗りの対象外）、画像の上に
  意図して置いた塗りなしの枠が下の画像を隠すため。`Document` にも Qt にも触れないので、
  ワーカースレッドへ出しても競合しない。
- **修正案は「送り返せば直る」ことが要件**。例えば `clipped` でアートボードより
  大きいオブジェクトに「動かす」案を返すと、送り返しても同じ警告が出続けて往復が
  終わらない。この場合は縮める案を返す（`fits` フラグで分岐）。収束することを
  `tests/test_agent_api.py` が固定している。
- **`small_text` は実際に描かれる px で判定する**（2026-12-28。§7.2 の注釈）。閾値は出力実寸 6pt で、
  丸めで出たり消えたりしないよう 0.05pt の許容を持つ（`is_small_text`）。大きくする案は、検出と同じ述語を
  満たす最小の整数 px から逆算する（`smallest_readable_px` → `font_size_for_px`。1 回で消える）。
  既定アートボード（1920px / 170mm）の既定 18pt は 24px = 6.02pt で所見なし、px = 書き出し px のアートボード
  （2008px / 170mm）では 5.8pt で出る。既定の math 18 は 4.5pt で出る（実際に小さい）。
- **図形の中に置いた文字（`text_overflow` の `host_shape`）** は、ラベル先が楕円のとき、文字の箱の 4 隅ではなく
  **描かれる文字の矩形**（`text_outline.text_block_rect`。画面と同じ関数）の 4 隅で判定する。以前は、楕円と同じ箱に
  置いた text（説明文が勧める置き方）が必ず誤検出になり、案を送っても同じ所見が出続けた（円の中の「+」）。
  矩形の検出は変えていない。修正案は楕円・矩形・画像とも `diagnose._suggest_host_fix` 1 つで、検出と同じ述語
  `diagnostics.inside_host` で合否を見る: (1) 箱ごと入るなら移動、(2) 背景なしの text は**font を変えず、箱を文字の
  矩形まで縮めてラベル先の中央へ置く**（箱を dx/dy で動かす案は、大きい箱がラベル先の外へずれて overlap / clipped を
  新しく作った）、(3) font と箱を縮める、(4) どれも駄目なら案なし。縮めると出力で 6pt を下回る・紙からはみ出す
  ときは案を付けない（small_text や clipped の案と往復するため）。
  - 既知の制約: 判定は字面ではなく行の箱で見るので、小さい円では実際に収まっている文字にも出ることがある
    （40px の円に「×」20pt。案は 1 回で収束する）。ラベル先の中央に別の図形・文字があると、overlap の案と往復する
    ことが残る。箱を縮めた text は、後から本文を伸ばすとすぐ折り返す（自然寸法の text と同じ状態）。
- `app/agent/diagnose.py`: GUI スレッドでスナップショットを作る側。text の採寸
  （`text_outline.measure_text` の QTextLayout エンジン）など Qt が要る処理はここで行い、`diagnostics.py` の純関数へ渡す。
  遅延評価（要求された検査だけ採寸する）と revision キャッシュ（同じ revision の
  スナップショットを再利用する）を持つ。

**`critique(checks=None, ids=None, include_suggestions=True, async_=False)`**:
読み取り専用の診断。各所見に `corrected_call`（`move_objects` / `update_objects` /
`order_objects` のいずれか、そのまま送れる形）が付く。`render` で PNG を目視するより
安く判定もぶれないので、描いた直後に呼ぶのが想定用途（`render(include=["warnings"])`
も同じ検査を返すが `corrected_call` は付かない）。`async_=True` でワーカースレッド
実行 + `job_id` を返す（オブジェクトが数百ある図で GUI を固めないため。解析が純関数
であることがこれを安全にしている）。

**`layout_objects(ids, mode="row", gap=40.0, gap_y=None, columns=None, align="start", origin=None, force=False, undo_label=None, expect_revision=None)`**:
（2026-12-28 から MCP ツールは無く、`charta_exec` の中で `api.layout_objects` と呼ぶ。`apply_style`・`arrange_objects` も同じ）
行/列/グリッドに座標を**計算して**並べる（`arrange_objects` は既に置かれている箱を
揃えるだけで座標を作らない）。並ぶ順は `ids` の配列順。`mode="grid"` には `columns`
が必須で、列幅は各列の最大幅、行高は各行の最大高。サイズは変えず位置だけを変える。

**`apply_style(ids, style=None, from_id=None, keys=None, save_as=None, force=False, undo_label=None, expect_revision=None)`**:
見た目キーの束を複数オブジェクトへ 1 undo ステップで配る。束の指定は
`style={...}`（その場限り）/ `style="登録名"`（`save_as` で `project.json` に
登録済みのもの）/ `from_id=7`（既存オブジェクトの見た目をコピー）の 3 形いずれか
1 つ。型によって持つキーが違う（text/math は `fill`/`stroke` ではなく `color`）ため、
持たないキーは黙って捨てず `skipped` として報告する（`update_objects` は同じ状況を
`key_not_on_type` でエラーにするので、混在した型への配布はこちら）。

**`move_objects` の `items` 要素に `relative` 形が追加**:
`{"id": 9, "relative": {"to": 3, "side": "below", "gap": 40, "align": "center"}}`。
`side` は above/below/left_of/right_of/inside、`align` は start/center/end、
`gap` 既定 24。要素は配列順に解決するので、同じ呼び出しの中で先に動かした
オブジェクトを後の要素の基準にできる（「A の下に B、B の下に C」が 1 往復）。

### 線のラベルとエージェント（2026-12-25 追加）

- line / arrow / connector の説明文は、別の text を重ねずに `label` に書く（線に付いて動く。§9.3a）。
  `create_objects` の items・connections、`connect_objects`、`update_objects` で書ける。線に `text` /
  `font_size` / `font_family` / `color` / `background` を書いた場合は、`key_not_on_type` に対応する
  `label_*` の suggestion を付ける（曖昧一致ではなく確定した対応表）。`label_offset` に数 1 個を渡したら
  `[dx, dy]` の形を `corrected_call` 付きで案内する。
- `get_scene` の summary / outline は、ラベルがある線に `label` を出す（無ければ省く）。出さないと、
  エージェントは既存のラベルに気付かず text を重ねる。
- 診断の `part="label"` の所見には、`label_position` / `label_offset`（`small_text` は `label_font_size`）を
  書き換える `update_objects` の `corrected_call` が付く。移し先は `app/agent/diagnose.py::_LabelPlanner` が
  決める: アートボードに収まり、自分の線を隠さず、図形を部分的に欠かず、**他の線・他のラベル（同じ
  critique で先に決めた移し先を含む）に掛からない位置を優先**し、無いときだけ条件を落とす。`overlap` は
  欠かない位置が無ければ案を付けない（収束しない案を返さない）。文字を大きくする案は、大きくした箱が
  何かに掛かるなら位置も同じ item に入れる。**修正案が別の破綻を新しく作り、次の critique が何も言わない**
  のが最悪の失敗なので、候補の判定を緩めるときはこの点を確かめる（`tests/test_line_label_suggestions.py`）。
  同じラベルの探索は 1 回にまとめ、判定は NumPy で行う（密な図で 2 分以上固まっていた）。
  - **移し先の規則（2026-12-26）**。どの段でも、ラベルの箱の縁から自分の線までが
    `max(64px, 箱の高さ)` 以内の位置だけを使う（離れると、どの線のラベルか分からなくなる）。
    段 0 = 図形を欠かず、他の線・他のラベルに掛からない。段 1 = 図形を欠かない。段 2 = 収まるだけ。
    **段 1・2 は、いまの箱が掛かっていない線・ラベル・図形に新しく掛ける位置を選ばない**（密な図で、
    移し先が別の線に掛かり、次の critique に新しい所見が出ていた）。先に決めた別のラベルの移し先には、
    どの段でも重ねない。
  - 線・ラベルとの重なり（`other_part` つき）と `small_text` の案は段 0 のときだけ付ける。
    置き場が無ければ `corrected_call` を付けない（相手の線のアンカーや経路を変える・相手のラベルを
    動かす・`label` を短くする・図形の間隔を広げる、で直す。ツールの説明文に書いてある）。
    ラベル同士の所見は、奥のラベルに置き場が無ければ手前（`other_id`）のラベルを動かす。
  - ラベルを図形の内側へ丸ごと移してよいのは、自分の線がその図形の中を通っているとき（枠・背景
    パネル）だけ。線より手前で塗りがある図形・画像（半透明でもラベルが読めなくなる）と text / math の
    中へは移さない。**いまその範囲にあるラベルも、範囲の中では動かせないので案が付かないことがある**
    （ツールの説明文に書いてある。外接矩形で「既に入っているから可」にすると、楕円の隅で見えている
    ラベルを楕円の下へ隠す案が出て、次の critique は黙る）。塗りつきの curve は所見の対象ではないが、
    **線より手前にあるものだけ**移し先で図形と同じに避ける（奥に敷いた細胞・領域の縁は避けない。
    避けると、ラベルが自分の線を離れて別の線のそばへ移り、critique は何も言わない）。
  - 余白は 3px、取れないときでも 1px（診断の許容量）は空ける。許容量を使い切る位置は、接続先が
    1px 動いただけで所見が戻る。文字を大きくする案の「線からの距離」は、大きくした後の寸法の下限で測る。
  - 検証は、変更前後を同じ図集で数えて比べた（49 図・密な図・乱数 400 枚と 900 枚）: 案を全部
    送った後に、送った所見が残らない・新しい所見が出ない・黙る破綻（文字の上・無関係な図形の中・
    手前の図形の下・遠すぎる位置）が出ない。規則を足すと別の図で別の指標が悪くなる（今回 3 回
    作り直した）ので、候補の判定を変えるときはこの 3 つを数え直すこと。
  - 既知の制約: 段 1・2 の「新しく掛けない」は幾何で見るので、箱に入っていても所見になっていない線
    （同じ経路の往復の線・手前の図形に隠れた線）は「いま掛かっている」扱いになり、移した先でその線が
    現れると新しい所見が出る（次の critique が検出する。格子の乱数 600 図で 2 件）。
    矢じりだけが掛かる重なり・角丸の大きいコネクタの角・freehand と curve の線は
    所見の対象外。回転した図形と楕円は外接矩形で判定する。密な図（ラベル付きの線が数百本）では
    所見が数千件になり、応答が大きく遅くなるので、`ids` / `checks` で絞る。案の探索は
    背景なしのラベルが多い図で変更前の 2.6〜3.6 倍かかる。
- まとめ選択（`select_exactly`・グループ展開）は `selectionChanged` を 1 回だけ出す（1 個ごとにパネルを
  作り直すと、ラベル付きの線 100 本の選択に数秒かかっていた）。複製・貼付・複数画像の取り込みの後の
  選択も `select_exactly` を使う（§9.6b）。

### 経由点・座標の検証・ロックとエージェント（2026-12-28 追加）

- **経由点**（§9.3c）は connector の `waypoints` キーで書く（`create_objects` の connections・`connect_objects`・
  `update_objects`。`[]` で自動の経路に戻る）。説明は `schema._WAYPOINTS_NOTE`・`methods.py`・`tools/charta_mcp.py` の
  3 か所に同じ文面で置いてある（曲がり角にしたい座標を渡す・間の図形を避けない・片方だけ動かしても動かない）。
  - 検証（`validate._waypoints_error`）: 点の形の崩れ（平らな数列・`{"x":..,"y":..}`）は直した形を `corrected_call` に付ける。
    点数は「32 以下、または今の点数以下」（接続先の削除で焼き込まれて 32 を超えた線も、減らす方向には書ける）。
    別名（`validate._WAYPOINT_ALIASES`。`via` / `bends` / `route` / `corners` など。`route` は両端を除いた値を案にし、
    「最初と最後は線の両端なので除く」と伝える。説明文にも「`route` を書き戻すときは両端を除く」と書いてある）と、
    line / arrow に書いた `waypoints` は、connector の
    `waypoints` への案を付ける（line の接着キーは引き継がない）。
  - 読み取り: `get_scene(detail="full")` のコネクタ、`create_objects` の `connectors`、`connect_objects` の `created` は、
    解いた経路の点列 `route` を返す（経由点を置く前に、いまの折れ点を知るため）。
  - `move_objects` は、両端と一緒に運んだ経由点つきコネクタを `carried`、取り残したもの（片方だけ動いた・ロック済み）を
    `waypoints_left` で返す。`update_objects` / `arrange_objects` / `layout_objects` も `waypoints_left` を返す。
  - 診断: 経由点が紙の外にある `clipped` / `offscreen` は、経由点を内側へ寄せる `update_objects` の案を付ける
    （`diagnose._suggest_waypoint_clamp`）。解き直して所見が消え、**元の経路が通っていなかった図形を新しく通らない**ときだけ
    （コネクタの貫通は critique が言わないので、黙った破綻になる）。貫通は外接矩形ではなく実際の形
    （回転矩形・楕円・角丸。`boxes.segment_crosses_shape`）で見る。curve / freehand は外接矩形のまま。
- **座標は有限で絶対値 1e7 まで**（`validate.COORDINATE_LIMIT`）。点・経由点・固定端・`x`/`y`/`width`/`height`・
  `move_objects` の dx / dy / to / gap・`layout_objects` の gap / origin・`place_image` の位置が対象。以前は 1e12 や inf が
  一部だけ適用され、Qt 側で図が壊れた。数値の文字列（`"10"`）も拒否する。
  `set_artboard` も適用の前に全引数を検証する（px 1〜20000、dpi 72〜1200、mm は 0 より大きく 10000 以下。以前は NaN が
  例外を返しつつ適用され、以後の読み取りが全部失敗した）。`layout_objects` の `columns` は有限の整数だけを受け、対象の数で
  頭打ちにする（1e300 で固まっていた）。`place_image` の width が 0 以下なら拒否する。NumPy の数値（`np.int64` など。
  `charta_exec` の中で普通に出る）は通す（判定は `numbers.Real`）。上限は `describe_state` の `limits.coordinate_abs_max` に出る。
- **`move_objects` はロック済みを動かさない**（`force=true` が無ければ `validation_failed`、要素の code は `locked`。何も動かさない）。
  以前は `move_objects` だけがロックを見ていなかった。MCP ブリッジは `force` を true のときだけ本体へ送る（古い本体に
  つないでも、`force` なしの移動は通る）。
- **critique は、ロック済みのオブジェクトを書き換える修正案を付けない**（`move_objects`・`update_objects`・`order_objects` とも。
  所見は残す。判定は `diagnose.suggest_fix` 1 か所）。以前は、送ると `locked` で失敗する案や、`ok` のまま何も変わらない
  `order_objects` の案が出ていた。ロック済みの奥のラベルと重なる所見は、手前のラベルを動かす案になる。
- **ロックの扱いはメソッドで違う**（既存の挙動。説明文 `schema.TRAPS`・`methods.py`・ブリッジを実挙動に合わせた）:
  `update_objects`・`apply_style`・`move_objects` は拒否（`force=true` で書ける）、`arrange_objects`・`layout_objects`・
  `order_objects`（z 順・group）はロック済みを除いて続行、`delete_objects` と ungroup はロックを見ない。
  そろえるかどうかはユーザーの判断待ち（ロックの方針の未決事項と同じ扱い）。
- **接続先の id は検証する**: 存在しない id・コネクタを接続先にする書き込み・connector の両端を新しく同じ図形にする書き込みは
  拒否する（`create_objects` の line の `p1_id` / `p2_id` も同じ）。line の弦（両端が同じ図形）は従来どおり通る。
- 同期の critique と `async_=True` は同じ案を返す（移動案を落とす処理を `diagnose.suggest_fix` に寄せた。以前は接着した線の
  移動案が async 側にだけ残っていた）。
- 既知の制約（2026-12-28 のレビューで数えた。どれも以前からある）: 回転した図形が絡む `overlap` の移動案は、送っても同じ所見が
  残ることがある（移動案の約 1.3%。案は回転前の矩形で置き場所を決め、検出は回転後の形で見る）。エージェントの API で line 同士を
  互いに接着する（循環）と、画面と書き出しで端点が食い違う（画面の操作では作れない。`update_objects` に循環の検査が無い）。
  同じ値を書く `update_objects` / `apply_style` でも undo が 1 件増える。

### 絶対座標の点・基準点での配置・作成時のグループ（2026-12-28 追加）

Transformer の説明図をエージェントが描いたとき、(1) 多角形の頂点を自分で bbox の正規化座標に直し、(2) 数式を作ってから大きさを
読んで中央へ動かし、(3) 行列のマスを 1 個ずつ rect で作り、(4) 意図した重ね描きが critique の `overlap` に出ていた。
この節と次の 3 節がその対応。予約キーは `schema.RESERVED_KEYS`（create の要素: `type` / `ref` / `points_px` / `center` / `at` /
`anchor` / `group`、update: `id` / `ids` / `points_px` / `center` / `at` / `anchor`、connections: `source_ref` / `target_ref` / `group`、
move: `id` / `dx` / `dy` / `to` / `anchor` / `relative`）。要素の検証の入口は `validate.validate_item`
（配置キーを処理してから `validate_values`）。

- **`points_px`**（curve / freehand の create・update）: 絶対アートボード px の頂点。検証が `x / y / width / height / points` に変える
  （`curves.fit_points`）。水平・垂直の点列はその辺を 1px にする。異なる点が 2 つ未満なら `degenerate_points`。閉じた曲線で始点を
  末尾に繰り返した場合は 1 点落とす。`x / y / width / height / points / rotation / at / center` とは併用できない
  （`conflicting_keys`）。すでに回転している図形に update で書いても、点は指定した位置に描かれる。freehand は `smoothing=0`
  （既定）のときだけ点を通る。`get_scene(detail="full")` は `points_px` を返す（32 点超は省略の文字列）。
  - 作図ツールとノード編集が使う `normalize_points` は 1px 未満の辺を潰すので、この経路では使わない。
  - **多角形を型や別名にしない**（`polygon` を頼んだ相手に黙って `curve` を返さない）。`polygon` / `triangle` / `trapezoid` /
    `parallelogram` / `diamond` / `hexagon` / `polyline` は `unknown_type` ＋ `suggestion: "curve"` ＋ `corrected_call`
    （`heatmap` / `matrix` / `table` は `grid`）。`describe_schema(type=...)` も同じ型を案内する。
  - 破壊的変更: [-1, 2] の外の `points` と、大きさなしの `points` での作成（`missing_size`）を拒否する。以前は見えない 0 × 0 の
    曲線ができた。
- **`center: [cx, cy]` と `at: [x, y]` ＋ `anchor`**（箱型の create・update）: `anchor` は箱の 9 点
  （tl top tr left center right bl bottom br）で、**回転前の箱のその点**を `at` に置く。`center` は `anchor="center"` の短い形。
  **採寸と箱の追従の後**で x / y を決めるので、大きさを省いた text / math も、同じ update で `latex` や `font_size` を変える場合も、
  指定した点が合う（`api._place_at`。`explicit_keys` には入れないので大きさは内容に追従する）。`x` / `y` との併用・`anchor` の無い
  `at`・`at` の無い `anchor` はエラー（黙って優先しない）。`move_objects` の `to` の `anchor` も同じ 9 個の名前を受ける
  （`top_left` は既定で、tl の別名）。アンカー名の別名（`top_center` → `top` など）は `validate.anchor_alias` の表だけで、
  曖昧一致はしない。math は `latex` だけを変えると左上を保つ（中心を保つなら `center` も書く）。
- **`group`**（`create_objects` の items と connections）: 文字列は新しいグループ（同じ名前の要素が 1 つのグループ。戻り値の
  `groups` に 名前 → group_id）、整数は既存のグループ（200 件を超えて呼び出しを分けるとき）。1 要素だけの名前は
  `single_member_group`。`connect_objects` では `group_not_supported`、既存オブジェクトの `group` / `group_id` は
  `order_objects` へ誘導する。同じグループの中の図形どうしの重なりと遮蔽は critique が報告しないので、パネル全体に付けると本当の
  重なりも消える（線のラベルの所見は同じグループでも出る）。
- **修正案は指定した位置を落とさない**: px を書いた `points`・型名の誤り・`points_px` と x / y の併記の `corrected_call` は、
  位置を保てる形（`center` / `at` を引き継ぐ・点が絶対か相対かを x / y から判定する）で作り、2 通りに読めるときは `arguments` を
  付けずに理由を書く。update で x か y の片方だけを書いた場合、もう片方はオブジェクトの現在値を使う。
- **`update_objects` は同じ呼び出しの前の要素を見る**: 同じ id の `rotation` / `closed` を前の要素が変えていたら、その値で
  `points_px` を解く（`pending`）。本文の変更で箱が追従した要素は、戻り値の `changed` に追従したキーと `bbox` が付く。
- **tuple と NumPy を受ける**（`charta_exec` の中で普通に出る）: バッチの入口で `validate.plain` が素の値にする
  （`validate.py` は NumPy を import しない。`tolist()` を持つものを変換する）。`np.bool_` は数値のキーでは引き続き拒否。
  `charta_exec` の中の検証エラーは `error.detail` に `errors` / `allowed` / `suggestion` / `corrected_call` を返す。
- **よくある書き間違いには確定した対応表で答える**（§15 冒頭の「曖昧候補を出さない」方針のまま）: 線の `x1 / y1 / x2 / y2`・
  `start / end`・`from / to` は 1 件のエラーにして `p1 / p2`（コネクタは `source_point / target_point`）の案を付ける。線・コネクタの
  `allowed` と候補から箱のキー（x / y / width / height / rotation）を除く。`cx / cy`（＋ `rx / ry`・`r`・`w / h`）→ `center`、
  text の `fill` → `color` / `background`、math の `text` → `latex`、grid の `border` → `stroke`、curve の `vertices` などの
  別名 → `points_px`、`align="middle"` → `"center"`、`valign="center"` → `"middle"`、`dash="dashed"` → `"dash"`。
  connections の `from` / `to` や、`source_id` に書いた ref 名は `source_ref` / `target_ref` へ。`unknown_key` の `allowed` には
  配置キーも並ぶ。案は、送って通るものだけを付ける。
- **コネクタ・線のアンカー名を検証する**: `source_anchor` / `target_anchor` / `p1_anchor` / `p2_anchor` は 9 点・`start` / `end` /
  `nearest` だけ（`validate.coerce`）。以前は任意の文字列が保存され、端が箱の中心に落ちて線が図形を貫き、critique も黙っていた。
  接続先の種類との対応（箱に `start`、線に `left`）は、呼び出しに書かれたキーだけを見る（古い値が残る図も、他のキーは編集できる）。
  読み込みでは検査しない。接続先の id だけを替えて、残るアンカー名が新しい接続先に無いときは `nearest` にし、`changed` に含める
  （`api._reset_stale_anchors`）。
- 型名の `circle` / `oval` は ellipse、`square` / `box` / `rectangle` は rect、`path` は curve を `suggestion` に返す
  （`validate._TYPE_ALIASES`。受け付けはしない）。connections の `start` / `end` に ref や id を書くと `source` / `target` を案内する。
  `connect_objects` に ref を書いた `ref_not_supported` は、引数の案を付けず、`create_objects` へ移す説明だけを返す
  （そのまま送ると 0 × 0 の矩形ができる雛形を返していた）。
- 対にならないサロゲートを含む文字列は `invalid_value` で拒否する（保存できず、応答も返せなくなる）。
- 残り: `anchor` は回転後の見た目の点ではない。左寄せ・右寄せで後から伸びる text は `align` で辺を保つ。

### grid とエージェント（2026-12-28 追加）

- 行列・ヒートマップ・表の下地は、rect を並べずに grid 1 個で作る（§7.2）。数値は text を重ねる。説明は `schema._GRID_NOTE`
  （セルの箱の式 `px = (width + cell_gap) / cols`、`[x + c*px, y + r*py, px - cell_gap, py - cell_gap]` を含む）で、
  `methods.py` と `tools/charta_mcp.py` に同じ文面がある。
- `cells` の検証は kind `cell_grid`（行列の形・1 行 1 列以上・10000 セル以下・行の長さ・色は `fullmatch`）。`fill` / `rows` / `gap` /
  `radius` などの別名は正しいキーを `suggestion` で返す。`describe_state` の `limits.grid_cells_max` に上限が出る。
- `get_scene` の summary は `grid: [行, 列]`、full は 400 セル以下なら `cells` をそのまま返し、超えたら省略文にする。
  outline は `cells=RxC`。
- 診断: grid は文字を載せる図形（`_LABELABLE_TYPES`）。`low_contrast` は文字の中心のセルの色で判定し、null のセルは下を見る。
  **中心がすき間にあるときは、塗ったセルが文字の矩形の半分以上を覆えばそのうち最も広い色を背景とし、足りなければさらに下を見る**
  （既定のすき間 2・偶数列の grid の中央に置いた題は、必ずすき間に中心が来る。1 点だけで見ると紙の白と比べて誤検出し、
  修正案が正しい図の文字を読めない色にした）。下を隠すのは全セルが塗られ、すき間と角丸が 0 のときだけ。塗り・セルの線・外枠が
  すべて無ければ `invisible`。grid の上の `text_overflow` には `corrected_call` を付けない。セル幅より広い数値は検出しない
  （ラベル先が grid 全体のため）。
- 計測（`create_objects`）: 16 × 24 の grid 1 個は 2.6 ms、同じ絵の rect 384 個は 242 ms。project.json は 384 セルで約 9 KB。
  Transformer の説明図は 2,910 個 → 1,620 個、作図 約 20 秒 → 7.3 秒で、PNG は全画素一致。

### 塗りなしの図形の `overlap` と、修正案の行き先（2026-12-28 追加）

`overlap` は、**描かれるものが実際に損なわれるときだけ**出す。以前は強調の枠・破線の囲みを置くたびに所見が出た。
「線だけの図形」は rect / ellipse / curve の `fill=None`（`strokes.is_unfilled`。§9.1 の当たり判定と同じ扱い）と、塗ったセルの無い
grid（`diagnostics.only_lines`。grid は `FILL_TYPES` に入れない）。判定は `diagnostics.overlap_harms(front, back)` 1 つで、既存の
免除（同じグループ・内包・`labels_shape`・面積比）の後に掛ける。

| 重なる組（z 順が効く） | 結果 |
|---|---|
| どちらも線だけの図形でない | 従来どおり報告 |
| 線だけの図形で、線も無い | 黙る（`invisible` が出る） |
| 線だけの図形が、図形・画像の手前 | 黙る。**例外**: 線が不透明で 8px 以上かつ奥の箱の短辺の半分以上の太さがあり、奥の箱の半分以上を覆えば報告（`hidden_share`） |
| 塗りのある図形・画像が、線だけの図形の手前 | 奥の輪郭線に掛かるときだけ報告（外接矩形の空いた隅にあるだけなら黙る） |
| 線だけの図形と text / math（どちらが手前でも） | 線のインクが字面の矩形へ 1px を超えて入るときだけ報告。背景つきの text は箱へ入るときも報告 |

- 線が矩形へ入るかは `outline_enters`（輪郭線を折れ線にする `outline_ink`。角丸・回転・grid のセルの線つき。線ごとの太さを持つ）。
  楕円と角丸の分割数は半径に応じて増やす（下限 32 / 8、上限 512、弦と弧のずれ 0.25px）。回転の無い矩形の内側に収まる文字は
  先に抜ける（文字 1000 個 × 枠 100 個で 4.4 秒 → 0.5 秒）。
- `checks=["overlap"]` だけでも、線だけの図形がある文書では text を採寸する（`diagnose._needs_text_metrics`。無いと箱で代用して
  全検査の結果と食い違う）。`occluded` と線のラベルの所見は変えていない。不透明度による規則は無い（半透明の帯の上の棒は、
  グループにすると出ない）。
- **移動案の行き先を確かめる**（`diagnose._overlap_side`）: 図形どうしの `overlap` の移動案は、相手の下 → 上 → 右 → 左の順に、
  紙に収まり、塗りのあるものに新しく掛からず、線だけの図形の輪郭線が入らない側を選ぶ（note に側を書く）。そういう側が無いとき、
  下が輪郭線に掛からなければ下、掛かるなら案を付けず `hint` だけを返す。常に「下」だった頃は、破線の枠の上へ箱を動かし、
  規則の緩和で次の critique が黙った。
- **グループの一員だけを動かす案は出さない**（`diagnose._group_move`。overlap・clipped・offscreen）。全員を同じ量だけ動かす
  `move_objects` を、1 回の critique で同じグループには 1 件だけ付ける。ロック済みのメンバーがいる・紙に収まらない・新しく何かに
  触れる（重なる面積が増える）・同じ critique で先に決めた他グループの移動先に重なるときは、案を付けず `hint` だけを返す。
  棒グラフの棒を 1 本ずつ「相手の下」へ動かす案で、図がばらばらになっていた。
- 図形どうしの `overlap` には、意図した重なりなら `order_objects(action="group")` でグループにする `hint` が付く。別々の
  2 グループの間・グループ内の文字が相手に重なるとき・text / math が絡むとき・ロック済みがあるときは付けない（グループ化で
  文字の衝突まで黙るため）。
- 計測（変更前 d48e9c6 → 後の `overlap`。ラベルを除く）: 実際の図 13 枚 55 → 42、既存の図 49 枚 1 → 1、乱数 600 図 445 → 383、
  線だけの図形を多くした 600 図 455 → 241。追加された所見 0、線だけの図形を含まない組の消えた所見 0、同期と非同期の差 0。
- **受け入れた検出漏れ**: 線だけの箱（ラベル付き）どうしの衝突は、枠線が文字を横切るときしか出ない（160 × 60 の箱の模擬で 388 件中
  100 件が無所見。塗りのある箱は 0 件）。強調の枠と枠だけのノードはモデルから区別できない。太い線の外側の半分の下にだけ隠れた
  小さい図形・文字は、面積比の判定で先に落ちて出ないことがある。覆う割合の判定は破線を見ない。
- 既知の制約: curve / freehand（多角形を含む）は、図形どうしの重なりと、中に置いた文字のはみ出しを調べない（外接矩形で見ると
  台形や三角の空いた隅で誤検出する）。`checks=["overlap"]` だけだと、完全に隠れた text が `overlap` として出る（全検査では
  `occluded`）。移動案の行き先の判定は線・矢印・コネクタ・曲線を見ない。行き先を確かめるのは `overlap` の案だけで、
  `clipped` / `offscreen` で紙の中へ戻す案（グループでない図形）は、戻した先で枠線の上に乗っても次の critique が黙ることがある。グループでない図形の移動案は互いを見ないので、
  複数の図形が同じ場所へ動くことがある。矢じりより短い最後の区間は所見にならない。
- エージェント向けの説明は `schema._CRITIQUE_NOTE` が正で、`methods.py`・`api.py`・ブリッジの 3 か所が同じ文面（テストで固定）。

### MCP ツールの整理と、黙って無視しない入口（2026-12-28 追加）

MCP ツールは 21 個（26 個から）。`get_svg` / `duplicate_objects` / `arrange_objects` / `layout_objects` / `apply_style` の 5 個は
ツールを持たず、`charta_exec` の中の `api.<名前>(...)` としてだけ呼ぶ（`AgentAPI` のメソッドと RPC は残っている。生のソケットからは
従来どおり呼べる）。全セッションの履歴で一度も呼ばれていなかった 12 個のうち、消しても能力が残るものだけを消した。

- **残す基準**: `--no-agent-exec` のとき、その能力への唯一の経路になるツールは残す（`undo_redo` / `set_selection` /
  `highlight_objects` / `order_objects` / `get_job` / `place_image` / `mask_image`）。`undo_redo` は、`charta_exec` の中の
  `api.history` が実行中の undo マクロのせいで何も戻さないためでもある。`--no-agent-exec` で失うのは、名前付きスタイルの登録
  （`save_as`）・画像のマスクごとの複製・1 呼び出しの配置 / 整列 / 分布。
- **名前の規則**: エージェントが読む文面では、MCP ツールの無いメソッドを必ず `api.<名前>` と書く。裸の名前は「呼べる MCP ツール」
  （`tests/test_mcp_tool_names.py` が固定）。真実源は `MethodSpec.mcp_tool`（"" = 同名、None = ツール無し）と `alternative`
  （exec が無効なときの代わり）で、`API_ONLY_METHODS` はここから作る。`describe_schema` は該当メソッドに `mcp_tool` / `via` /
  `call` / `alternative` を、引数にはブリッジでの名前 `mcp_name`（`async_` → `run_async`）と `api_only`（`render` の `inline`）を
  出す。`describe_schema(method=)` は MCP ツール名（`render_canvas` / `undo_redo`）でも引ける。これらを指す `corrected_call` には
  `"via": "charta_exec"` が付く。
- **ブリッジは知らない入力を黙って捨てない**（`_CompactMCP`）: FastMCP はツールに無い引数を捨てるので、`critique(async_=true)` が
  同期で走り、`dry_run=true` を付けた変更が適用されていた。ツールに無い引数は `unknown_argument`（isError。`allowed`、
  廃止された引数名や `async_` には `suggestion`、items の要素のキーを引数に書いたときは「要素の中に書く」案内）。無くした 5 つの
  ツール名は `tool_moved` と、そのまま送れる `charta_exec` の `corrected_call`（`_MOVED_TOOLS`）。
- **`move_objects` も黙って無視しない**: 要素のキーは `id` / `dx` / `dy` / `to` / `anchor` / `relative` だけ。それ以外・移動の指定が
  無い要素・`to` の無い `anchor`・`to` と 0 でない `dx` / `dy` の併用・`relative` の中の知らないキーは `validation_failed`
  （`center` / `at` / `x`+`y` には `to` の案が付く）。以前は `{id, center: [...]}` が `ok: true, moved: []` を返していた。
- **`group_members_left`**: `move_objects` / `update_objects` / `api.arrange_objects` / `api.layout_objects` は、動いたものと同じ
  グループで置いていかれた id を返す（無ければキー無し）。**グループは一緒には動かない**（グループ単位の整列は未実装）。
- `delete_objects` と `order_objects` も `expect_revision` を受ける。
- **説明文の長さ**: クライアントはサーバの INSTRUCTIONS を 4,096 文字で切る（5,279 文字になり、末尾の「作法」が届いていなかった）。
  3,900 文字以下に保つ（テストで固定。現在 約 2,300 文字）。型やキーごとの事実は、ツールの説明か `describe_schema` に書く。
  ブリッジは戻り値を改行・字下げなしの JSON で返す（FastMCP の既定は indent=2。`describe_schema()` が 115,000 文字 → 71,000 文字）。
  引数なしの `describe_schema` は長い説明を 1 回だけ出す（`methods._SHARED_NOTES`）。`method=` は traps / coverage /
  geometry_kinds / anchors を省き、`type=` の traps は案内の 1 行（`type="grid"` で 約 4,800 文字）。
- `get_scene(format="outline")` は `objects` を返さず `outline` だけを返す（group の列、hidden / locked の印、text / math の本文の
  先頭。`detail` は効かない）。以前は「安い」と説明しながら全 JSON に outline を足して返していた。
- **`charta_exec`**: undo は内側の呼び出しのラベルに関わらず「AI: exec」。スクリプトが自分で `undo.beginMacro` して例外で抜けても、
  閉じ残ったマクロを finally で閉じる（以前は undo スタックがマクロの中に入ったままになり、人間の Ctrl+Z が効かなくなった。
  不変条件 2）。余分な `endMacro` は何もしない。途中で失敗した実行は巻き戻さない（1 件の undo に入り、`error.partial_changes` で
  分かる）。**タイムアウトの例外は、スクリプト自身の行でだけ投げる**（`exec_env.SCRIPT_FILENAME` のフレーム。api の呼び出し中に
  期限が切れたら、呼び出しが終わってスクリプトへ戻った時点で打ち切る）。app のコードは Qt の C++ から呼ばれることがあり
  （undo コマンド → item の同期）、そこで投げると例外が C++ を突き抜けて charta ごと落ちた（短いタイムアウトの繰り返しで
  14 系列中 2 系列）。タイムアウトの文面は制限の秒数を出す。出力に対にならないサロゲートがあっても必ず応答する（`host._send`）。
- 反映には、charta の再起動と MCP の再接続（新しいセッション）が要る。動いているブリッジは古いツール一覧を持つ。

### ブリッジの再送規則・保存・選択（2026-12-24 追加）

- **ブリッジは、送信し終えた変更要求を再送しない。** charta 本体は切断済みクライアントから届いていた
  要求も処理するので、応答のタイムアウト（`CALL_TIMEOUT_S`）や切断のあとに同じ変更を送り直すと
  二重に適用される（実測: 図形が 2 個できた）。`ChartaConnection.call` は、変更系で 1 バイトでも
  送信が受理された後に失敗したら `result_unknown` を返す。読み取り系（`READ_ONLY_METHODS`）は 1 回
  再送する。送信前の失敗（charta の再起動で古い接続が閉じている等）は変更系でも張り直して再送する。
  `READ_ONLY_METHODS` は `tools/charta_mcp.py` と `app/agent/host.py` の**二重管理**（host は PySide6 を
  import するのでブリッジから import しない）。一致は `tests/test_mcp_bridge_retry.py` が固定する。
- **保存の実体は `ProjectIOController.save_to(directory)` 1 つ。** 人間の「名前を付けて保存」と
  `manage_project` の save / save_as が共有する（`migrate_assets` → `save_document` → `project_dir`）。
  以前はエージェント側が `save_document` だけを呼び、未保存の図を保存すると `assets/` が空になって
  いた。保存経路を増やすときは `save_document` を直接呼ばない。保存先が現在の `assets/` の配下なら
  拒否し、既存の `project.json` に書けない保存先へは画像を複製する前に失敗させる。失敗は
  `save_failed`。参照先の画像が見つからないときだけ戻り値に `missing_assets` が付く。
- **`set_selection` は選べなかった id を `skipped`（`locked` / `hidden` / `not_selectable`）で返す。**
  `ok` は True のまま（選択は文書の変更ではない）。空でなければ `hint` に、選べるようにする
  `update_objects` の呼び出しが入る。

### 検証

```bash
uv run --no-sync pytest                        # test_agent_{schema,methods,render,api,host,diagnose,placement}.py, test_mcp_{parity,tool_names,unknown_arguments}.py, test_grid_*.py, test_overlap_unfilled_shapes.py, test_styles.py, test_graphics_{boxes,legibility}.py, test_arrange_layout.py
QT_QPA_PLATFORM=offscreen uv run --no-sync python scripts/smoke_agent.py       # 実 MCP で E2E
uv run --no-sync python scripts/gen_arch_index.py --check                       # 索引の陳腐化
```
