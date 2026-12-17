# Сборка Sidelane: exe (PyInstaller) + установщик (csc.exe из .NET Framework).
# Запуск:  powershell -ExecutionPolicy Bypass -File build.ps1
param(
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Find-SteamDll {
    if (Test-Path "vendor\steam_api64.dll") { return }
    $candidates = @(
        "D:\SteamLibrary\steamapps\common\Stardew Valley\steam_api64.dll",
        "C:\Program Files (x86)\Steam\steamapps\common\Counter-Strike Global Offensive\game\bin\win64\steam_api64.dll",
        "C:\Program Files (x86)\Steam\steamapps\common\Team Fortress 2\bin\win64\steam_api64.dll"
    )
    foreach ($path in $candidates) {
        if (Test-Path $path) {
            New-Item -ItemType Directory -Path "vendor" -Force | Out-Null
            Copy-Item $path "vendor\steam_api64.dll"
            Write-Host "steam_api64.dll: $path"
            return
        }
    }
    throw "Не найден steam_api64.dll. Положите его в vendor\steam_api64.dll."
}

Find-SteamDll
if (-not (Test-Path "build\sidelane.ico")) {
    python tools\make_icon.py
    if ($LASTEXITCODE -ne 0) { throw "Не удалось нарисовать иконку (нужен Pillow)" }
}

# Старые артефакты прежнего имени убираем, чтобы не путались под рукой
foreach ($old in @("dist\PortholeKSD.exe", "dist\PortholeKSD-Setup.exe",
                   "dist\PortholeKSD-portable.zip", "build\porthole.ico")) {
    Remove-Item $old -Force -ErrorAction SilentlyContinue
}

Write-Host "=== PyInstaller ==="
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller sidelane.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller завершился с ошибкой" }

Copy-Item "steam_appid.txt" "dist\steam_appid.txt" -Force
Copy-Item "README.md" "dist\README.md" -Force

if (-not $SkipInstaller) {
    Write-Host "=== Установщик (csc) ==="
    $csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    if (-not (Test-Path $csc)) {
        $csc = "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"
    }
    if (-not (Test-Path $csc)) {
        throw "Не найден csc.exe (.NET Framework 4). Установите .NET Framework."
    }

    # csc читает UTF-8 только с BOM — иначе русский текст в окне превратится в мусор
    $setupPath = Join-Path $PSScriptRoot "installer\Setup.cs"
    $text = [System.IO.File]::ReadAllText($setupPath, [System.Text.Encoding]::UTF8)
    [System.IO.File]::WriteAllText($setupPath, $text, (New-Object System.Text.UTF8Encoding($true)))

    & $csc /nologo /target:winexe /platform:anycpu /optimize+ /win32icon:build\sidelane.ico `
        /out:dist\Sidelane-Setup.exe `
        /r:System.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll `
        "/resource:dist\Sidelane.exe,Sidelane.exe" `
        installer\Setup.cs
    if ($LASTEXITCODE -ne 0) { throw "csc завершился с ошибкой" }
}

Write-Host "=== Портативная сборка ==="
Remove-Item "dist\Sidelane-portable.zip" -Force -ErrorAction SilentlyContinue
Compress-Archive -Path "dist\Sidelane.exe", "steam_appid.txt", "README.md" `
    -DestinationPath "dist\Sidelane-portable.zip" -Force

Write-Host ""
Get-ChildItem dist | Select-Object Name, @{n = "МБ"; e = { [math]::Round($_.Length / 1MB, 2) } } |
    Format-Table -AutoSize
Write-Host "Done: dist\Sidelane.exe and dist\Sidelane-Setup.exe"
