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


def raiz_instalada() -> Path | None:
    """La carpeta de la app instalada en Windows: el Python oficial (firmado) en python\\, el código
    en src\\ y web\\backend\\, y web_commit.txt. None en la copia de desarrollo y en la app de Mac.

    Windows se instala así y no como .exe de PyInstaller: el Control inteligente de aplicaciones
    bloquea cada .exe nuevo sin firma, y pythonw.exe viene firmado por la Python Software Foundation."""
    raiz = Path(__file__).resolve().parents[2]
    python = raiz / "python"
    if (raiz / "web_commit.txt").is_file() and python.is_dir() and Path(sys.prefix).resolve() == python.resolve():
        return raiz
    return None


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
