"""Surco, el motor de cosido de Papa Field, corriendo en un proceso aparte.

La ventana no se traba y el cosido sigue aunque se cierre el proyecto. El proceso escribe su
avance en <trabajo>/estado.json y el resultado en <trabajo>/fin.json; la ventana los lee.
El motor en sí está en surco/motor.py.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

PEDIDO = "pedido.json"
ESTADO = "estado.json"
FIN = "fin.json"
REGISTRO = "surco.log"
PROCESO = "proceso.json"

STILL_ACTIVE = 259

# Con el disco lleno la base de puntos se rompe y ni siquiera se puede escribir fin.json:
# Surco se corta solo cuando quedan menos de esto, mientras todavía puede avisar por qué.
MIN_LIBRE = 1_500_000_000
SIN_LUGAR = ("No space left on device", "disk is full")
MENSAJE_SIN_LUGAR = "Se llenó el disco: no quedó lugar para seguir. Liberá espacio (el cosido necesita varios GB libres) y volvé a procesar el vuelo."


def disponible() -> str | None:
    """None si Surco puede correr acá; si no, por qué."""
    try:
        import cv2  # noqa: F401
        import pycolmap  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - una DLL bloqueada también cae acá
        return f"Faltan las librerías del motor ({exc})"
    return None


def _escribir(ruta: Path, datos: dict) -> None:
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    temporal.replace(ruta)


def _leer(ruta: Path) -> dict | None:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def comando(trabajo: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--surco", str(trabajo)]
    return [sys.executable, "-m", "papa_field.surco", str(trabajo)]


def lanzar(trabajo: Path, fotos: Path, nombres: list[str], salida: Path, preset: str, sensor: str = "rgb") -> dict:
    """Prepara el pedido y arranca el proceso. Intenta que quede fuera del "job" de Windows de
    la app, así sigue aunque la app se cierre (si Windows no lo permite, se corta al cerrar)."""
    trabajo.mkdir(parents=True, exist_ok=True)
    for nombre in (ESTADO, FIN, PROCESO):
        (trabajo / nombre).unlink(missing_ok=True)
    _escribir(trabajo / PEDIDO, {"fotos": str(fotos), "nombres": nombres, "salida": str(salida), "preset": preset, "sensor": sensor})
    _escribir(trabajo / ESTADO, {"porcentaje": 0, "texto": "Arrancando Surco…", "hora": time.time()})
    entorno = dict(os.environ)
    if not getattr(sys, "frozen", False):
        fuente = str(Path(__file__).resolve().parents[2])
        entorno["PYTHONPATH"] = fuente + os.pathsep + entorno.get("PYTHONPATH", "")
    registro = (trabajo / REGISTRO).open("w", encoding="utf-8")
    base = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    aparte = False
    try:
        proceso = subprocess.Popen(
            comando(trabajo), stdout=registro, stderr=subprocess.STDOUT, env=entorno,
            creationflags=base | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), close_fds=True,
            start_new_session=sys.platform != "win32",  # en Mac sigue aunque se cierre la app
        )
        aparte = True
    except OSError:
        proceso = subprocess.Popen(
            comando(trabajo), stdout=registro, stderr=subprocess.STDOUT, env=entorno, creationflags=base, close_fds=True,
        )
    finally:
        registro.close()
    datos = {"pid": proceso.pid, "aparte": aparte, "inicio": time.time()}
    _escribir(trabajo / PROCESO, datos)
    return datos


def _vivo(pid: int) -> bool:
    if sys.platform != "win32":
        # Si es hijo de este proceso y ya terminó, queda "zombi" hasta que alguien lo recoja y
        # os.kill(pid, 0) lo seguiría dando por vivo: se lo recoge acá.
        try:
            terminado, _ = os.waitpid(pid, os.WNOHANG)
            if terminado == pid:
                return False
        except ChildProcessError:
            pass  # no es hijo (lo lanzó otra sesión de la app): alcanza con kill(pid, 0)
        except OSError:
            return False
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes

    kernel = ctypes.windll.kernel32
    manija = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not manija:
        return False
    try:
        codigo = ctypes.c_ulong(0)
        kernel.GetExitCodeProcess(manija, ctypes.byref(codigo))
        return codigo.value == STILL_ACTIVE
    finally:
        kernel.CloseHandle(manija)


def consultar(trabajo: Path) -> dict:
    """{'porcentaje', 'texto'} mientras corre; con 'fin' ({'codigo', 'mensaje' o 'resumen'}) al terminar."""
    estado = _leer(trabajo / ESTADO) or {"porcentaje": 0, "texto": "Arrancando Surco…"}
    if estado.get("porcentaje") == 2:
        # La búsqueda de puntos (COLMAP) no avisa avance, pero escribe "Processed file [n/N]".
        foto = _ultima_foto_procesada(trabajo / REGISTRO)
        if foto:
            hechas, total = foto
            estado["porcentaje"] = 2 + round(33 * hechas / max(1, total))
            estado["texto"] = f"Buscando puntos: foto {hechas} de {total}…"
    fin = _leer(trabajo / FIN)
    if fin is None:
        proceso = _leer(trabajo / PROCESO)
        if proceso and not _vivo(int(proceso["pid"])):
            time.sleep(0.5)  # pudo haber escrito fin.json justo ahora
            fin = _leer(trabajo / FIN) or {
                "codigo": 3,
                "mensaje": _causa_en_el_registro(trabajo / REGISTRO) or "Surco se cerró sin terminar (¿se cerró la app?). Volvé a procesar el vuelo.",
            }
    if fin is not None:
        estado["fin"] = fin
    estado["aparte"] = bool((_leer(trabajo / PROCESO) or {}).get("aparte"))
    return estado


def _causa_en_el_registro(registro: Path) -> str | None:
    """Si Surco murió sin dejar fin.json, el final de su registro puede decir por qué (disco lleno)."""
    try:
        with registro.open("rb") as archivo:
            archivo.seek(0, 2)
            archivo.seek(max(0, archivo.tell() - 30_000))
            cola = archivo.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    return MENSAJE_SIN_LUGAR if any(texto in cola for texto in SIN_LUGAR) else None


def _es_disco_lleno(exc: BaseException) -> bool:
    return getattr(exc, "errno", None) == errno.ENOSPC or any(texto in str(exc) for texto in SIN_LUGAR)


def _vigilar_disco(trabajo: Path, cada: float = 5.0) -> None:
    """Hilo que corta el cosido con un mensaje claro si el disco se está llenando."""

    def mirar() -> None:
        while True:
            time.sleep(cada)
            try:
                libre = shutil.disk_usage(trabajo).free
            except OSError:
                continue
            if libre < MIN_LIBRE:
                try:
                    _escribir(trabajo / FIN, {"codigo": 1, "mensaje": f"{MENSAJE_SIN_LUGAR} (quedaban {libre / 1e9:.1f} GB)"})
                finally:
                    os._exit(1)
                return

    threading.Thread(target=mirar, daemon=True, name="vigilante-disco").start()


def _ultima_foto_procesada(registro: Path) -> tuple[int, int] | None:
    import re

    try:
        with registro.open("rb") as archivo:
            archivo.seek(0, 2)
            archivo.seek(max(0, archivo.tell() - 8000))
            cola = archivo.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    hallados = re.findall(r"Processed file \[(\d+)/(\d+)\]", cola)
    return (int(hallados[-1][0]), int(hallados[-1][1])) if hallados else None


def cancelar(trabajo: Path) -> None:
    proceso = _leer(trabajo / PROCESO)
    if proceso:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proceso["pid"]), "/T", "/F"],
                capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
            )
        else:
            try:
                os.kill(int(proceso["pid"]), 9)
            except OSError:
                pass
    _escribir(trabajo / FIN, {"codigo": -2, "mensaje": "Cosido cancelado"})


def ejecutar(trabajo: Path) -> int:
    """Lo que corre en el proceso aparte."""
    from papa_field.rutas import carpeta_datos
    from papa_field.surco import motor

    pedido = _leer(trabajo / PEDIDO)
    if not pedido:
        _escribir(trabajo / FIN, {"codigo": 2, "mensaje": "Falta el pedido del cosido."})
        return 2
    motor.CALIBRACIONES = carpeta_datos() / "surco" / "calibraciones.json"
    _vigilar_disco(trabajo)

    def avisar(porcentaje: int, texto: str) -> None:
        _escribir(trabajo / ESTADO, {"porcentaje": porcentaje, "texto": texto, "hora": time.time()})

    if pedido.get("sensor") == "ms":
        from papa_field.surco import multiespectral

        coser = multiespectral.coser
    else:
        coser = motor.coser
    try:
        resumen = coser(
            Path(pedido["fotos"]), pedido["nombres"], Path(pedido["salida"]), trabajo / "trabajo",
            preset=pedido.get("preset", "rapido"), avisar=avisar,
        )
    except motor.ErrorSurco as exc:
        _escribir(trabajo / FIN, {"codigo": 1, "mensaje": str(exc)})
        return 1
    except MemoryError:
        _escribir(trabajo / FIN, {"codigo": 2, "mensaje": "Surco se quedó sin memoria. Cerrá otras apps o usá el preset Rápido."})
        return 2
    except Exception as exc:  # noqa: BLE001 - queda en el registro y se muestra
        traceback.print_exc()
        _escribir(trabajo / FIN, {"codigo": 2, "mensaje": MENSAJE_SIN_LUGAR if _es_disco_lleno(exc) else f"Falló Surco: {exc}"[:600]})
        return 2
    _escribir(trabajo / FIN, {"codigo": 0, "resumen": resumen})
    return 0
