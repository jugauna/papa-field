"""La API de la web, llamada en el mismo proceso: sin HTTP y sin servidor.

Cada función de acá llama al endpoint de backend/app/api con una sesión local y devuelve lo
mismo que el frontend recibe en JSON (los esquemas de app.schemas). Los errores para la
persona llegan como ErrorUsuario, venga de un HTTPException o de un UserError.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

from papa_field import backend, licencia

backend.preparar()

from fastapi import HTTPException, UploadFile  # noqa: E402

from app.api import cultivo as api_cultivo  # noqa: E402
from app.api import deposito as api_deposito  # noqa: E402
from app.api import projects as api_projects  # noqa: E402
from app.api import zones as api_zones  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.core.errors import UserError  # noqa: E402
from app.schemas import (  # noqa: E402
    DepositoCreate,
    IndexRequest,
    ProjectCreate,
    ProjectUpdate,
    ReportRequest,
    ZoneCreate,
    ZoneUpdate,
)

# La desktop la usa una sola persona, con permisos de edición (los endpoints miran user.role).
USUARIO = SimpleNamespace(id="desktop", username="desktop", role="admin", active=True)


class ErrorUsuario(ValueError):
    """Mensaje para mostrar tal cual."""


def _editor():
    """USUARIO para lo que crea, edita o calcula. Con la prueba vencida la app queda en solo
    lectura (licencia.py): se puede mirar y exportar, que sigue usando USUARIO."""
    try:
        licencia.exigir_escritura()
    except licencia.SoloLectura as exc:
        raise ErrorUsuario(str(exc)) from None
    return USUARIO


def _llamar(funcion, *args, sesion: bool = True, **kwargs):
    backend.iniciar()
    db = SessionLocal() if sesion else None
    try:
        if sesion:
            kwargs["db"] = db
        return funcion(*args, **kwargs)
    except HTTPException as exc:
        raise ErrorUsuario(str(exc.detail)) from exc
    except UserError as exc:
        raise ErrorUsuario(str(exc)) from exc
    finally:
        if db is not None:
            db.close()


def _archivo(ruta: Path) -> UploadFile:
    return UploadFile(file=ruta.open("rb"), filename=ruta.name)


# --- Proyectos (api/projects.py) ------------------------------------------------------


def proyectos():
    """GET /projects"""
    return _llamar(api_projects.list_projects)


def crear_proyecto(nombre: str, notas: str = ""):
    """POST /projects"""
    return _llamar(api_projects.create_project, ProjectCreate(name=nombre, notes=notas), _=_editor())


def proyecto(project_id: str):
    """GET /projects/{id}: completa fecha y clima del vuelo y registra los rásters del disco."""
    return _llamar(api_projects.get_project_detail, project_id, titiler=None)


def actualizar_proyecto(project_id: str, **campos):
    """PATCH /projects/{id}. Solo se mandan los campos pasados, como el frontend (model_fields_set)."""
    return _llamar(api_projects.update_project, project_id, ProjectUpdate(**campos), _=_editor())


def borrar_proyecto(project_id: str) -> None:
    """DELETE /projects/{id}"""
    _llamar(api_projects.delete_project, project_id, _=_editor())


def importar_raster(project_id: str, ruta: Path, kind: str):
    """POST /projects/{id}/rasters"""
    archivo = _archivo(ruta)
    try:
        return _llamar(api_projects.upload_raster, project_id, kind=kind, file=archivo, titiler=None, _=_editor())
    finally:
        archivo.file.close()


def mosaico_de_prueba(project_id: str):
    """Ortomosaico y DSM sintéticos (services/sample_raster.py), solo para la autoprueba y los
    tests. Ya no hay botón ni endpoint: con un clic pisaba el ortomosaico real de un proyecto."""
    from app.core.config import settings
    from app.services.cog import project_dir
    from app.services.layers import upsert_layer
    from app.services.sample_raster import write_sample_field

    db = SessionLocal()
    try:
        rgb, dsm = write_sample_field(project_dir(settings.data_dir, project_id))
        upsert_layer(db, project_id, "orthomosaic", rgb, "muestra_ortomosaico.tif")
        upsert_layer(db, project_id, "dsm", dsm, "muestra_dsm.tif")
        db.commit()
    finally:
        db.close()
    return proyecto(project_id)


def exportar_capa(project_id: str, kind: str, destino: Path) -> Path:
    """Copia el GeoTIFF (COG) de una capa del proyecto adonde eligió la persona. No toca el proyecto:
    sigue andando con la prueba vencida (solo lectura). Un ortomosaico grande pasa los 4 GB."""
    from app.core.config import settings
    from app.services.cog import project_dir
    from app.services.layers import KIND_FILES

    if kind not in KIND_FILES:
        raise ErrorUsuario("Capa desconocida")
    origen = project_dir(settings.data_dir, project_id) / KIND_FILES[kind]
    if not origen.is_file():
        raise ErrorUsuario("Esa capa no tiene archivo en esta computadora")
    destino = Path(destino)
    try:
        libre = shutil.disk_usage(destino.parent).free
    except OSError as exc:
        raise ErrorUsuario(f"No se puede guardar en esa carpeta: {exc}") from exc
    if libre < origen.stat().st_size * 1.05:
        raise ErrorUsuario(
            f"No hay lugar: la capa pesa {origen.stat().st_size / 1e9:.1f} GB y quedan {libre / 1e9:.1f} GB libres en ese disco"
        )
    temporal = destino.with_name(destino.name + ".parte")
    try:
        shutil.copyfile(origen, temporal)
        temporal.replace(destino)
    except OSError as exc:
        temporal.unlink(missing_ok=True)
        raise ErrorUsuario(f"No se pudo guardar: {exc}") from exc
    return destino


def generar_indices(project_id: str, kinds: list[str]):
    """POST /projects/{id}/indices (tarea)"""
    return _llamar(api_projects.generate_indices, project_id, IndexRequest(indices=kinds), _=_editor())


def tarea(project_id: str, task_id: str):
    """GET /projects/{id}/tasks/{task_id}"""
    return _llamar(api_projects.project_task, project_id, task_id, sesion=False)


def histograma(project_id: str, kind: str, vmin: float | None = None, vmax: float | None = None, bins: int = 48):
    """GET /projects/{id}/layers/{kind}/histogram"""
    return _llamar(api_projects.layer_histogram, project_id, kind, bins=bins, vmin=vmin, vmax=vmax)


def pedir_informe(project_id: str, **campos):
    """POST /projects/{id}/reports/pdf (tarea). Las vistas previas salen del TiTiler local."""
    from papa_field import tiler

    tiler.asegurar()
    backend.actualizar_configuracion()
    return _llamar(api_projects.create_report, project_id, ReportRequest(**campos), user=USUARIO)


def guardar_informe(project_id: str, resultado: dict, destino: Path) -> Path:
    """GET /projects/{id}/reports/{name}: el PDF se copia adonde eligió la persona y se borra del lugar de trabajo."""
    from app.services.informe import report_path

    ruta = report_path(project_id, resultado["file"])
    if ruta is None:
        raise ErrorUsuario("El informe ya se descargó o no existe")
    destino.write_bytes(ruta.read_bytes())
    ruta.unlink(missing_ok=True)
    return destino


# --- Zonas (api/zones.py) ----------------------------------------------------------------


def zonas(project_id: str):
    """GET /projects/{id}/zones"""
    return _llamar(api_zones.list_zones, project_id)


def exportar_zonas(project_id: str) -> dict:
    """GET /projects/{id}/zones/export"""
    respuesta = _llamar(api_zones.export_zones, project_id)
    return json.loads(respuesta.body)


def crear_zona(project_id: str, **campos):
    """POST /projects/{id}/zones"""
    return _llamar(api_zones.create_zone, project_id, ZoneCreate(**campos), _=_editor())


def importar_lote(project_id: str, ruta: Path):
    """POST /projects/{id}/zones/import"""
    archivo = _archivo(ruta)
    try:
        return _llamar(api_zones.import_boundary, project_id, file=archivo, _=_editor())
    finally:
        archivo.file.close()


def zonas_de_indice(project_id: str, kind: str):
    """POST /projects/{id}/zones/auto-vari?kind= (tarea)"""
    return _llamar(api_zones.generate_vari_zones, project_id, kind=kind, _=_editor())


def detectar_lote(project_id: str, kind: str):
    """POST /projects/{id}/zones/auto-boundary?kind= (tarea)"""
    return _llamar(api_zones.generate_boundary, project_id, kind=kind, _=_editor())


def lectura(project_id: str, recipe: str):
    """POST /projects/{id}/zones/readings/{recipe} (tarea)"""
    return _llamar(api_zones.generate_reading, project_id, recipe, _=_editor())


def usar_como_lote(project_id: str, zone_id: str):
    """POST /projects/{id}/zones/{zone_id}/as-boundary"""
    return _llamar(api_zones.set_as_boundary, project_id, zone_id, _=_editor())


def actualizar_zona(project_id: str, zone_id: str, **campos):
    """PATCH /projects/{id}/zones/{zone_id}"""
    return _llamar(api_zones.update_zone, project_id, zone_id, ZoneUpdate(**campos), _=_editor())


def borrar_zona(project_id: str, zone_id: str) -> None:
    """DELETE /projects/{id}/zones/{zone_id}"""
    _llamar(api_zones.delete_zone, project_id, zone_id, _=_editor())


def estadisticas_zona(project_id: str, zone_id: str, kind: str):
    """GET /projects/{id}/zones/{zone_id}/stats"""
    return _llamar(api_zones.zone_stats, project_id, zone_id, kind=kind)


# --- Cultivo (api/cultivo.py) -------------------------------------------------------------


def cultivo(project_id: str):
    """GET /projects/{id}/cultivo"""
    return _llamar(api_cultivo.get_cultivo, project_id)


def medir_canopia(project_id: str):
    """POST /projects/{id}/canopy"""
    return _llamar(api_cultivo.measure_canopy, project_id, _=_editor())


def actualizar_curva(project_id: str):
    """POST /projects/{id}/series (tarea)"""
    return _llamar(api_cultivo.update_series, project_id, _=_editor())


def comparar_vuelos(project_id: str, other_id: str, kind: str):
    """POST /projects/{id}/compare (tarea)"""
    return _llamar(api_cultivo.compare_flights, project_id, other_id=other_id, kind=kind, _=_editor())


def dosis_zip(project_id: str) -> bytes:
    """GET /projects/{id}/vra.zip"""
    return _llamar(api_cultivo.export_vra, project_id, _=USUARIO).body


MUESTREO_MAX_S = 180


def _muestreo_hijo(carpeta: str, project_id: str, por_zona: int, formato: str | None, cola) -> None:
    try:
        backend.usar_carpeta(Path(carpeta))
        if formato:
            respuesta = _llamar(api_cultivo.download_sampling, project_id, formato, por_zona=por_zona)
            cola.put(("ok", respuesta.body))
        else:
            puntos = _llamar(api_cultivo.get_sampling, project_id, por_zona=por_zona)
            cola.put(("ok", [dict(punto) for punto in puntos]))
    except ErrorUsuario as exc:
        cola.put(("error", str(exc)))
    except Exception as exc:  # noqa: BLE001 - se informa en el proceso principal
        cola.put(("falla", repr(exc)))


def _muestreo(project_id: str, por_zona: int, formato: str | None):
    """El endpoint de la web en otro proceso con tope de tiempo: con zonas muy salpicadas
    (el mosaico de prueba) muestreo.py no termina y llena la memoria (ver PARIDAD.md)."""
    import multiprocessing
    import queue as colas

    from app.core.config import settings

    backend.iniciar()
    por_zona = max(1, min(10, int(por_zona)))
    contexto = multiprocessing.get_context("spawn")
    cola = contexto.Queue()
    proceso = contexto.Process(
        target=_muestreo_hijo, args=(str(settings.data_dir), project_id, por_zona, formato, cola), daemon=True
    )
    proceso.start()
    try:
        tipo, valor = cola.get(timeout=MUESTREO_MAX_S)
    except colas.Empty:
        proceso.terminate()
        proceso.join(5)
        raise ErrorUsuario(
            f"El muestreo pasó los {MUESTREO_MAX_S // 60} minutos y se cortó. Pasa con zonas muy salpicadas: "
            "probá con una lectura VARI, con más margen o con zonas de un lote real."
        ) from None
    proceso.join(5)
    if tipo == "ok":
        return valor
    if tipo == "error":
        raise ErrorUsuario(valor)
    raise RuntimeError(valor)


def puntos_muestreo(project_id: str, por_zona: int = 3) -> list[dict]:
    """GET /projects/{id}/muestreo"""
    return _muestreo(project_id, por_zona, None)


def muestreo_archivo(project_id: str, por_zona: int, formato: str) -> bytes:
    """GET /projects/{id}/muestreo.{kml|gpx}"""
    return _muestreo(project_id, por_zona, formato)


# --- Depósito (api/deposito.py) -----------------------------------------------------------


def vuelos():
    """GET /deposito/vuelos"""
    return _llamar(api_deposito.get_flights, sesion=False)


def crear_vuelo(nombre: str):
    """POST /deposito/vuelos"""
    return _llamar(api_deposito.add_flight, DepositoCreate(name=nombre), _=_editor(), sesion=False)


def borrar_vuelo(nombre: str):
    """DELETE /deposito/vuelos/{name}"""
    return _llamar(api_deposito.remove_flight, nombre, _=_editor(), sesion=False)


def archivos_vuelo(nombre: str) -> dict:
    """GET /deposito/vuelos/{name}"""
    return _llamar(api_deposito.get_flight, nombre, sesion=False)


def _enlazar(nombre: str, ruta: Path, sobrescribir: bool) -> dict | None:
    """Si la foto está en el mismo disco que el Depósito, se enlaza en vez de copiarla: no ocupa lugar
    de más ni tarda (un vuelo con las dos cámaras son ~80 GB). Las fotos no se modifican, así que un
    enlace es igual que una copia; borrar la carpeta del Depósito no toca el original. None si no
    se puede (otro disco, la tarjeta del dron, un tipo o tamaño que rechaza la copia normal)."""
    from app.services.deposito import MAX_FILE_BYTES, resolve_flight, safe_filename

    try:
        carpeta = resolve_flight(nombre)
        origen = ruta.stat()
        if not carpeta.is_dir() or origen.st_size > MAX_FILE_BYTES or origen.st_dev != carpeta.stat().st_dev:
            return None
        destino = carpeta / safe_filename(ruta.name)
        if destino.exists():
            if destino.stat().st_size == origen.st_size and not sobrescribir:
                return {"name": destino.name, "bytes": origen.st_size, "skipped": True}
            destino.unlink()
        os.link(ruta, destino)
    except (OSError, ValueError, UserError):
        return None
    return {"name": destino.name, "bytes": origen.st_size, "skipped": False, "enlazado": True}


def _abrir_con_reintentos(ruta: Path, intentos: int = 3, espera: float = 1.5) -> UploadFile:
    """Un disco de red (P:) se corta a veces un instante: se reintenta antes de dar el archivo por perdido."""
    for intento in range(1, intentos + 1):
        try:
            return _archivo(ruta)
        except OSError as exc:
            if intento == intentos:
                raise ErrorUsuario(f"No se pudo leer el archivo (¿se cortó el disco de red?): {exc.strerror or exc}") from exc
            time.sleep(espera)


def subir_archivo(nombre: str, ruta: Path, sobrescribir: bool = False):
    """POST /deposito/vuelos/{name}/archivos. Un archivo ilegible es un ErrorUsuario: la copia sigue con los demás."""
    enlazado = _enlazar(nombre, ruta, sobrescribir)
    if enlazado is not None:
        return enlazado
    archivo = _abrir_con_reintentos(ruta)
    try:
        return _llamar(api_deposito.upload_file, nombre, file=archivo, overwrite=sobrescribir, _=_editor(), sesion=False)
    finally:
        archivo.file.close()


# --- Tareas --------------------------------------------------------------------------------


def esperar(project_id: str, inicio, cada: float = 0.3, limite: float | None = None):
    """Corre una tarea y espera el resultado (herramientas y tests; la ventana la sigue sin bloquear)."""
    task = inicio
    final = time.monotonic() + limite if limite else None
    while True:
        estado = tarea(project_id, task.id)
        if estado.status == "completed":
            return estado.result
        if estado.status == "failed":
            raise ErrorUsuario(estado.message or "Falló el cálculo")
        if final and time.monotonic() > final:
            raise ErrorUsuario("El cálculo tardó demasiado")
        time.sleep(cada)


