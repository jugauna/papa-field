"""Cosido local con Surco, el motor propio: RGB y multiespectral, sin WSL. El camino de
OpenDroneMap en Ubuntu (WSL2) queda en este archivo pero ya no se usa desde la ventana.

Lo propio de la desktop es dónde corre el cosido: acá, sin NodeODM. Todo lo demás es la web:
las opciones de cada preset (services/odm.job_options), el trabajo en la tabla odm_jobs
(PhotogrammetryJob, con images_dir para la fecha y el GPS del vuelo) y la ingesta del
resultado como en services/odm_worker.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from papa_field import api, backend, surco

backend.preparar()

from app.core.db import SessionLocal  # noqa: E402
from app.models import PhotogrammetryJob  # noqa: E402
from app.services.cog import project_dir, to_cog  # noqa: E402
from app.services.deposito import resolve_flight  # noqa: E402
from app.services.layers import KIND_FILES, upsert_layer  # noqa: E402
from app.services.multispectral import normalize_multispectral  # noqa: E402
from app.services.odm import SENSOR_LABELS, downscale_jpegs, job_options, list_images  # noqa: E402

DISTRO = "Ubuntu-24.04"
TOPE_RAM = "20G"
FIN = "fin.txt"
MOTOR = "wsl-local"  # odm_uuid de los trabajos de ODM en WSL
SURCO = "surco"  # odm_uuid de los trabajos de Surco
# El ODM de línea de comandos no tiene resize-to. La web achica las fotos antes de subirlas
# (downscale_jpegs) y la desktop hace lo mismo con la copia.
SIN_FLAG = {"resize-to"}
PRESETS = (
    ("rapido", "Rápido (sin DSM, fotos a 2048)"),
    ("notebook", "Notebook (con DSM, 5 cm)"),
    ("calidad", "Calidad (más lento)"),
)
SENSORES = (("rgb", "RGB (cámara común)"), ("ms", "Multiespectral (bandas G, R, RE, NIR)"))
PRESETS_SURCO = (
    ("rapido", "Rápido"),
    ("calidad", "Calidad (más lento, más detalle)"),
)


def flags(preset: str, sensor: str) -> list[str]:
    """Las opciones del preset de la web, como argumentos de `odm`."""
    salida = []
    for opcion in job_options(preset, sensor):
        nombre = str(opcion["name"])
        if nombre in SIN_FLAG:
            continue
        valor = opcion["value"]
        if valor is True:
            salida.append(f"--{nombre}")
        elif valor is False or valor is None:
            continue
        else:
            salida.extend([f"--{nombre}", str(valor)])
    return salida


def ruta_wsl(ruta: Path) -> str:
    texto = str(ruta.resolve())
    if len(texto) >= 2 and texto[1] == ":":
        return "/mnt/" + texto[0].lower() + texto[2:].replace("\\", "/")
    return texto.replace("\\", "/")


def motor_listo() -> bool:
    prueba = 'test -x "$HOME/.pixi/bin/pixi" && test -d "$HOME/ODM/SuperBuild/install"'
    resultado = subprocess.run(
        ["wsl", "-d", DISTRO, "--exec", "bash", "-lc", prueba],
        check=False,
        capture_output=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return resultado.returncode == 0


def _carpeta(project_id: str, sensor: str) -> Path:
    from app.core.config import settings

    return project_dir(settings.data_dir, project_id) / ("odm_ms" if sensor == "ms" else "odm")


def _carpeta_surco(project_id: str) -> Path:
    from app.core.config import settings

    return project_dir(settings.data_dir, project_id) / "surco"


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _ultimo(db, project_id: str) -> PhotogrammetryJob | None:
    return (
        db.query(PhotogrammetryJob)
        .filter(PhotogrammetryJob.project_id == project_id, PhotogrammetryJob.odm_uuid.in_((MOTOR, SURCO)))
        .order_by(PhotogrammetryJob.created_at.desc())
        .first()
    )


def estado(project_id: str) -> dict:
    """El último trabajo local del proyecto, con exit_code si ODM ya terminó."""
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
    if datos["status"] == "running" and datos["motor"] == SURCO:
        consulta = surco.consultar(_carpeta_surco(project_id))
        datos["progress"] = consulta.get("porcentaje", 0)
        datos["message"] = f"Surco: {consulta.get('texto', '')} ({consulta.get('porcentaje', 0)} %)"
        datos["aparte"] = consulta.get("aparte", False)
        if "fin" in consulta:
            datos["fin"] = consulta["fin"]
            datos["exit_code"] = int(consulta["fin"].get("codigo", 2))
    elif datos["status"] == "running":
        fin = _carpeta(project_id, datos["sensor"]) / FIN
        if fin.is_file():
            texto = fin.read_text(encoding="utf-8", errors="replace").strip()
            datos["exit_code"] = int(texto) if texto.lstrip("-").isdigit() else -1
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
    """Copia las fotos, escribe el script y lanza ODM. El trabajo queda en odm_jobs."""
    backend.iniciar()
    actual = estado(project_id)
    if actual.get("status") == "running" and "exit_code" not in actual:
        raise api.ErrorUsuario("Ya se está armando un mapa en este proyecto.")
    carpeta_vuelo = resolve_flight(vuelo)
    fotos = list_images(carpeta_vuelo, sensor)
    if len(fotos) < 3:
        raise api.ErrorUsuario("Hacen falta al menos 3 fotos con GPS")
    if sensor in ("rgb", "ms"):
        return _empezar_surco(project_id, carpeta_vuelo, fotos, preset, sensor)
    carpeta = _carpeta(project_id, sensor)
    imagenes = carpeta / "images"
    if imagenes.exists():
        shutil.rmtree(imagenes)
    imagenes.mkdir(parents=True)
    (carpeta / FIN).unlink(missing_ok=True)
    achicar = preset == "rapido" and sensor == "rgb"
    for foto in fotos:
        _copiar(foto, imagenes / foto.name, enlazar=not achicar)
    if achicar:
        downscale_jpegs(list_images(imagenes, sensor), 2048)
    script = _escribir_script(carpeta, flags(preset, sensor))
    with (carpeta / "cosido.log").open("w", encoding="utf-8", newline="\n") as salida:
        subprocess.Popen(
            ["wsl", "-d", DISTRO, "--exec", "bash", ruta_wsl(script)],
            stdout=salida,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    db = SessionLocal()
    try:
        job = PhotogrammetryJob(
            project_id=project_id,
            odm_uuid=MOTOR,
            status="running",
            progress=5,
            message=f"Armando el mapa con {len(fotos)} fotos {SENSOR_LABELS[sensor]}.",
            preset=preset,
            sensor=sensor,
            image_count=len(fotos),
            images_dir=str(carpeta_vuelo),
        )
        db.add(job)
        db.commit()
    finally:
        db.close()
    return estado(project_id)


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
    """Corta el cosido con Surco (el de OpenDroneMap en WSL no se corta desde acá)."""
    datos = estado(project_id)
    if datos.get("status") != "running":
        return datos
    if datos.get("motor") != SURCO:
        raise api.ErrorUsuario("Solo se puede cancelar un cosido con Surco.")
    surco.cancelar(_carpeta_surco(project_id))
    _actualizar(datos["id"], status="canceled", message="Cosido cancelado")
    return estado(project_id)


def _copiar(origen: Path, destino: Path, enlazar: bool) -> None:
    """Enlace duro si se puede (no ocupa disco). Si hay que achicar la foto, copia real."""
    if enlazar:
        try:
            os.link(origen, destino)
            return
        except OSError:
            pass
    shutil.copy2(origen, destino)


def _escribir_script(carpeta: Path, argumentos: list[str]) -> Path:
    padre = _comillar(ruta_wsl(carpeta.parent))
    nombre = _comillar(carpeta.name)
    linea = " ".join(_comillar(pieza) for pieza in argumentos)
    fin = _comillar(ruta_wsl(carpeta) + "/" + FIN)
    script = carpeta / "correr.sh"
    script.write_text(
        "\n".join(
            [
                "#!/bin/bash",
                'export PATH="$HOME/.pixi/bin:$PATH"',
                'cd "$HOME/ODM" || { echo 127 > ' + fin + "; exit 127; }",
                "if command -v systemd-run >/dev/null 2>&1 && [ -d /run/systemd/system ]; then",
                f"  systemd-run --scope -p MemoryMax={TOPE_RAM} -p MemorySwapMax=4G -- \\",
                f"    pixi run odm -- --project-path {padre} {nombre} {linea}",
                "else",
                f"  pixi run odm -- --project-path {padre} {nombre} {linea}",
                "fi",
                "codigo=$?",
                f"echo $codigo > {fin}",
                "exit $codigo",
                "",
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    return script


def registro(project_id: str, caracteres: int = 4000) -> str:
    datos = estado(project_id)
    if datos.get("motor") == SURCO:
        ruta = _carpeta_surco(project_id) / surco.REGISTRO
    else:
        ruta = _carpeta(project_id, datos.get("sensor", "rgb")) / "cosido.log"
    if not ruta.is_file():
        return ""
    return ruta.read_text(encoding="utf-8", errors="replace")[-caracteres:]


def explicar_falla(texto: str, codigo: int) -> str:
    """Como explain_failure de la web, leyendo el registro local."""
    interesantes = [
        linea.replace("[ERROR]", "").strip()
        for linea in texto.splitlines()
        if any(marca in linea for marca in ("[ERROR]", "Killed", "out of memory", "OOM", "No space"))
    ]
    if not interesantes:
        return f"No se pudo armar el mapa (error {codigo})."
    ultimo = interesantes[-1]
    if any("Killed" in linea for linea in interesantes[-8:]) or codigo == 137:
        return (
            f"ODM se quedó sin RAM (el sistema mató el proceso). {ultimo} "
            "Usá el preset Rápido o Notebook (fast-orthophoto) y no abras otras apps."
        )[:700]
    return ultimo[:700]


def revisar(project_id: str) -> dict:
    """Si ODM terminó, ingiere el resultado. Se puede llamar cuantas veces haga falta."""
    datos = estado(project_id)
    if datos.get("status") != "running" or "exit_code" not in datos:
        return datos
    codigo = datos["exit_code"]
    if datos.get("motor") == SURCO:
        return _revisar_surco(project_id, datos, codigo)
    if codigo != 0:
        _actualizar(datos["id"], status="failed", message=explicar_falla(registro(project_id, 20000), codigo))
        return estado(project_id)
    _actualizar(datos["id"], status="ingesting", progress=95, message="Convirtiendo el resultado a COG…")
    try:
        mensaje = _ingerir(project_id, datos)
    except Exception as exc:  # noqa: BLE001 - se muestra al usuario
        _actualizar(datos["id"], status="failed", message=f"Ortomosaico listo en ODM pero falló la ingesta: {exc}"[:700])
        return estado(project_id)
    _actualizar(datos["id"], status="completed", progress=100, message=mensaje)
    return estado(project_id)


def _revisar_surco(project_id: str, datos: dict, codigo: int) -> dict:
    fin = datos.get("fin") or {}
    if codigo == -2:
        _actualizar(datos["id"], status="canceled", message="Cosido cancelado")
        return estado(project_id)
    if codigo != 0:
        _actualizar(datos["id"], status="failed", message=(fin.get("mensaje") or f"Surco terminó con error {codigo}")[:700])
        return estado(project_id)
    _actualizar(datos["id"], status="ingesting", progress=99, message="Guardando el ortomosaico en el proyecto…")
    try:
        mensaje = _ingerir_surco(project_id, datos, fin.get("resumen") or {})
    except Exception as exc:  # noqa: BLE001 - se muestra al usuario
        _actualizar(datos["id"], status="failed", message=f"Surco armó el ortomosaico pero falló al guardarlo: {exc}"[:700])
        return estado(project_id)
    _actualizar(datos["id"], status="completed", progress=100, message=mensaje)
    return estado(project_id)


def _ingerir_surco(project_id: str, datos: dict, resumen: dict) -> str:
    """Como la rama RGB de _ingerir: COG, capa del proyecto y fecha y clima del vuelo."""
    from app.core.config import settings
    from app.services.flight import apply_flight_meta

    carpeta = project_dir(settings.data_dir, project_id)
    trabajo = _carpeta_surco(project_id)
    orto = trabajo / "orto.tif"
    if not orto.is_file():
        raise RuntimeError("Surco no dejó el ortomosaico")
    multiespectral = datos.get("sensor") == "ms"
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
    minutos = max(1, round(resumen.get("segundos", 0) / 60))
    detalle = f" a {resumen['resolucion_cm']} cm" if resumen.get("resolucion_cm") else ""
    if multiespectral:
        return f"Multiespectral listo con Surco (G, R, RE, NIR){detalle}, en {minutos} min"
    return f"Ortomosaico listo con Surco{detalle}, en {minutos} min"


def _ingerir(project_id: str, datos: dict) -> str:
    """services/odm_worker.py: _ingest_multispectral y la rama RGB de _run."""
    from app.core.config import settings
    from app.services.flight import apply_flight_meta

    sensor = datos.get("sensor", "rgb")
    carpeta = project_dir(settings.data_dir, project_id)
    odm = _carpeta(project_id, sensor)
    orto = odm / "odm_orthophoto" / "odm_orthophoto.tif"
    if not orto.is_file():
        raise RuntimeError("ODM no dejó el ortomosaico")
    db = SessionLocal()
    try:
        if sensor == "ms":
            ordenado = normalize_multispectral(orto, carpeta / "multispectral_raw.tif")
            try:
                cog = to_cog(ordenado, carpeta / KIND_FILES["multispectral"])
            finally:
                ordenado.unlink(missing_ok=True)
            upsert_layer(db, project_id, "multispectral", cog, "odm_orthophoto_ms.tif")
            db.commit()
            return "Multiespectral listo (G, R, RE, NIR)"
        cog = to_cog(orto, carpeta / KIND_FILES["orthomosaic"])
        upsert_layer(db, project_id, "orthomosaic", cog, "odm_orthophoto.tif")
        dsm = odm / "odm_dem" / "dsm.tif"
        con_dsm = False
        if dsm.is_file():
            try:
                upsert_layer(db, project_id, "dsm", to_cog(dsm, carpeta / KIND_FILES["dsm"]), "odm_dsm.tif")
                con_dsm = True
            except Exception:  # noqa: BLE001 - la web también sigue sin DSM
                con_dsm = False
        try:
            apply_flight_meta(db, project_id, Path(datos["images_dir"]) if datos.get("images_dir") else None)
        except Exception:  # noqa: BLE001 - como la web: sin metadatos, el mosaico queda igual
            pass
        db.commit()
        return "Ortomosaico y DSM listos" if con_dsm else "Ortomosaico listo"
    finally:
        db.close()


def _comillar(pieza: str) -> str:
    return "'" + pieza.replace("'", "'\\''") + "'"
