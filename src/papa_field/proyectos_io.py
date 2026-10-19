"""Un proyecto completo en un archivo (.papafield) para pasarlo a otra computadora.

Es un ZIP con un manifest.json (el proyecto, sus capas y sus zonas) y los GeoTIFF de las capas
tal como están en el proyecto, sin recomprimir (ya vienen comprimidos y pasan los 4 GB). Sirve
para que el operador le entregue el trabajo al analista, o para llevarlo entre la Yoga y la Mac.

No lleva las fotos del Depósito ni lo intermedio del cosido: solo lo que se ve y se calcula
con el proyecto. Las fotos se pasan aparte, son decenas de GB.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

import papa_field
from papa_field import api, backend

backend.preparar()

from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models import Layer, Project, Zone  # noqa: E402
from app.services.cog import project_dir  # noqa: E402
from app.services.layers import KIND_FILES, upsert_layer  # noqa: E402

FORMATO = 1
EXTENSION = ".papafield"
MANIFEST = "manifest.json"
# Columnas que no viajan: las propias de cada base o que apuntan a otra cosa de esta computadora.
SIN_PROYECTO = {"id", "created_at", "updated_at", "field_id", "context_checked_at"}
SIN_CAPA = {"id", "project_id", "created_at", "cog_path"}
SIN_ZONA = {"id", "project_id", "created_at"}
FECHAS = {"flight_started_at", "flight_ended_at"}


def _columnas(fila, excluir: set[str]) -> dict:
    datos = {}
    for columna in fila.__table__.columns:
        if columna.name in excluir:
            continue
        valor = getattr(fila, columna.name)
        datos[columna.name] = valor.isoformat() if isinstance(valor, datetime) else valor
    return datos


def _recibir(modelo, datos: dict, excluir: set[str]) -> dict:
    """Solo las columnas que esta versión conoce: un archivo de otra versión no rompe la importación."""
    nombres = {c.name for c in modelo.__table__.columns} - excluir
    salida = {}
    for clave, valor in datos.items():
        if clave not in nombres:
            continue
        salida[clave] = datetime.fromisoformat(valor) if clave in FECHAS and valor else valor
    return salida


def _archivos_de(capas: list[Layer], carpeta: Path) -> list[tuple[str, Path]]:
    salida = []
    for capa in capas:
        nombre = KIND_FILES.get(capa.kind)
        ruta = carpeta / nombre if nombre else None
        if ruta and ruta.is_file():
            salida.append((nombre, ruta))
    return salida


def tamano_estimado(project_id: str) -> int:
    """Bytes que va a pesar el archivo (los GeoTIFF de las capas)."""
    backend.iniciar()
    db = SessionLocal()
    try:
        proyecto = db.get(Project, project_id)
        if proyecto is None:
            raise api.ErrorUsuario("El proyecto no existe")
        return sum(ruta.stat().st_size for _n, ruta in _archivos_de(proyecto.layers, project_dir(settings.data_dir, project_id)))
    finally:
        db.close()


def exportar(project_id: str, destino: Path, avance=None) -> Path:
    """Guarda el proyecto en `destino`. Se arma en un archivo temporal y se renombra al terminar."""
    backend.iniciar()
    destino = Path(destino)
    db = SessionLocal()
    try:
        proyecto = db.get(Project, project_id)
        if proyecto is None:
            raise api.ErrorUsuario("El proyecto no existe")
        archivos = _archivos_de(proyecto.layers, project_dir(settings.data_dir, project_id))
        manifiesto = {
            "formato": FORMATO,
            "exportado": datetime.now().astimezone().isoformat(timespec="seconds"),
            "papa_field": papa_field.__version__,
            "proyecto": _columnas(proyecto, SIN_PROYECTO),
            "capas": [
                {**_columnas(capa, SIN_CAPA), "archivo": KIND_FILES[capa.kind]}
                for capa in proyecto.layers
                if capa.kind in KIND_FILES and any(nombre == KIND_FILES[capa.kind] for nombre, _r in archivos)
            ],
            "zonas": [_columnas(zona, SIN_ZONA) for zona in proyecto.zones],
        }
    finally:
        db.close()
    total = sum(ruta.stat().st_size for _n, ruta in archivos)
    try:
        libre = shutil.disk_usage(destino.parent).free
    except OSError as exc:
        raise api.ErrorUsuario(f"No se puede guardar en esa carpeta: {exc}") from exc
    if libre < total * 1.02 + 10_000_000:
        raise api.ErrorUsuario(f"No hay lugar: el proyecto pesa {total / 1e9:.1f} GB y quedan {libre / 1e9:.1f} GB libres en ese disco")
    temporal = destino.with_name(destino.name + ".parte")
    hecho = 0
    try:
        with zipfile.ZipFile(temporal, "w", zipfile.ZIP_STORED, allowZip64=True) as paquete:
            paquete.writestr(MANIFEST, json.dumps(manifiesto, ensure_ascii=False, indent=1), compress_type=zipfile.ZIP_DEFLATED)
            for nombre, ruta in archivos:
                with ruta.open("rb") as origen, paquete.open(nombre, "w", force_zip64=True) as salida:
                    while bloque := origen.read(8 * 1024 * 1024):
                        salida.write(bloque)
                        hecho += len(bloque)
                        if avance:
                            avance(hecho, total)
        temporal.replace(destino)
    except OSError as exc:
        temporal.unlink(missing_ok=True)
        raise api.ErrorUsuario(f"No se pudo guardar: {exc}") from exc
    return destino


def importar(origen: Path, avance=None):
    """Crea un proyecto nuevo con lo que trae el archivo. Nunca pisa uno existente."""
    api._editor()
    backend.iniciar()
    origen = Path(origen)
    try:
        paquete = zipfile.ZipFile(origen)
    except (OSError, zipfile.BadZipFile) as exc:
        raise api.ErrorUsuario("Ese archivo no es un proyecto de Papa Field") from exc
    with paquete:
        try:
            manifiesto = json.loads(paquete.read(MANIFEST))
        except (KeyError, ValueError) as exc:
            raise api.ErrorUsuario("Ese archivo no es un proyecto de Papa Field") from exc
        if manifiesto.get("formato") != FORMATO:
            raise api.ErrorUsuario("Ese proyecto es de una versión más nueva de Papa Field: actualizá la app para abrirlo")
        permitidos = set(KIND_FILES.values())
        miembros = {i.filename: i for i in paquete.infolist() if i.filename in permitidos}
        total = sum(i.file_size for i in miembros.values())
        libre = shutil.disk_usage(settings.data_dir).free
        if libre < total * 1.05 + 1_000_000_000:
            raise api.ErrorUsuario(f"No hay lugar: el proyecto pesa {total / 1e9:.1f} GB y quedan {libre / 1e9:.1f} GB libres")
        db = SessionLocal()
        proyecto = None
        try:
            datos = _recibir(Project, manifiesto["proyecto"], SIN_PROYECTO)
            existentes = {nombre for (nombre,) in db.query(Project.name).all()}
            base, nombre, n = datos.get("name") or "Proyecto importado", datos.get("name") or "Proyecto importado", 1
            while nombre in existentes:
                n += 1
                nombre = f"{base} ({n})"
            datos["name"] = nombre
            proyecto = Project(**datos)
            db.add(proyecto)
            db.flush()
            carpeta = project_dir(settings.data_dir, proyecto.id)
            hecho = 0
            for capa in manifiesto.get("capas", []):
                archivo = capa.get("archivo")
                if archivo not in miembros:
                    continue
                destino = carpeta / archivo
                with paquete.open(archivo) as entrada, destino.open("wb") as salida:
                    while bloque := entrada.read(8 * 1024 * 1024):
                        salida.write(bloque)
                        hecho += len(bloque)
                        if avance:
                            avance(hecho, total)
                fila = upsert_layer(db, proyecto.id, capa["kind"], destino, capa.get("filename") or archivo)
                # Los valores del rango de colores que tenía el proyecto, no los recalculados.
                for campo in ("value_min", "value_max"):
                    if capa.get(campo) is not None:
                        setattr(fila, campo, capa[campo])
            for zona in manifiesto.get("zonas", []):
                db.add(Zone(project_id=proyecto.id, **_recibir(Zone, zona, SIN_ZONA)))
            db.commit()
            return api.proyecto(proyecto.id)
        except Exception:
            db.rollback()
            if proyecto is not None:
                shutil.rmtree(project_dir(settings.data_dir, proyecto.id), ignore_errors=True)
            raise
        finally:
            db.close()
