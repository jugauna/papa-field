# Construye Papa Field y su paquete para el portal (.zip), y lo instala para el usuario actual.
# No pide administrador. Queda en Configuración → Aplicaciones → Aplicaciones instaladas, desde donde
# se desinstala. Los proyectos quedan en %LOCALAPPDATA%\Papa Field (projects, incoming, reports).
#
#   .\instalador\construir.ps1                 # construye e instala
#   .\instalador\construir.ps1 -SoloConstruir  # deja PapaField-<versión>-windows.zip en %LOCALAPPDATA%\Papa Field\paquete
#   .\instalador\construir.ps1 -SoloConstruir -Publicar  # además lo copia al portal (P:\portal\versiones)
#
# El .zip es lo que publica el portal: se baja para instalar por primera vez (descomprimir y abrir
# "Instalar Papa Field.cmd") y "Buscar actualización" lo instala solo en cada desktop.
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
# pystac viene partido en pystac-core y pystac-ext-*: esos sí con sus dependencias.
& $pyvenv -m pip install --quiet -c (Join-Path $raiz "instalador/versiones.txt") pystac
if ($LASTEXITCODE -ne 0) { throw "No se pudo instalar pystac." }

$commitWeb = (& git -C $web rev-parse HEAD).Trim()
Write-Host "Backend de la web: $commitWeb"
New-Item -ItemType Directory -Force -Path $paquete | Out-Null
$archivoCommit = Join-Path $paquete "web_commit.txt"
Set-Content -Path $archivoCommit -Value $commitWeb -Encoding ascii

Write-Host "Icono"
& $pyvenv (Join-Path $raiz "instalador\icono.py")

if (-not $SoloConstruir) {
    # La app instalada corre con el pythonw.exe de su carpeta (también Surco): se cierra.
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($destino, [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-Process -Name "Papa Field" -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Milliseconds 400
}

# Sin .exe propio: el Control inteligente de aplicaciones de Windows bloquea cada .exe nuevo sin
# firma (le pasó a la 0.9.0 armada con PyInstaller). La app es el Python oficial, firmado por la
# Python Software Foundation, con las mismas librerías del .venv y el código, en la misma forma
# que el repo: python\, src\papa_field, web\backend. El acceso directo abre pythonw.exe -m papa_field.
Write-Host "Armando la carpeta de la app"
$backend = Join-Path $web "backend"
$compilado = Join-Path $paquete "dist\Papa Field"
if (Test-Path $compilado) { Remove-Item -Recurse -Force $compilado }
$base = ((Get-Content (Join-Path $venv "pyvenv.cfg")) | Where-Object { $_ -match "^home\s*=" }) -replace "^home\s*=\s*", ""
if (-not (Test-Path (Join-Path $base "pythonw.exe"))) { throw "No se encontró el Python base del .venv: $base" }
function Copiar([string]$Origen, [string]$Destino, [string[]]$SinCarpetas = @(), [string[]]$SinArchivos = @()) {
    $argumentos = @($Origen, $Destino, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:1", "/W:1")
    if ($SinCarpetas) { $argumentos += "/XD"; $argumentos += $SinCarpetas }
    if ($SinArchivos) { $argumentos += "/XF"; $argumentos += $SinArchivos }
    & robocopy @argumentos | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "No se pudo copiar $Origen (robocopy $LASTEXITCODE)" }
}
$python = Join-Path $compilado "python"
Copiar $base $python -SinCarpetas @((Join-Path $base "Lib\site-packages"), (Join-Path $base "Lib\test"), (Join-Path $base "Lib\idlelib"), (Join-Path $base "Scripts"), (Join-Path $base "Doc"), (Join-Path $base "include"), (Join-Path $base "libs"), "__pycache__")
# Las librerías del .venv, sin lo que solo sirve para armar y probar.
$sinPaquetes = "pip", "setuptools", "_distutils_hack", "PyInstaller", "_pyinstaller_hooks_contrib", "pyinstaller*", "pytest*", "_pytest", "pluggy*", "iniconfig*", "ruff*"
$sitio = Join-Path $venv "Lib\site-packages"
$sinCarpetasSitio = foreach ($nombre in $sinPaquetes) { Get-ChildItem $sitio -Directory -Filter $nombre | ForEach-Object { $_.FullName } }
Copiar $sitio (Join-Path $python "Lib\site-packages") -SinCarpetas $sinCarpetasSitio -SinArchivos @("distutils-precedence.pth", "*.exe")
Copiar (Join-Path $raiz "src\papa_field") (Join-Path $compilado "src\papa_field") -SinCarpetas @("__pycache__")
Copiar $backend (Join-Path $compilado "web\backend") -SinCarpetas @("__pycache__", (Join-Path $backend "tests"), ".pytest_cache") -SinArchivos @("*.db", ".env")
New-Item -ItemType Directory -Force -Path (Join-Path $compilado "instalador") | Out-Null
Copy-Item (Join-Path $raiz "instalador\papa-field.ico") (Join-Path $compilado "instalador\papa-field.ico") -Force
Copy-Item (Join-Path $raiz "instalador\papa-field.ico") (Join-Path $compilado "papa-field.ico") -Force
Copy-Item $archivoCommit (Join-Path $compilado "web_commit.txt") -Force
# ._pth: el Python de la app ve solo sus carpetas y el código; nada del usuario (site-packages
# personales, PYTHONPATH) se mezcla. "import site" procesa los .pth de las librerías.
$pth = @("python311.zip", "DLLs", "Lib", "Lib\site-packages", "..\src", "..\web\backend", "import site")
Set-Content -Path (Join-Path $python "python311._pth") -Value $pth -Encoding ascii
& (Join-Path $python "python.exe") -m compileall -q -j 0 (Join-Path $compilado "src") (Join-Path $compilado "web\backend") | Out-Null
$verificar = & (Join-Path $python "python.exe") -c "import sys, site, papa_field, app; print(papa_field.__version__, site.ENABLE_USER_SITE, len(sys.path))"
Write-Host "Python de la app: $verificar"
if ($LASTEXITCODE -ne 0) { throw "El Python de la app no encuentra el código." }

# Paquete para el portal: PapaField-<versión>-windows.zip con la carpeta "Papa Field" e
# "Instalar Papa Field.cmd". Sin instalador .exe: el Control inteligente de aplicaciones bloqueó
# también el setup.exe de Inno Setup. Instala, actualiza y desinstala papa_field.instalar, con el
# Python firmado de la carpeta.
$version = ([regex]::Match((Get-Content (Join-Path $raiz "src\papa_field\__init__.py") -Raw), '__version__ = "([^"]+)"')).Groups[1].Value
if (-not $version) { throw "No se encontró la versión en src\papa_field\__init__.py" }
$dist = Join-Path $paquete "dist"
$cmd = @(
    "@echo off",
    "rem Instala Papa Field para este usuario, sin administrador, con el Python oficial (firmado) de la carpeta.",
    "echo Instalando Papa Field...",
    "`"%~dp0Papa Field\python\python.exe`" -m papa_field.instalar",
    "if errorlevel 1 pause"
)
Set-Content -Path (Join-Path $dist "Instalar Papa Field.cmd") -Value $cmd -Encoding ascii
$zip = Join-Path $paquete "PapaField-$version-windows.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Write-Host "Armando el paquete $version"
& (Join-Path $env:SystemRoot "System32/tar.exe") -a -c -f $zip -C $dist "Papa Field" "Instalar Papa Field.cmd"
if ($LASTEXITCODE -ne 0) { throw "No se pudo armar el paquete (tar $LASTEXITCODE)." }
Write-Host "Paquete: $zip ($([int]((Get-Item $zip).Length / 1MB)) MB)"
if ($Publicar) {
    if (-not (Test-Path $Versiones)) { throw "No se encuentra la carpeta de versiones del portal: $Versiones" }
    Copy-Item $zip $Versiones -Force
    Write-Host "Copiado a $Versiones. Falta publicarlo en https://papafield.jugauna.com/admin/versiones ($version)."
}

if ($SoloConstruir) {
    Write-Host "Listo (sin instalar): $zip"
    exit 0
}

# Instalar acá igual que en una PC de campo: queda en Aplicaciones instaladas, con accesos directos.
Write-Host "Instalando"
& (Join-Path $compilado "python\python.exe") -m papa_field.instalar --sin-abrir
if ($LASTEXITCODE -ne 0) { throw "No se pudo instalar (código $LASTEXITCODE)." }
# Autoprueba de la app instalada: si Windows bloqueara algo, se ve acá y no en las PC de campo.
Write-Host "Autoprueba"
$informe = Join-Path $env:LOCALAPPDATA "Papa Field\autoprueba.txt"
& (Join-Path $destino "python\python.exe") -m papa_field --autoprueba
if (-not (Select-String -Path $informe -Pattern "Todo bien" -Quiet)) { Get-Content $informe; throw "La autoprueba de la app instalada falló." }
Get-Content $informe -Tail 1
# Si esta computadora cose para la web, Surco vuelve a prenderse (la instalación lo cerró).
& (Join-Path $destino "python\python.exe") -c "from papa_field import nodo; nodo.arranca_con_windows() and nodo.encender()"
Write-Host "Listo: $destino"
