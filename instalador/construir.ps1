# Construye Papa Field y lo instala para el usuario actual: programa, acceso directo y menú Inicio.
# No pide administrador. Los proyectos quedan en %LOCALAPPDATA%\Papa Field (projects, incoming, reports).
#
#   .\instalador\construir.ps1                 # construye e instala
#   .\instalador\construir.ps1 -SoloConstruir  # deja el .exe en %LOCALAPPDATA%\Papa Field\paquete\dist
#   .\instalador\construir.ps1 -SoloConstruir -Publicar  # además copia el .zip al portal (P:\portal\versiones)
#
# Siempre arma PapaField-<versión>-windows.zip: es lo que publica el portal y lo que instala
# "Buscar actualización" en cada desktop.
param([switch]$SoloConstruir, [switch]$Publicar, [string]$Versiones = "P:\portal\versiones")
$ErrorActionPreference = "Stop"

$raiz = Split-Path -Parent $PSScriptRoot
$destino = Join-Path $env:LOCALAPPDATA "Programs\Papa Field"
$paquete = Join-Path $env:LOCALAPPDATA "Papa Field\paquete"
$venv = Join-Path $raiz ".venv"

# Python 3.11, igual que el backend de la web (rasterio 1.4.3 no tiene ruedas para 3.14).
function Find-Python311 {
    $manager = Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.11-64\python.exe"
    if (Test-Path $manager) { return $manager }
    try { $ruta = & py -3.11 -c "import sys; print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0) { return $ruta } } catch {}
    throw "Falta Python 3.11. Instalalo con: pymanager install 3.11"
}

Write-Host "Preparando el entorno de construcción"
$pyvenv = Join-Path $venv "Scripts\python.exe"
if (Test-Path $pyvenv) {
    $version = & $pyvenv -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"
    if ($version -ne "3.11") { Remove-Item -Recurse -Force $venv }
}
if (-not (Test-Path $pyvenv)) {
    & (Find-Python311) -m venv $venv
}
& $pyvenv -m pip install --quiet --upgrade pip
$web = Join-Path $raiz "web"
if (-not (Test-Path (Join-Path $web "backend\app"))) {
    & git -C $raiz submodule update --init
}
# El backend de la web con sus versiones, y lo propio de la desktop.
& $pyvenv -m pip install --quiet -r (Join-Path $web "backend\requirements.txt") -r (Join-Path $raiz "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "No se pudieron instalar las dependencias." }
& $pyvenv -m pip install --quiet --no-deps -r (Join-Path $raiz "requirements-titiler.txt")
if ($LASTEXITCODE -ne 0) { throw "No se pudo instalar TiTiler." }

$commitWeb = (& git -C $web rev-parse HEAD).Trim()
Write-Host "Backend de la web: $commitWeb"
New-Item -ItemType Directory -Force -Path $paquete | Out-Null
$archivoCommit = Join-Path $paquete "web_commit.txt"
Set-Content -Path $archivoCommit -Value $commitWeb -Encoding ascii

Write-Host "Icono"
& $pyvenv (Join-Path $raiz "instalador\icono.py")

if (-not $SoloConstruir) {
    Get-Process -Name "Papa Field" -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Milliseconds 400
}

Write-Host "Empaquetando"
$backend = Join-Path $web "backend"
& $pyvenv -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name "Papa Field" `
    --icon (Join-Path $raiz "instalador\papa-field.ico") `
    --manifest (Join-Path $raiz "instalador\app.manifest") `
    --paths (Join-Path $raiz "src") `
    --paths $backend `
    --collect-submodules app `
    --collect-submodules papa_field `
    --collect-submodules alembic `
    --collect-submodules uvicorn `
    --collect-submodules titiler.core `
    --collect-data titiler.core `
    --collect-data rio_tiler `
    --collect-all morecantile `
    --collect-all rasterio `
    --collect-all pyproj `
    --collect-all fiona `
    --collect-data rio_cogeo `
    --hidden-import python_multipart `
    --hidden-import multipart `
    --add-data "$(Join-Path $backend 'app\migrations');app\migrations" `
    --add-data "$archivoCommit;." `
    --distpath (Join-Path $paquete "dist") `
    --workpath (Join-Path $paquete "build") `
    --specpath (Join-Path $paquete "build") `
    (Join-Path $raiz "src\papa_field\__main__.py")
if ($LASTEXITCODE -ne 0) {
    throw "No se pudo empaquetar Papa Field (código $LASTEXITCODE)."
}

$compilado = Join-Path $paquete "dist\Papa Field"
if (-not (Test-Path (Join-Path $compilado "Papa Field.exe"))) {
    throw "No se generó Papa Field.exe"
}
Copy-Item (Join-Path $raiz "instalador\papa-field.ico") (Join-Path $compilado "papa-field.ico") -Force

# Paquete para el portal: el contenido de la carpeta del programa, con Papa Field.exe en la raíz.
$version = ([regex]::Match((Get-Content (Join-Path $raiz "src\papa_field\__init__.py") -Raw), '__version__ = "([^"]+)"')).Groups[1].Value
if (-not $version) { throw "No se encontró la versión en src\papa_field\__init__.py" }
$zip = Join-Path $paquete "PapaField-$version-windows.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($compilado, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
Write-Host "Paquete: $zip"
if ($Publicar) {
    if (-not (Test-Path $Versiones)) { throw "No se encuentra la carpeta de versiones del portal: $Versiones" }
    Copy-Item $zip $Versiones -Force
    Write-Host "Copiado a $Versiones. Falta publicarlo en https://papafield.jugauna.com/admin/versiones ($version)."
}

if ($SoloConstruir) {
    Write-Host "Listo (sin instalar): $(Join-Path $compilado 'Papa Field.exe')"
    exit 0
}

Write-Host "Instalando en $destino"
if (Test-Path $destino) { Remove-Item -Recurse -Force $destino }
New-Item -ItemType Directory -Force -Path $destino | Out-Null
Copy-Item (Join-Path $compilado "*") $destino -Recurse -Force

$exe = Join-Path $destino "Papa Field.exe"
$wsh = New-Object -ComObject WScript.Shell

function Install-AccesoDirecto([string]$ruta) {
    $acceso = $wsh.CreateShortcut($ruta)
    $acceso.TargetPath = $exe
    $acceso.WorkingDirectory = $destino
    $acceso.WindowStyle = 1
    $acceso.Description = "Papa Field"
    $acceso.IconLocation = "$exe,0"
    $acceso.Save()
    Write-Host "Acceso directo: $ruta"
}

$escritorio = [Environment]::GetFolderPath("Desktop")
$programas = [Environment]::GetFolderPath("Programs")
Install-AccesoDirecto (Join-Path $escritorio "Papa Field.lnk")
Install-AccesoDirecto (Join-Path $programas "Papa Field.lnk")

Write-Host "Listo: $exe"
