# Disk98

PC-98 エミュレーターの仮想ディスクを、エクスプローラーのように開いて読み書きするファイラー (Windows 10/11)。

![画面](screenshot.png)

> **注意 (1.1.0 時点)**: 動作確認は、仕様に沿って自作したテスト用イメージが中心です。実物の PC-98 ディスクイメージでの確認は
> まだ十分ではないので、大切なイメージは必ずコピーしてから使ってください。

## 対応形式

| 種類 | 形式 |
|---|---|
| フロッピー | D88 / D98 / 88D / 98D (複数ディスク入りも可)、FDI、NFD (r0 / r1)、FDD (Virtual98)、DCP / DCU、DIM、HDM / XDF / TFD / 2HD / IMG などのベタイメージ |
| ハードディスク | HDI、NHD、THD、HDD (Virtual98)、SLH、VHD (固定・可変)、HDS / HDN / HDA などのベタイメージ |
| 中身 | MS-DOS の FAT12 / FAT16 / FAT32 |

新規作成と形式変換: フロッピーは D88 / FDI / NFD r0 / ベタ。ハードディスクは HDI ⇔ NHD などの変換だけ。

一度開いたイメージは「ディスク一覧」(Ctrl+L) に残り、次回からダブルクリックで開けます。

## できないこと

- N88-BASIC のディスクや、独自フォーマットのゲームディスクの中身は表示できない
- 長いファイル名は読めるが、書き込みは 8.3 形式 (長い名前は `ABCDEF~1.TXT` のように短縮)
- 起動できるディスクの作成、ハードディスクイメージの新規作成、差分 VHD

## 安全のための動作

- 1 回の操作は、全部成功したときだけイメージへ書き込む
- 開いてから最初に書き込む前に、FAT を検査し `元の名前.日時.bak` を作る (「ツール」で切れる)
- 他のソフトがイメージを書き換えていたら上書きせず読み直す
- **エミュレーターで使用中のディスクには書き込まないこと** (エミュレーター側が古い内容を持っていると壊れる)

## ソースから動かす

Windows 10/11 と Python 3 (開発は 3.14) が必要です。

```powershell
pip install PyQt6
python disk98.py
```

## 開発

- `d98core/images.py` イメージ形式、`d98core/fat.py` 区画と FAT、`disk98.py` 画面
- `python run_tests.py` コアのテスト、`python test_gui.py` 画面の通しテスト
- `.\build.ps1 -Version 1.1.0` でインストーラーを 1 つ上のフォルダーに作る
  (`pip install pyinstaller pillow` と [Inno Setup 6](https://jrsoftware.org/isinfo.php) が必要)

イメージ形式の仕様は [NP2kai](https://github.com/AZO234/NP2kai) のソースを参考に調べました (コードは含みません)。

## ライセンス

このリポジトリのソースコードは [MIT License](LICENSE) です。
画面に使っている [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) は GPL v3 (または商用ライセンス) なので、
PyQt6 を同梱した exe やインストーラーを配布する場合は GPL v3 の条件にも従ってください。
