# Publica una versión de Papa Field de punta a punta: arma Windows, arma Mac en GitHub, copia los
# dos .zip a la carpeta de versiones del portal y los registra en el portal (server1).
#
#   .\scripts\publicar.ps1 -Notas "Qué cambió, en una o dos frases"
#   .\scripts\publicar.ps1 -Notas "..." -SinMac        # solo Windows
#   .\scripts\publicar.ps1 -Notas "..." -Simular       # muestra los pasos y no hace nada
#
# Antes de arrancar revisa que todo esté commiteado y pusheado (Mac arma lo que hay en GitHub) y que
# la versión no esté publicada ya. Si algo falla a la mitad, se puede volver a correr: lo que ya
# está publicado se saltea. Necesita: gh (con la cuenta dueña del repo), ssh a server1 sin clave y
# acceso a la carpeta de versiones del portal (P:\portal\versiones o \\192.168.0.206\vuelos\portal\versiones).
param(
    [Parameter(Mandatory = $true)][string]$Notas,
    [string]$Versiones = "\\192.168.0.206\vuelos\portal\versiones",
    [string]$Servidor = "juan@192.168.0.206",
    [string]$Contenedor = "papafield-portal-1",
    [switch]$SinMac,
    [switch]$Simular
)
$ErrorActionPreference = "Stop"
$raiz = Split-Path -Parent $PSScriptRoot
Set-Location $raiz

function Paso($texto) { Write-Host "`n== $texto" -ForegroundColor Cyan }
function Hacer($texto, [scriptblock]$accion) {
    if ($Simular) { Write-Host "   [simulado] $texto" -ForegroundColor DarkGray } else { & $accion }
}
function Sha($ruta) { (Get-FileHash -Algorithm SHA256 $ruta).Hash.ToLower() }
# En PowerShell 5.1, con $ErrorActionPreference = "Stop", lo que un programa externo escribe en stderr
# corta el script aunque se redirija con 2>$null: gh avisa "release not found" cuando todo está bien.
function Silencioso([scriptblock]$accion) {
    $antes = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $accion 2>$null | Out-Null } finally { $ErrorActionPreference = $antes }
}

# Lo que se manda al servidor viaja en UTF-8 y sin escapes: las notas llevan acentos y comillas.
$OutputEncoding = [Text.UTF8Encoding]::new($false)
function EnPortal([string]$codigo) {
    $codigo | ssh $Servidor "docker exec -i $Contenedor python -"
    if ($LASTEXITCODE -ne 0) { throw "Falló el comando en el portal." }
}

Paso "Revisando el repositorio"
$version = (Select-String -Path "src\papa_field\__init__.py" -Pattern '__version__ = "([^"]+)"').Matches[0].Groups[1].Value
Write-Host "   Versión: $version"
if (git status --porcelain --untracked-files=no) { throw "Hay cambios sin commitear: commiteá antes de publicar." }
git fetch -q origin
$local = git rev-parse HEAD
$remoto = git rev-parse origin/main
if ($local -ne $remoto) { throw "El repositorio local no coincide con GitHub (origin/main). Hacé push antes: Mac arma lo que está en GitHub." }
if (-not (Test-Path $Versiones)) { throw "No se encuentra la carpeta de versiones del portal: $Versiones" }

$zipWin = "PapaField-$version-windows.zip"
$zipMac = "PapaField-$version-macos.zip"
$publicadas = (@'
from portal.db import SessionLocal
from portal.models import Version
db = SessionLocal()
for v in db.query(Version).all():
    print(v.version, v.plataforma)
'@ | ssh $Servidor "docker exec -i $Contenedor python -") -split "`n" | ForEach-Object { $_.Trim() }
$yaWin = $publicadas -contains "$version windows"
$yaMac = $publicadas -contains "$version macos"
Write-Host "   En el portal: Windows $(if ($yaWin) {'ya publicada'} else {'falta'}), Mac $(if ($yaMac) {'ya publicada'} else {'falta'})"
if ($yaWin -and ($yaMac -or $SinMac)) { Write-Host "Nada que publicar: la $version ya está en el portal."; return }

# Mac se arma en GitHub mientras Windows se arma acá.
$corridaMac = $null
# Si el .zip de Mac ya está en la carpeta (una corrida anterior que se cortó), no se arma de nuevo.
$macEnCarpeta = Test-Path (Join-Path $Versiones $zipMac)
if ($macEnCarpeta -and -not $yaMac) { Write-Host "   $zipMac ya está en la carpeta de versiones: no se vuelve a armar." }
if (-not $SinMac -and -not $yaMac -and -not $macEnCarpeta) {
    Paso "Lanzando el armado de Mac en GitHub"
    Hacer "gh workflow run mac.yml" {
        gh workflow run mac.yml --ref main | Out-Null
        Start-Sleep -Seconds 6
        $script:corridaMac = (gh run list --workflow mac.yml -L 1 --json databaseId --jq '.[0].databaseId')
        Write-Host "   Corrida $script:corridaMac"
    }
}

if (-not $yaWin) {
    Paso "Armando Windows (instala acá y corre la autoprueba)"
    Hacer "instalador\construir.ps1 -Publicar -Versiones $Versiones" {
        & "$raiz\instalador\construir.ps1" -Publicar -Versiones $Versiones
        if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) { throw "Falló el armado de Windows." }
    }
}

if ($corridaMac -or ($Simular -and -not $SinMac -and -not $yaMac -and -not $macEnCarpeta)) {
    Paso "Esperando el armado de Mac"
    Hacer "gh run watch + gh release download mac-$version" {
        gh run watch $corridaMac --exit-status --interval 30 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "El armado de Mac falló: gh run view $corridaMac --log-failed" }
        $tmp = Join-Path $env:TEMP "papafield-mac-$version"
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
        New-Item -ItemType Directory $tmp | Out-Null
        # Si la cuota de artefactos de GitHub está llena, el workflow deja el zip en un release borrador.
        Silencioso { gh release download "mac-$version" -D $tmp }
        if (-not (Test-Path (Join-Path $tmp $zipMac))) { gh run download $corridaMac -n papa-field-macos -D $tmp }
        if (-not (Test-Path (Join-Path $tmp $zipMac))) { throw "No encontré $zipMac en lo que armó GitHub." }
        Copy-Item (Join-Path $tmp $zipMac) $Versiones -Force
        Silencioso { gh release delete "mac-$version" --yes }
    }
}

Paso "Publicando en el portal"
$notas64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Notas))
foreach ($par in @(@("windows", $zipWin, $yaWin), @("macos", $zipMac, $yaMac))) {
    $plataforma, $archivo, $ya = $par
    if ($ya -or ($plataforma -eq "macos" -and $SinMac)) { continue }
    Hacer "registrar $archivo ($plataforma)" {
        EnPortal @"
import base64
from portal.db import SessionLocal
from portal import versiones
notas = base64.b64decode("$notas64").decode("utf-8")
db = SessionLocal()
fila = versiones.publicar(db, "$archivo", "$version", "$plataforma", notas)
print("publicada", fila.version, fila.plataforma, fila.sha256[:12])
"@
        $local = Sha (Join-Path $Versiones $archivo)
        Write-Host "   SHA-256 del archivo en la carpeta del portal: $($local.Substring(0, 12))"
    }
}

Paso "Listo"
Hacer "mostrar lo que ofrece el portal" {
    EnPortal @"
from portal.db import SessionLocal
from portal import versiones
db = SessionLocal()
print({p: v.version for p, v in versiones.ultimas(db).items() if v})
"@
}
