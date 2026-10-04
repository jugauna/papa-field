"""Mac: cada paquete con librerías propias (rasterio, pyproj, fiona, shapely, cv2…) trae su copia
en <paquete>/.dylibs con el mismo nombre (libproj.25.dylib, libsqlite3…). PyInstaller las junta
en una sola carpeta y una pisa a la otra: pyproj terminaba cargando la PROJ de rasterio, que
tiene los símbolos renombrados, y la app no arrancaba ("Symbol not found: _proj_context_create").

Antes de empaquetar, se les antepone el nombre del paquete (libproj.25.dylib →
pyproj_libproj.25.dylib) y se corrigen las referencias con install_name_tool. Toca solo el
entorno de construcción (.venv-mac).

    python instalador/separar_dylibs.py <site-packages>
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def dependencias(archivo: Path) -> list[str]:
    salida = subprocess.run(["otool", "-L", str(archivo)], capture_output=True, text=True, check=True).stdout
    return [linea.strip().split(" (")[0] for linea in salida.splitlines()[1:] if linea.strip()]


def es_macho(archivo: Path) -> bool:
    try:
        with archivo.open("rb") as fh:
            magia = fh.read(4)
    except OSError:
        return False
    return magia in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def separar(paquete: Path) -> int:
    carpeta = paquete / ".dylibs"
    prefijo = paquete.name.replace(".", "_") + "_"
    nombres = {}
    for lib in sorted(carpeta.glob("*.dylib")):
        if lib.name.startswith(prefijo):
            continue  # ya separado en una corrida anterior
        nuevo = lib.with_name(prefijo + lib.name)
        lib.rename(nuevo)
        nombres[lib.name] = nuevo.name
    if not nombres:
        return 0
    for archivo in [p for p in paquete.rglob("*") if p.is_file() and (p.suffix in (".so", ".dylib") or es_macho(p))]:
        cambios = []
        for dep in dependencias(archivo):
            base = dep.rsplit("/", 1)[-1]
            if base in nombres and (".dylibs/" in dep or dep.startswith(("@loader_path/", "@rpath/"))):
                cambios += ["-change", dep, dep[: -len(base)] + nombres[base]]
        if archivo.parent == carpeta:
            cambios += ["-id", f"@rpath/{archivo.name}"]
        if cambios:
            subprocess.run(["install_name_tool", *cambios, str(archivo)], check=True, capture_output=True)
            # En Apple Silicon una librería modificada sin firmar no carga: firma local (ad hoc).
            subprocess.run(["codesign", "--force", "--sign", "-", str(archivo)], check=True, capture_output=True)
    return len(nombres)


def main() -> None:
    sitio = Path(sys.argv[1])
    for carpeta in sorted(sitio.glob("*/.dylibs")):
        cantidad = separar(carpeta.parent)
        if cantidad:
            print(f"{carpeta.parent.name}: {cantidad} librerías separadas")


if __name__ == "__main__":
    main()
