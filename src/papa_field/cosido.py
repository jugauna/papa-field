"""Cosido local con Surco, el motor propio: RGB y multiespectral, en un proceso aparte.

Lo propio de la desktop es dónde corre el cosido: acá, sin NodeODM ni WSL. Lo demás es la web:
el trabajo en la tabla odm_jobs (PhotogrammetryJob, con images_dir para la fecha y el GPS del
vuelo) y la ingesta del resultado como en services/odm_worker.py.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import papa_field
from papa_field import api, backend, portal, revision, surco

backend.preparar()

from app.core.db import SessionLocal  # noqa: E402
from app.models import PhotogrammetryJob, Project  # noqa: E402
from app.services.cog import project_dir, to_cog  # noqa: E402
from app.services.deposito import resolve_flight  # noqa: E402
from app.services.layers import KIND_FILES, upsert_layer  # noqa: E402
from app.services.multispectral import normalize_multispectral  # noqa: E402
from app.services.odm import SENSOR_LABELS, list_images  # noqa: E402

SURCO = "surco"  # odm_uuid de los trabajos de Surco
SENSORES = (("rgb", "RGB (cámara común)"), ("ms", "Multiespectral (bandas G, R, RE, NIR)"))
PRESETS_SURCO = (
    ("rapido", "Rápido"),
    ("calidad", "Calidad (más lento, más detalle)"),
)


def _carpeta_surco(project_id: str) -> Path:
    from app.core.config import settings

    return project_dir(settings.data_dir, project_id) / "surco"


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _ultimo(db, project_id: str) -> PhotogrammetryJob | None:
    return (
        db.query(PhotogrammetryJob)
        .filter(PhotogrammetryJob.project_id == project_id, PhotogrammetryJob.odm_uuid == SURCO)
        .order_by(PhotogrammetryJob.created_at.desc())
        .first()
    )


def estado(project_id: str) -> dict:
    """El último cosido con Surco del proyecto, con exit_code si ya terminó."""
    backend.iniciar()
    db = SessionLocal()
    try:
        job = _ultimo(db, project_id)
        if job is None:
            return {}
        datos = {
            "id": job.id,
            "motor": job.odm_uuid,
            "status": job.status,
            "message": job.message,
            "preset": job.preset,
            "sensor": job.sensor,
            "image_count": job.image_count,
            "images_dir": job.images_dir,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
        }
    finally:
        db.close()
    if datos["status"] == "running":
        consulta = surco.consultar(_carpeta_surco(project_id))
        datos["progress"] = consulta.get("porcentaje", 0)
        datos["message"] = f"Surco: {consulta.get('texto', '')} ({consulta.get('porcentaje', 0)} %)"
        datos["aparte"] = consulta.get("aparte", False)
        if "fin" in consulta:
            datos["fin"] = consulta["fin"]
            datos["exit_code"] = int(consulta["fin"].get("codigo", 2))
    return datos


def _actualizar(job_id: str, **cambios) -> None:
    db = SessionLocal()
    try:
        job = db.get(PhotogrammetryJob, job_id)
        for clave, valor in cambios.items():
            setattr(job, clave, valor)
        if job.status in {"completed", "failed", "canceled"} and job.finished_at is None:
            job.finished_at = _ahora()
        db.commit()
    finally:
        db.close()


def empezar(project_id: str, vuelo: str, preset: str, sensor: str) -> dict:
    """Lanza Surco con las fotos del vuelo. El trabajo queda en odm_jobs."""
    api._editor()
    backend.iniciar()
    actual = estado(project_id)
    if actual.get("status") == "running" and "exit_code" not in actual:
        raise api.ErrorUsuario("Ya se está armando un mapa en este proyecto.")
    carpeta_vuelo = resolve_flight(vuelo)
    fotos = list_images(carpeta_vuelo, sensor)
    if len(fotos) < 3:
        raise api.ErrorUsuario("Hacen falta al menos 3 fotos con GPS")
    return _empezar_surco(project_id, carpeta_vuelo, fotos, preset, sensor)


def _empezar_surco(project_id: str, carpeta_vuelo: Path, fotos: list[Path], preset: str, sensor: str = "rgb") -> dict:
    """Surco en un proceso aparte, sin copiar las fotos (las lee del Depósito)."""
    falta = surco.disponible()
    if falta:
        raise api.ErrorUsuario(f"Surco no puede correr en esta computadora: {falta}")
    trabajo = _carpeta_surco(project_id)
    if trabajo.exists():
        shutil.rmtree(trabajo, ignore_errors=True)
    nombres = [str(foto.relative_to(carpeta_vuelo)) for foto in fotos]
    clave = preset if preset in dict(PRESETS_SURCO) else "rapido"
    surco.lanzar(trabajo, carpeta_vuelo, nombres, trabajo / "orto.tif", clave, sensor)
    db = SessionLocal()
    try:
        job = PhotogrammetryJob(
            project_id=project_id,
            odm_uuid=SURCO,
            status="running",
            progress=0,
            message=f"Surco: armando el mapa con {len(fotos)} fotos {SENSOR_LABELS[sensor]}.",
            preset=clave,
            sensor=sensor,
            image_count=len(fotos),
            images_dir=str(carpeta_vuelo),
        )
        db.add(job)
        db.commit()
    finally:
        db.close()
    return estado(project_id)


def cancelar(project_id: str) -> dict:
    """Corta el cosido con Surco."""
    datos = estado(project_id)
    if datos.get("status") != "running":
        return datos
    surco.cancelar(_carpeta_surco(project_id))
    _actualizar(datos["id"], status="canceled", message="Cosido cancelado")
    return estado(project_id)


def registro(project_id: str, caracteres: int = 4000) -> str:
    ruta = _carpeta_surco(project_id) / surco.REGISTRO
    if not ruta.is_file():
        return ""
    return ruta.read_text(encoding="utf-8", errors="replace")[-caracteres:]


def calidad_del_cosido(sensor: str, resumen: dict, avisos: list[str]) -> dict:
    """Lo que la persona necesita para decidir si confía en el mosaico: cuántas fotos se ubicaron,
    cuántas volvieron al GPS, la escala y las alertas. Queda en el proyecto, por sensor."""
    devueltas = escala = None
    for texto, _segundos in resumen.get("etapas") or []:
        if (m := re.search(r"devueltas al GPS: (\d+)", texto)):
            devueltas = int(m.group(1))
        if (m := re.search(r"escala ([\d.]+)", texto)):
            escala = float(m.group(1))
    return {
        "sensor": sensor,
        "fecha": datetime.now().astimezone().isoformat(timespec="minutes"),
        "version": papa_field.__version__,
        "fotos": resumen.get("fotos") or 0,
        "ubicadas": resumen.get("ubicadas") or 0,
        "devueltas_al_gps": devueltas,
        "escala": escala,
        "resolucion_cm": resumen.get("resolucion_cm") or 0,
        "segundos": resumen.get("segundos") or 0,
        "alertas": avisos,
    }


def guardar_calidad(project_id: str, sensor: str, resumen: dict) -> dict:
    from app.core.config import settings

    calidad = calidad_del_cosido(sensor, resumen, alertas(resumen))
    (project_dir(settings.data_dir, project_id) / f"calidad_{sensor}.json").write_text(
        json.dumps(calidad, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    revision.anotar_duracion(sensor, calidad["fotos"], calidad["segundos"])
    return calidad


def leer_calidad(project_id: str) -> list[dict]:
    """La calidad del último cosido de cada sensor del proyecto (RGB y multiespectral)."""
    from app.core.config import settings

    salida = []
    for sensor in ("rgb", "ms"):
        try:
            salida.append(json.loads((project_dir(settings.data_dir, project_id) / f"calidad_{sensor}.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return salida


COLA_REGISTRO = 20000  # bytes del final de surco.log que viajan con un cosido fallido


def vuelos_procesados() -> dict[str, dict]:
    """Carpeta del Depósito → {'sensores': [...], 'proyectos': [...]} de los cosidos que terminaron,
    para marcar en el Depósito lo que ya se procesó (y se puede borrar para liberar lugar)."""
    backend.iniciar()
    db = SessionLocal()
    try:
        filas = (
            db.query(PhotogrammetryJob.images_dir, PhotogrammetryJob.sensor, Project.name)
            .join(Project, Project.id == PhotogrammetryJob.project_id)
            .filter(PhotogrammetryJob.status == "completed")
            .all()
        )
    finally:
        db.close()
    salida: dict[str, dict] = {}
    for carpeta, sensor, proyecto in filas:
        if not carpeta:
            continue
        dato = salida.setdefault(Path(carpeta).name, {"sensores": [], "proyectos": []})
        if sensor not in dato["sensores"]:
            dato["sensores"].append(sensor)
        if proyecto not in dato["proyectos"]:
            dato["proyectos"].append(proyecto)
    return salida


def alertas(resumen: dict) -> list[str]:
    """Lo que en un cosido que terminó "bien" merece mirarse (un mosaico roto no lanza ninguna
    excepción: así se ve en el portal). Sale de las etapas del resumen de Surco."""
    fotos, ubicadas = resumen.get("fotos") or 0, resumen.get("ubicadas") or 0
    salida = []
    if fotos and "ubicadas" in resumen and ubicadas < 0.9 * fotos:
        salida.append(f"Solo se ubicaron {ubicadas} de {fotos} fotos")
    for texto, _segundos in resumen.get("etapas") or []:
        devueltas = re.search(r"devueltas al GPS: (\d+)", texto)
        if devueltas and fotos and int(devueltas.group(1)) > 0.05 * fotos:
            salida.append(f"{devueltas.group(1)} de {fotos} fotos con muy pocos puntos quedaron en la posición del GPS")
        escala = re.search(r"escala ([\d.]+)", texto)
        if escala and not 0.9 <= float(escala.group(1)) <= 1.1:
            salida.append(f"Escala de la georreferencia atípica ({escala.group(1)})")
    return salida


def _cola_del_registro(project_id: str, datos: dict) -> str:
    """El final de surco.log, sin la carpeta de las fotos (lleva el nombre del cliente o del lote)."""
    try:
        with (_carpeta_surco(project_id) / surco.REGISTRO).open("rb") as archivo:
            archivo.seek(0, 2)
            archivo.seek(max(0, archivo.tell() - COLA_REGISTRO))
            texto = archivo.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if datos.get("images_dir"):
        texto = texto.replace(datos["images_dir"], "<fotos>").replace(datos["images_dir"].replace("\\", "/"), "<fotos>")
    return texto


def _informar(project_id: str, datos: dict, fin: dict, resultado: str, mensaje: str = "") -> None:
    """Deja anotado el informe del cosido para el portal. Nunca rompe el cosido."""
    try:
        resumen = fin.get("resumen") or {}
        informe = {
            "resultado": resultado,
            "sensor": datos.get("sensor") or "",
            "preset": datos.get("preset") or "",
            "fotos": resumen.get("fotos") or datos.get("image_count") or 0,
            "ubicadas": resumen.get("ubicadas") or 0,
            "puntos": resumen.get("puntos") or 0,
            "resolucion_cm": resumen.get("resolucion_cm") or 0,
            "segundos": resumen.get("segundos") or 0,
            "etapas": resumen.get("etapas") or [],
            "alertas": alertas(resumen) if resultado == "ok" else [],
            "mensaje": mensaje or fin.get("mensaje") or "",
            "cola": _cola_del_registro(project_id, datos) if resultado == "fallo" else "",
        }
        portal.anotar_cosido(informe)
    except Exception:  # noqa: BLE001 - el informe es un extra
        logging.warning("No se pudo anotar el informe del cosido", exc_info=True)


def _limpiar_cosido_fallido(project_id: str) -> None:
    """Un cosido que no terminó deja varios GB (base de puntos y mosaico sin comprimir): se borran
    para no ocupar lugar hasta el próximo intento. Queda el registro (surco.log)."""
    carpeta = _carpeta_surco(project_id)
    shutil.rmtree(carpeta / "trabajo", ignore_errors=True)
    for nombre in ("orto.tif", "dsm.tif"):
        try:
            (carpeta / nombre).unlink(missing_ok=True)
        except OSError:
            pass


def revisar(project_id: str) -> dict:
    """Si Surco terminó, ingiere el resultado. Se puede llamar cuantas veces haga falta."""
    datos = estado(project_id)
    if datos.get("status") != "running" or "exit_code" not in datos:
        return datos
    codigo = datos["exit_code"]
    fin = datos.get("fin") or {}
    if codigo == -2:
        _limpiar_cosido_fallido(project_id)
        _actualizar(datos["id"], status="canceled", message="Cosido cancelado")
        return estado(project_id)
    if codigo != 0:
        _limpiar_cosido_fallido(project_id)
        _actualizar(datos["id"], status="failed", message=(fin.get("mensaje") or f"Surco terminó con error {codigo}")[:700])
        _informar(project_id, datos, fin, "fallo", fin.get("mensaje") or f"Surco terminó con error {codigo}")
        return estado(project_id)
    _actualizar(datos["id"], status="ingesting", progress=99, message="Guardando el ortomosaico en el proyecto…")
    try:
        mensaje = _ingerir_surco(project_id, datos, fin.get("resumen") or {})
    except Exception as exc:  # noqa: BLE001 - se muestra al usuario
        _actualizar(datos["id"], status="failed", message=f"Surco armó el ortomosaico pero falló al guardarlo: {exc}"[:700])
        _informar(project_id, datos, fin, "fallo", f"Surco armó el ortomosaico pero falló al guardarlo: {exc}")
        return estado(project_id)
    resumen = fin.get("resumen") or {}
    try:
        calidad = guardar_calidad(project_id, datos.get("sensor") or "rgb", resumen)
        if calidad["alertas"]:
            mensaje += " · Revisá el mosaico antes de usarlo: " + "; ".join(calidad["alertas"])
    except Exception:  # noqa: BLE001 - la calidad es un extra: el mosaico ya está cargado
        logging.warning("No se pudo guardar la calidad del cosido", exc_info=True)
    _actualizar(datos["id"], status="completed", progress=100, message=mensaje)
    _informar(project_id, datos, fin, "ok")
    return estado(project_id)


def _ingerir_surco(project_id: str, datos: dict, resumen: dict) -> str:
    """Como odm_worker de la web: COG, capas del proyecto y fecha y clima del vuelo."""
    from app.core.config import settings
    from app.services.flight import apply_flight_meta

    carpeta = project_dir(settings.data_dir, project_id)
    trabajo = _carpeta_surco(project_id)
    orto = trabajo / "orto.tif"
    if not orto.is_file():
        raise RuntimeError("Surco no dejó el ortomosaico")
    multiespectral = datos.get("sensor") == "ms"
    dsm = trabajo / "dsm.tif"
    con_dsm = False
    db = SessionLocal()
    try:
        if multiespectral:
            # Como _ingest_multispectral de odm_worker: bandas G, R, RE, NIR en float32.
            ordenado = normalize_multispectral(orto, carpeta / "multispectral_raw.tif")
            try:
                cog = to_cog(ordenado, carpeta / KIND_FILES["multispectral"])
            finally:
                ordenado.unlink(missing_ok=True)
            upsert_layer(db, project_id, "multispectral", cog, "surco_multiespectral.tif")
        else:
            cog = to_cog(orto, carpeta / KIND_FILES["orthomosaic"])
            upsert_layer(db, project_id, "orthomosaic", cog, "surco_orto.tif")
            if dsm.is_file():
                try:
                    upsert_layer(db, project_id, "dsm", to_cog(dsm, carpeta / KIND_FILES["dsm"]), "surco_dsm.tif")
                    con_dsm = True
                except Exception:  # noqa: BLE001 - como la web: sin DSM, el ortomosaico queda igual
                    con_dsm = False
        try:
            apply_flight_meta(db, project_id, Path(datos["images_dir"]) if datos.get("images_dir") else None)
        except Exception:  # noqa: BLE001 - como la web: sin metadatos, el mosaico queda igual
            pass
        db.commit()
    finally:
        db.close()
    # Lo intermedio (base de puntos, modelo, ortomosaico sin COG) ocupa cientos de MB.
    shutil.rmtree(trabajo / "trabajo", ignore_errors=True)
    orto.unlink(missing_ok=True)
    dsm.unlink(missing_ok=True)
    minutos = max(1, round(resumen.get("segundos", 0) / 60))
    detalle = f" a {resumen['resolucion_cm']} cm" if resumen.get("resolucion_cm") else ""
    if multiespectral:
        return f"Multiespectral listo con Surco (G, R, RE, NIR){detalle}, en {minutos} min"
    que = "Ortomosaico y modelo de superficie listos" if con_dsm else "Ortomosaico listo"
    return f"{que} con Surco{detalle}, en {minutos} min"
