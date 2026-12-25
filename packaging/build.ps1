$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = (Resolve-Path '.venv\Scripts\python.exe').Path
$version = & $python -c "from pi_adjust import __version__; print(__version__)"
if ($LASTEXITCODE -or !$version) { throw 'Version unavailable' }
# Use ISCC from PATH, else the newest standard Inno Setup folder.
$iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
if (!$iscc) {
    $iscc = Get-Item "${env:ProgramFiles(x86)}\Inno Setup *\ISCC.exe", "$env:ProgramFiles\Inno Setup *\ISCC.exe" `
        -ErrorAction SilentlyContinue | Sort-Object FullName -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}
if (!$iscc) { throw 'Inno Setup ISCC.exe not found' }
$folder = 'dist\SPD PI Adjust'
$prefix = "SPD-PI-Adjust-$version"
& $python packaging/compile_cuda.py
if ($LASTEXITCODE) { throw 'CUDA kernel compilation failed' }
& $python -m pytest -q
if ($LASTEXITCODE) { throw 'Tests failed' }
& $python -m PyInstaller --noconfirm --clean --windowed --onedir --noupx --name 'SPD PI Adjust' `
    --specpath . --icon packaging/app.ico --hidden-import PySide6.QtSvg --add-data 'pi_adjust/inverse.ptx:pi_adjust' `
    --add-data 'examples/demo.spd:examples' --add-data 'examples/demo.s12p:examples' `
    --add-data 'docs/help.html:docs' --add-data 'docs/ports.png:docs' --add-data 'docs/map.png:docs' `
    --add-data 'docs/conditions.png:docs' --add-data 'docs/main.png:docs' --add-data 'docs/performance.png:docs' `
    --add-data 'pi_adjust/icon.svg:pi_adjust' run_app.py
if ($LASTEXITCODE) { throw 'PyInstaller failed' }

Copy-Item -LiteralPath 'packaging\notices' -Destination $folder -Recurse -Force
$base = & $python -c "import sys; print(sys.base_prefix)"
$site = '.venv\Lib\site-packages'
Copy-Item -LiteralPath "$base\LICENSE.txt" -Destination "$folder\notices\python.txt"
Copy-Item "$site\numpy-*.dist-info\licenses" -Destination "$folder\notices\numpy" -Recurse
Copy-Item "$site\threadpoolctl-*.dist-info\licenses\LICENSE" -Destination "$folder\notices\threadpoolctl.txt"
Copy-Item "$site\pyinstaller-*.dist-info\licenses\COPYING.txt" -Destination "$folder\notices\pyinstaller.txt"
& $python -c "from pi_adjust.widgets import tutorial; from pathlib import Path; Path('dist/$prefix-Help.html').write_text(tutorial(), encoding='utf-8')"
if ($LASTEXITCODE) { throw 'HTML generation failed' }
$check = Start-Process -FilePath "$folder\SPD PI Adjust.exe" -ArgumentList '--self-test' -WindowStyle Hidden -Wait -PassThru
if ($check.ExitCode) { throw "Bundle self-test failed ($($check.ExitCode))" }
& $iscc /Q "/DAppVersion=$version" packaging\installer.iss
if ($LASTEXITCODE) { throw 'Installer compilation failed' }
$hashes = foreach ($path in "dist\$prefix-Setup-x64.exe", "dist\$prefix-Help.html") {
    $digest = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    "$digest  $(Split-Path $path -Leaf)"
}
$hashes | Set-Content -LiteralPath "dist\$prefix-SHA256SUMS.txt" -Encoding ASCII
$hashes
