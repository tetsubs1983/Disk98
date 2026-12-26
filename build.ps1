# Disk98 のビルド: アイコン生成 → PyInstaller (フォルダ形式) → Inno Setup でインストーラー作成
# 使い方: powershell -ExecutionPolicy Bypass -File build.ps1 [-Version 1.0.0]
param([string]$Version = "1.0.0")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force build | Out-Null

if (-not (Select-String -Path disk98.py -SimpleMatch "`"Disk98`", `"$Version`"" -Quiet)) { throw "disk98.py の VERSION が $Version ではありません" }
python assets\make_icon.py

# exe のバージョン情報 (検索結果やタスクマネージャーに「Disk98 - PC-98 ディスクファイラー」と出る)
$v = ($Version.Split('.') + @('0','0','0','0'))[0..3] -join ', '
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($v), prodvers=($v)),
  kids=[StringFileInfo([StringTable('041104B0', [
    StringStruct('FileDescription', 'Disk98 - PC-98 ディスクファイラー'),
    StringStruct('ProductName', 'Disk98'),
    StringStruct('FileVersion', '$Version'),
    StringStruct('ProductVersion', '$Version'),
    StringStruct('OriginalFilename', 'Disk98.exe'),
    StringStruct('InternalName', 'Disk98')])]),
    VarFileInfo([VarStruct('Translation', [0x0411, 1200])])]
)
"@ | Out-File -Encoding utf8 build\version_info.txt

python -m PyInstaller --noconfirm --onedir --windowed --name Disk98 `
    --icon assets\Disk98.ico --version-file build\version_info.txt --add-data "assets\Disk98.ico;assets" `
    --add-data "licenses;licenses" --add-data "LICENSE;licenses" `
    --distpath dist --workpath build --specpath . `
    --exclude-module tkinter --exclude-module numpy --exclude-module PIL `
    --exclude-module PyQt6.QtNetwork --exclude-module PyQt6.QtQml --exclude-module PyQt6.QtQuick `
    --exclude-module PyQt6.QtWebEngineCore --exclude-module PyQt6.QtMultimedia `
    --exclude-module PyQt6.QtPdf --exclude-module PyQt6.QtSvg `
    disk98.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# 不要な大きいファイルを削除 (ソフトウェア OpenGL、Qt の翻訳)
$qt = "dist\Disk98\_internal\PyQt6\Qt6"
Remove-Item "$qt\bin\opengl32sw.dll" -ErrorAction SilentlyContinue
Remove-Item "$qt\translations" -Recurse -ErrorAction SilentlyContinue

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 (ISCC.exe) が見つかりません" }
& $iscc "/DAppVersion=$Version" installer\Disk98.iss
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
