# Builds dist\DeckManager-Setup.exe. Needs Inno Setup 6; downloads the rest.
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#
# The app ships as plain source run by python.org's own Python, whose exe is
# signed by the Python Software Foundation. It used to be a PyInstaller exe,
# which is unsigned and different in every release, and Windows Defender's
# machine-learning check kept mistaking it for a trojan.
param([string]$Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Set-Location (Split-Path $PSScriptRoot)

$pythonUrl = 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip'
$pythonSha = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
$pipUrl = 'https://files.pythonhosted.org/packages/81/58/267b69da183283de67d6f1567dca30b7725f556a5a96451a096e426097e4/pip-26.3.1-py3-none-any.whl'
$pipSha = '5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb'

function Get-Verified($url, $sha) {
    $file = Join-Path 'build' ($url -split '/')[-1]
    if (-not (Test-Path $file)) { Invoke-WebRequest $url -OutFile $file -UseBasicParsing }
    if ((Get-FileHash $file -Algorithm SHA256).Hash -ne $sha) { throw "$file does not match its expected hash" }
    $file
}

function Assert-Success($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed" } }

New-Item -ItemType Directory -Force build | Out-Null
$pythonZip = Get-Verified $pythonUrl $pythonSha
$pip = Get-Verified $pipUrl $pipSha

$out = 'dist\DeckManager'
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Force "$out\app" | Out-Null

Expand-Archive $pythonZip "$out\python"
$python = "$out\python\python.exe"
if ((Get-AuthenticodeSignature "$out\python\pythonw.exe").Status -ne 'Valid') { throw 'pythonw.exe is not validly signed' }

& $python "$pip\pip" install --require-hashes --only-binary :all: --no-compile --disable-pip-version-check --target "$out\lib" -r requirements.lock
Assert-Success 'Installing dependencies'
# Command-line launchers pip generates. Unused, and unsigned exes.
if (Test-Path "$out\lib\bin") { Remove-Item "$out\lib\bin" -Recurse -Force }

Copy-Item deckmanager "$out\app\deckmanager" -Recurse
Get-ChildItem "$out\app" -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
Copy-Item packaging\launcher.py "$out\app\main.py"
# Shortcuts, pinned ones included, take their icon from this path.
New-Item -ItemType Directory "$out\app\static" | Out-Null
Copy-Item deckmanager\static\icons\icon.ico "$out\app\static\icon.ico"
Set-Content "$out\app\deckmanager\installed.txt" 'Marks an installed copy. See paths.py.' -Encoding Ascii

# With this file present Python looks only in these folders and ignores any
# other Python on the machine.
Set-Content "$out\python\python313._pth" "python313.zip`r`n.`r`n..\app`r`n..\lib" -Encoding Ascii

& $python -m compileall -q --invalidation-mode unchecked-hash "$out\app" "$out\lib"
Assert-Success 'Compiling'

# Import in a scratch data folder, so a local build never opens a real collection.
$oldData = $env:DECKMANAGER_DATA
$env:DECKMANAGER_DATA = Join-Path $PWD 'build\check-data'
try {
    & $python -c "import deckmanager.main, anthropic, uvicorn.protocols.http.h11_impl"
    Assert-Success 'Import check'
    $version = & $python -c "from deckmanager import paths; print(paths.VERSION)"
} finally { $env:DECKMANAGER_DATA = $oldData }

$unsigned = Get-ChildItem $out -Recurse -Filter *.exe | Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -ne 'Valid' }
if ($unsigned) { throw "Unsigned exe in the build: $($unsigned.FullName -join ', ')" }

& $Iscc /Q "/DAppVersion=$version" packaging\installer.iss
Assert-Success 'Inno Setup'
$size = (Get-Item dist\DeckManager-Setup.exe).Length / 1MB
Write-Host ("Built DeckManager-Setup.exe {0} ({1:N1} MB)" -f $version, $size)
