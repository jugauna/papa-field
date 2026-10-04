#!/bin/bash
# Construye Papa Field.app para Mac y la deja en un .zip para el portal (PapaField-<versión>-macos.zip).
# Corre en una Mac o en GitHub Actions (.github/workflows/mac.yml): PyInstaller no arma la app
# de Mac desde Windows. Los proyectos quedan en ~/Library/Application Support/Papa Field.
#
#   instalador/construir-mac.sh               # arma la app y el .zip
#   instalador/construir-mac.sh --autoprueba  # además corre la autoprueba de la app armada
set -euo pipefail

raiz="$(cd "$(dirname "$0")/.." && pwd)"
paquete="$raiz/paquete-mac"
venv="$raiz/.venv-mac"
python="${PYTHON:-python3.11}"

echo "Preparando el entorno de construcción"
if [ ! -x "$venv/bin/python" ]; then
    "$python" -m venv "$venv"
fi
py="$venv/bin/python"
"$py" -m pip install --quiet --upgrade pip
web="$raiz/web"
if [ ! -d "$web/backend/app" ]; then
    git -C "$raiz" submodule update --init
fi
# El backend de la web con sus versiones, y lo propio de la desktop.
"$py" -m pip install --quiet -c "$raiz/instalador/versiones.txt" -r "$web/backend/requirements.txt" -r "$raiz/requirements.txt"
"$py" -m pip install --quiet --no-deps -c "$raiz/instalador/versiones.txt" -r "$raiz/requirements-titiler.txt"
# pystac viene partido en pystac-core y pystac-ext-*: esos sí con sus dependencias.
"$py" -m pip install --quiet -c "$raiz/instalador/versiones.txt" pystac
# Las librerías de cada paquete con nombre propio, para que PyInstaller no las mezcle.
"$py" "$raiz/instalador/separar_dylibs.py" "$("$py" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"

commit_web="$(git -C "$web" rev-parse HEAD)"
echo "Backend de la web: $commit_web"
mkdir -p "$paquete"
echo "$commit_web" > "$paquete/web_commit.txt"

echo "Icono"
"$py" "$raiz/instalador/icono.py" --mac

echo "Empaquetando"
backend="$web/backend"
"$py" -m PyInstaller \
    --noconfirm \
    --clean \
    --windowed \
    --name "Papa Field" \
    --osx-bundle-identifier "com.jugauna.papafield" \
    --icon "$raiz/instalador/papa-field.icns" \
    --paths "$raiz/src" \
    --paths "$backend" \
    --collect-submodules app \
    --collect-submodules papa_field \
    --collect-submodules alembic \
    --collect-submodules uvicorn \
    --collect-submodules titiler.core \
    --collect-data titiler.core \
    --collect-data rio_tiler \
    --collect-all morecantile \
    --collect-all rasterio \
    --collect-all pyproj \
    --collect-all fiona \
    --collect-data rio_cogeo \
    --collect-all pycolmap \
    --hidden-import cv2 \
    --hidden-import python_multipart \
    --hidden-import multipart \
    --add-data "$backend/app/migrations:app/migrations" \
    --add-data "$paquete/web_commit.txt:." \
    --distpath "$paquete/dist" \
    --workpath "$paquete/build" \
    --specpath "$paquete/build" \
    "$raiz/src/papa_field/__main__.py"

app="$paquete/dist/Papa Field.app"
[ -x "$app/Contents/MacOS/Papa Field" ] || { echo "No se generó Papa Field.app"; exit 1; }

version="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$raiz/src/papa_field/__init__.py")"
zip="$paquete/PapaField-$version-macos.zip"
rm -f "$zip"
# ditto conserva los enlaces y los permisos de la app (zip común los rompe).
ditto -c -k --sequesterRsrc --keepParent "$app" "$zip"
echo "Paquete: $zip"

if [ "${1:-}" = "--autoprueba" ]; then
    echo "Autoprueba"
    "$app/Contents/MacOS/Papa Field" --autoprueba || true
    informe="$HOME/Library/Application Support/Papa Field/autoprueba.txt"
    cat "$informe"
    grep -q "Todo bien" "$informe"
fi
