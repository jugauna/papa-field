"""El backend de la web (submódulo web/, paquete `app`) corriendo dentro de la desktop.

La desktop no copia ni porta lógica: usa backend/app tal cual. Se configura por entorno
como en el servidor (DATA_DIR, DATABASE_URL) y el esquema lo maneja Alembic con init_db().
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

from papa_field.rutas import carpeta_datos

_LISTO = False
_BLOQUEO = threading.Lock()


def ruta_web() -> Path:
    """backend/ del submódulo. En el .exe, PyInstaller ya dejó el paquete `app` en el path."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[2] / "web" / "backend"


def _url_sqlite(carpeta: Path) -> str:
    return f"sqlite:///{(carpeta / 'papa.db').as_posix()}"


def preparar() -> None:
    """Antes de importar `app`: el entorno que lee Settings y el path del paquete."""
    datos = carpeta_datos()
    os.environ.setdefault("DATA_DIR", str(datos))
    os.environ.setdefault("DATABASE_URL", _url_sqlite(datos))
    # Fuera de data_dir, como en el servidor. La desktop no corre el backup diario.
    os.environ.setdefault("BACKUP_DIR", str(datos / "backups"))
    web = str(ruta_web())
    if web not in sys.path:
        sys.path.insert(0, web)


def iniciar() -> None:
    """Esquema con Alembic (init_db) y las tareas que quedaron cortadas, como el lifespan del backend."""
    global _LISTO
    with _BLOQUEO:
        if _LISTO:
            return
        preparar()
        from app.core.db import init_db
        from app.services.background import fail_interrupted_tasks

        _aplicar_configuracion()
        init_db()
        fail_interrupted_tasks()
        _LISTO = True


def usar_carpeta(carpeta: Path) -> None:
    """Apunta el backend a otra carpeta de datos (tests y herramientas). Rehace el engine y migra."""
    global _LISTO
    preparar()
    from sqlalchemy import create_engine

    from app.core import db
    from app.core.config import settings

    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    settings.data_dir = carpeta
    settings.database_url = _url_sqlite(carpeta)
    viejo = db.engine
    db.engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})
    db.SessionLocal.configure(bind=db.engine)
    viejo.dispose()
    with _BLOQUEO:
        _LISTO = False
    iniciar()


def _aplicar_configuracion() -> None:
    """Organización y contacto del informe salen de la Configuración de la desktop."""
    from app.core.config import settings

    from papa_field import configuracion

    datos = configuracion.leer()
    settings.report_org = datos.get("report_org") or "Papa Analytics"
    settings.report_contact = datos.get("report_contact") or ""


def actualizar_configuracion() -> None:
    preparar()
    _aplicar_configuracion()


preparar()
