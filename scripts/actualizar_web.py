"""Lleva la desktop al último commit de la web (submódulo web/).

La desktop usa el backend de la web tal cual: actualizar es mover el submódulo. Lo que hay que
mirar a mano es la interfaz (frontend y casos de uso), porque la ventana de la desktop es propia.

    python scripts/actualizar_web.py             # qué cambió entre el commit fijado y origin/main
    python scripts/actualizar_web.py --aplicar   # lo trae, instala dependencias y corre los tests
    python scripts/actualizar_web.py --sha abc   # a un commit puntual
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
WEB = RAIZ / "web"
PYTHON = sys.executable

# Qué mirar en cada grupo de archivos de la web.
GRUPOS = (
    ("Interfaz a portar a la ventana", ("frontend/components/", "frontend/lib/", "frontend/app/")),
    ("Casos de uso", ("docs/casos-de-uso/",)),
    ("Esquema (Alembic, lo aplica init_db)", ("backend/app/migrations/",)),
    ("API y servicios (llegan solos)", ("backend/app/",)),
    ("Dependencias", ("backend/requirements",)),
)


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(WEB), *args], check=True, capture_output=True, text=True).stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sha", default="origin/main")
    parser.add_argument("--aplicar", action="store_true")
    args = parser.parse_args()

    git("fetch", "-q", "origin")
    actual = git("rev-parse", "HEAD")
    destino = git("rev-parse", args.sha)
    print(f"Fijado: {actual[:10]}  ·  {args.sha}: {destino[:10]}")
    if actual == destino:
        print("La desktop ya usa ese commit de la web.")
        return 0
    print("\nCommits nuevos:")
    print(git("log", "--oneline", f"{actual}..{destino}"))
    archivos = git("diff", "--name-only", actual, destino).splitlines()
    for titulo, prefijos in GRUPOS:
        del_grupo = [a for a in archivos if a.startswith(prefijos)]
        if del_grupo:
            print(f"\n{titulo}:")
            for archivo in del_grupo:
                print(f"  {archivo}")
            archivos = [a for a in archivos if a not in del_grupo]
    if not args.aplicar:
        print("\nPara traerlo: python scripts/actualizar_web.py --aplicar")
        return 0

    git("checkout", "-q", destino)
    print(f"\nSubmódulo en {destino[:10]}.")
    subprocess.run([PYTHON, "-m", "pip", "install", "-q", "-r", str(WEB / "backend" / "requirements.txt")], check=True)
    datos = Path(tempfile.mkdtemp(prefix="papa-web-tests-")).as_posix()
    entorno = dict(os.environ, DATA_DIR=datos, DATABASE_URL=f"sqlite:///{datos}/papa.db", BACKUP_KEEP="0", BACKUP_DIR=f"{datos}/backups")
    print("\nTests de la web en este entorno:")
    web = subprocess.run([PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "ignore", "tests"], cwd=WEB, env=entorno)
    print("\nTests de la desktop:")
    desktop = subprocess.run([PYTHON, "-m", "pytest", "-q", "tests"], cwd=RAIZ)
    if web.returncode or desktop.returncode:
        print("\nHay tests que fallan: revisar antes de usar o construir.")
        return 1
    print("\nListo. Falta portar a la ventana lo que muestra 'Interfaz a portar' y anotarlo en PARIDAD.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
