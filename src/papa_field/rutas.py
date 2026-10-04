"""Carpeta local de Papa Field. Tiene la misma forma que `data/` de la web."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def carpeta_datos() -> Path:
    """projects/, incoming/ (Depósito) y reports/, como en la web."""
    override = os.environ.get("PAPA_FIELD_HOME")
    if override:
        base = Path(override)
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Papa Field"
    else:
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            raise RuntimeError("No se encontró la carpeta local del usuario.")
        base = Path(local) / "Papa Field"
    base.mkdir(parents=True, exist_ok=True)
    return base


def abrir(ruta: Path) -> None:
    """Abre una carpeta o un archivo con el programa del sistema (Explorador, Finder)."""
    if sys.platform == "win32":
        os.startfile(ruta)  # noqa: S606
    else:
        import subprocess

        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(ruta)])  # noqa: S603


def ruta_icono() -> Path | None:
    if getattr(sys, "frozen", False):
        candidato = Path(sys.executable).resolve().parent / "papa-field.ico"
    else:
        candidato = Path(__file__).resolve().parents[2] / "instalador" / "papa-field.ico"
    if candidato.is_file():
        return candidato
    return None
