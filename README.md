# charta

**charta** は、技術・研究スライド／論文に載せる図を作成するための、単ページのローカル作図ツールです。
画像を取り込み、その上に矢印・図形・テキスト・数式で注釈を付け、各オブジェクトのプロパティを後から編集し、
出版品質のベクター形式（SVG/PDF）で書き出せることを目指しています。

詳細な設計方針は `CLAUDE.md` を参照してください。

## セットアップと起動

```bash
uv sync --group dev --group sam --group agent
uv run python main.py          # `uv run --no-sync python main.py` でも可
```

注意: 素の `uv sync`（グループを並べ忘れた sync）は、`sam` / `agent` グループ（torch などの数 GB・mcp）を
venv から削除します。SAM3 を使わないなら `--group sam` は省いてかまいません。

## 任意機能

- **SAM3 選択的マスキング**: 画像の対象物以外を覆う／切り取ります。`sam` グループが必要で、
  モデル `facebook/sam3` は gated です（Hugging Face でのアクセス承認と `hf auth login`）。
- **エージェント制御サーバ（MCP）**: 起動中の charta を AI エージェントから操作できます（`agent` グループ）。
  登録: `claude mcp add charta -- uv run --directory <リポジトリ絶対パス> --no-sync python tools/charta_mcp.py`

## テスト

```bash
uv run pytest
```
