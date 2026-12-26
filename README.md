# Disk98

PC-98 エミュレーターの仮想ディスクを、エクスプローラーのように開いて読み書きするファイラー (Windows 10/11、macOS、Linux)。

![画面](screenshot.png)

> **注意 (1.4.0 時点)**: 動作確認は、仕様に沿って自作したテスト用イメージが中心です。実物の PC-98 ディスクイメージでの確認は
> まだ十分ではないので、大切なイメージは必ずコピーしてから使ってください。

## ダウンロード

[Releases](https://github.com/tetsubs1983/Disk98/releases) から、使っているパソコンに合うものを選んでください。

| パソコン | ファイル |
|---|---|
| Windows 10 / 11 (64bit) | `Disk98_Setup_*.exe` |
| Mac (Apple Silicon) | `Disk98_*_mac_arm64.dmg` |
| Mac (Intel) | `Disk98_*_mac_x86_64.dmg` |
| Ubuntu 22.04 以降、Debian 12 以降 (64bit) | `disk98_*_amd64.deb` |
| その他の Linux (64bit、glibc 2.35 以降) | `Disk98_*_linux_x86_64.tar.gz` |

どれも署名していないので、初回に警告が出ます。Windows で「PC が保護されました」と出たら「詳細情報」→「実行」を選んでください。Mac は[下の説明](#mac-版-試験版)のとおりです。

## 対応形式

| 種類 | 形式 |
|---|---|
| フロッピー | D88 / D98 / 88D / 98D (複数ディスク入りも可)、FDI、NFD (r0 / r1)、FDD (Virtual98)、DCP / DCU、DIM、HDM / XDF / TFD / 2HD / IMG などのベタイメージ |
| ハードディスク | HDI、NHD、THD、HDD (Virtual98)、SLH、VHD (固定・可変)、HDS / HDN / HDA などのベタイメージ |
| 中身 | MS-DOS の FAT12 / FAT16 / FAT32 |

新規作成と形式変換: フロッピーは D88 / FDI / NFD r0 / ベタ。ハードディスクは HDI ⇔ NHD などの変換だけ。

一度開いたイメージは「ディスク一覧」(Ctrl+L) に残り、次回からダブルクリックで開けます。

ファイル一覧と左のツリーのどちらからも、ドラッグ&ドロップで出し入れできます。ツリーのディスク名をドラッグすると、中身全部がディスク名のフォルダーになって取り出されます。

## ファイル検索

`Ctrl+F` で、フォルダーの中までまとめて探せます。範囲は、今のフォルダー以下・ディスク全体・開いているすべてのディスクから選べます。

- `*.LZH` 拡張子で探す、`GAME?.*` 名前で探す (`?` は 1 文字)、`*.*` すべて
- `README` のように `*` も `?` も無ければ、名前の一部として探す
- `*.LZH *.ZIP` のように空白か `;` で区切ると、どれかに合うものを探す。大文字と小文字は区別しない

結果をダブルクリックするとその場所へ移動し、選んだものをまとめてパソコンへ取り出すこともできます。

## 書庫の解凍

ディスクの中の LZH / LZS / ZIP を、エミュレーターを使わずに解凍できます。ダブルクリックで中身の一覧、右クリックか「書庫」メニューから解凍します。
複数の書庫を選んで、まとめて解凍することもできます。解凍先はディスクの中かパソコン側で、それぞれ書庫ごとのサブフォルダーを作るかを選べます。

- LZH: LHarc の `lh1`、LHA の `lh0` `lh4`〜`lh7`。LArc の `lzs` `lz4` `lz5`
- ZIP: PKZIP 1.x の Shrink / Reduce / Implode と、2.x 以降の無圧縮 / Deflate
- 自己解凍形式 (EXE / COM) は、プログラムを動かさずに中の書庫だけを読む (右クリックから)
- Shift_JIS の名前、日時、属性、フォルダーを復元。CRC が合わないものが 1 つでもあれば、その書庫は何も書かない
- できないこと: 圧縮、パスワード付き、分割された書庫、`lh2` `lh3` `lhx` と LHARK の `lh7`、ARJ / RAR など

## 開けないディスクの修復

開けないイメージは原因を調べ、直せるものは確認のうえで修復します。修復したコピーを作るか、元のファイルを直すかを選べます。

- 未フォーマットの空のディスク → MS-DOS 形式で初期化 (セクタ長 512 バイトの HD と、標準的なフロッピー)
- HD の区画表の破損、HDI / NHD のヘッダの破損や構造欄の間違い → 作り直す
- フロッピーの構造情報 (BPB) や FAT の先頭の破損 → 標準の値や予備の FAT から戻す
- 途中で切れたフロッピー、余分なデータ、FDI ヘッダの破損、拡張子の間違い → 正しい形式に作り直す

開けるディスクでも、フォルダーの一覧に別のデータが混ざっているときは、書き込む前か「ディスクを検査」で知らせ、壊れた項目だけを一覧から外せます。

N88-BASIC やゲーム独自形式のように、データはあるが FAT ではないディスクには何もしません。

## できないこと

- N88-BASIC のディスクや、独自フォーマットのゲームディスクの中身は表示できない
- 長いファイル名は読めるが、書き込みは 8.3 形式 (長い名前は `ABCDEF~1.TXT` のように短縮)
- 起動できるディスクの作成、ハードディスクイメージの新規作成 (エミュレーターで作った空のイメージの初期化は可能)、差分 VHD

## 安全のための動作

- 1 回の操作は、全部成功したときだけイメージへ書き込む
- 開いてから最初に書き込む前に、FAT を検査し `元の名前.日時.bak` を作る (「ツール」で切れる)
- 他のソフトがイメージを書き換えていたら上書きせず読み直す
- **エミュレーターで使用中のディスクには書き込まないこと** (エミュレーター側が古い内容を持っていると壊れる)

## Mac 版 (試験版)

機能は Windows 版と同じです。Apple の署名と公証をしていないので、初回は開こうとすると止められます。
そのあと「システム設定」→「プライバシーとセキュリティ」→「このまま開く」を選んでください。

- Ctrl は Command に読み替え。戻る・進む `⌘[` `⌘]`、上へ `⌘↑`、更新 `⌘R`、削除 `⌘Delete`、名前の変更は `F2`
- 同じディスクの中で複写するときは、Option を押しながらドラッグ
- フォルダーを取り込むとき、`.DS_Store` や `._` で始まるファイルは入れない

## Linux 版 (試験版)

機能は Windows 版と同じです。日本語フォント (Noto Sans CJK など) が必要です。

```bash
sudo apt install ./disk98_1.4.0_amd64.deb
```

`.tar.gz` は、展開した中の `Disk98/Disk98` を実行します。

## ソースから動かす

Windows 10/11・macOS・Linux のどれかと、Python 3 (開発は 3.14) が必要です。

```powershell
pip install PyQt6
python disk98.py
```

## 開発

- `d98core/images.py` イメージ形式、`d98core/fat.py` 区画と FAT、`d98core/repair.py` 修復、`d98core/archive.py` 書庫、`d98core/search.py` 検索、`disk98.py` 画面、`osdep.py` OS ごとの違い
- `python run_tests.py` コアのテスト、`python test_gui.py` 画面の通しテスト、`python test_mac.py` Mac 向けの動作、`python test_archive.py` 書庫、`python test_search.py` 検索
- `.\build.ps1 -Version 1.4.0` でインストーラーを 1 つ上のフォルダーに作る
  (`pip install pyinstaller pillow` と [Inno Setup 6](https://jrsoftware.org/isinfo.php) が必要)
- `./build_mac.sh 1.4.0` で Mac 用の `.dmg`、`./build_linux.sh 1.4.0` で Linux 用の `.deb` と `.tar.gz` を `dist` に作る (`pip install pyinstaller` が必要。Mac は `pillow` も)
- `v1.4.0` のようなタグを付けるか、GitHub の画面で同じ名前のリリースを作ると、GitHub Actions が全部の OS でテストとビルドをして、`RELEASE_NOTES.md` の内容で公開する

イメージ形式の仕様は [NP2kai](https://github.com/AZO234/NP2kai) のソースを参考に調べました (コードは含みません)。

## ライセンス

このリポジトリのソースコードは [MIT License](LICENSE) です。
画面に使っている [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) は GPL v3 (または商用ライセンス) なので、
PyQt6 を同梱した Releases のアプリは GPL v3 で提供します。詳しくは [licenses](licenses/README.txt) を見てください。
