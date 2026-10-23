"""Qué mirar antes de procesar un vuelo, para no enterarse a la hora de que algo estaba mal.

Cada aviso trae un nivel: "bloqueo" (no se puede procesar), "aviso" (se puede, pero conviene leerlo)
o "info". También estima el espacio que va a ocupar el cosido y cuánto va a tardar, con lo que
tardaron los cosidos anteriores en esta computadora.
"""

from __future__ import annotations

import json
import shutil
import statistics
from pathlib import Path

from papa_field import backend
from papa_field.rutas import carpeta_datos

backend.preparar()

from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models import PhotogrammetryJob  # noqa: E402
from app.services.deposito import resolve_flight  # noqa: E402
from app.services.odm import list_images  # noqa: E402

from papa_field.surco import motor, multiespectral  # noqa: E402

HISTORIAL = "historial-cosidos.json"
MAX_HISTORIAL = 20
# Lo que ocupa el cosido mientras corre (base de puntos, imágenes intermedias, ortomosaico y su COG):
# ~20 GB para 1.690 disparos multiespectrales. En RGB depende del preset: medido en 150 fotos de la
# Mavic 3M, la base de puntos usa 1,65 MB por foto con "rápido" y 3,5 MB con "calidad", y el mosaico
# sin comprimir de "calidad" es más del doble de grande. Son estimaciones con margen.
BYTES_POR_DISPARO = {("rgb", "rapido"): 4_000_000, ("rgb", "calidad"): 8_000_000, ("ms", "rapido"): 12_000_000, ("ms", "calidad"): 12_000_000}
# Con menos de esta parte de lo estimado no se deja procesar: el cosido se quedaría sin lugar a mitad de camino.
BLOQUEO_SI_LIBRE_MENOR = 0.7
SEGUNDOS_POR_DISPARO = {"ms": 1.2, "rgb": 1.2}  # lo medido en la Yoga de desarrollo, sin historial propio


def _leer_historial() -> list[dict]:
    try:
        datos = json.loads((carpeta_datos() / HISTORIAL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return datos if isinstance(datos, list) else []


def anotar_duracion(sensor: str, fotos: int, segundos: int) -> None:
    """Lo que tardó un cosido, para estimar los próximos en esta computadora."""
    if not (fotos and segundos):
        return
    historial = (_leer_historial() + [{"sensor": sensor, "fotos": fotos, "segundos": segundos}])[-MAX_HISTORIAL:]
    (carpeta_datos() / HISTORIAL).write_text(json.dumps(historial), encoding="utf-8")


def estimar_segundos(sensor: str, disparos: int) -> tuple[int, bool]:
    """(segundos, propio): con el historial de esta computadora si lo hay, si no con el de referencia."""
    propios = [h["segundos"] / h["fotos"] for h in _leer_historial() if h.get("sensor") == sensor and h.get("fotos")]
    por_disparo = statistics.median(propios[-5:]) if propios else SEGUNDOS_POR_DISPARO.get(sensor, 1.2)
    return int(por_disparo * disparos), bool(propios)


def _ya_procesado(project_id: str | None, carpeta: Path, sensor: str) -> bool:
    if not project_id:
        return False
    db = SessionLocal()
    try:
        return (
            db.query(PhotogrammetryJob)
            .filter(
                PhotogrammetryJob.project_id == project_id,
                PhotogrammetryJob.status == "completed",
                PhotogrammetryJob.sensor == sensor,
                PhotogrammetryJob.images_dir == str(carpeta),
            )
            .first()
            is not None
        )
    finally:
        db.close()


def revisar(nombre_vuelo: str, sensor: str, project_id: str | None = None, preset: str = "rapido") -> dict:
    """{'disparos', 'avisos': [(nivel, texto)], 'estimado_s', 'estimado_propio', 'necesario', 'libre', 'bloqueado'}"""
    backend.iniciar()
    carpeta = resolve_flight(nombre_vuelo)
    avisos: list[tuple[str, str]] = []
    fotos = list_images(carpeta, sensor) if carpeta.is_dir() else []
    nombres = [str(f.relative_to(carpeta)) for f in fotos]
    disparos = len(fotos)
    if sensor == "ms":
        bases = {m.group("base") for n in nombres if (m := multiespectral.NOMBRE_RE.match(Path(n).name))}
        completos = len(multiespectral.agrupar(nombres))
        disparos = completos
        if bases and completos < len(bases):
            avisos.append(("aviso", f"{len(bases) - completos} disparos no tienen las 4 bandas y se omiten."))
    if disparos < 3:
        avisos.append(("bloqueo", "Hacen falta al menos 3 fotos con GPS en este vuelo."))
    else:
        muestra = [nombres[i] for i in sorted({0, len(nombres) // 2, len(nombres) - 1})]
        if not motor.leer_posiciones(carpeta, muestra):
            avisos.append(("bloqueo", "Las fotos no traen GPS ni hay un archivo .MRK del dron: no se puede ubicar el mapa."))
    mrk = list(carpeta.rglob("*.MRK")) if carpeta.is_dir() else []
    if len(mrk) > 1:
        avisos.append(("info", f"Hay {len(mrk)} vuelos juntos (uno por batería): se cosen juntos, ubicando cada foto por su GPS."))
    if _ya_procesado(project_id, carpeta, sensor):
        avisos.append(("info", "Este vuelo ya se procesó en este proyecto con estas fotos: el mosaico nuevo reemplaza al anterior."))
    necesario = disparos * BYTES_POR_DISPARO.get((sensor, preset), 8_000_000)
    libre = shutil.disk_usage(settings.data_dir).free
    if disparos >= 3 and libre < necesario * BLOQUEO_SI_LIBRE_MENOR:
        salida = "Liberá espacio en el disco o borrá del Depósito las carpetas ya procesadas"
        if sensor == "rgb" and preset == "calidad":
            salida += ", o elegí el preset Rápido, que usa la mitad"
        avisos.append(("bloqueo", f"No alcanza el lugar: el cosido usa unos {necesario / 1e9:.0f} GB mientras corre y quedan {libre / 1e9:.1f} GB libres. {salida}."))
    elif disparos >= 3 and libre < necesario:
        avisos.append(("aviso", f"Puede faltar lugar: el cosido usa unos {necesario / 1e9:.0f} GB mientras corre y quedan {libre / 1e9:.0f} GB libres."))
    segundos, propio = estimar_segundos(sensor, disparos)
    return {
        "disparos": disparos,
        "avisos": avisos,
        "estimado_s": segundos if disparos >= 3 else None,
        "estimado_propio": propio,
        "necesario": necesario,
        "libre": libre,
        "bloqueado": any(nivel == "bloqueo" for nivel, _t in avisos),
    }
