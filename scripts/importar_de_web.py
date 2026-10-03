"""Trae proyectos de la web a la desktop: las filas de la base y los rásters.

La base de la web nunca se abre en vivo. Se usa una copia: la diaria de P:\\backups (--servidor)
o el archivo que se indique, copiado antes con la API de backup de SQLite. Las tablas son las
mismas en los dos lados (las migraciones de Alembic de la web), así que las filas se copian
tal cual, con el mismo id.

    python scripts/importar_de_web.py --servidor --listar
    python scripts/importar_de_web.py "2 RUTA" --servidor
    python scripts/importar_de_web.py "2 RUTA" --base copia.db --rasters P:\\proyectos
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from papa_field import backend  # noqa: E402

SERVIDOR = Path("P:/")
# Filas de un proyecto, en orden para respetar las claves foráneas.
TABLAS = (
    ("fields", "id IN (SELECT field_id FROM origen.projects WHERE id = :id)"),
    ("projects", "id = :id"),
    ("layers", "project_id = :id"),
    ("zones", "project_id = :id"),
    ("odm_jobs", "project_id = :id"),
)


def copia_segura(archivo: Path) -> Path:
    """Copia de la base con la API de backup de SQLite: consistente aunque alguien la esté usando."""
    destino = Path(tempfile.mkdtemp(prefix="papa-web-")) / "papa.db"
    with sqlite3.connect(f"file:{archivo.as_posix()}?mode=ro", uri=True) as origen, sqlite3.connect(destino) as copia:
        origen.backup(copia)
    return destino


def _columnas(con: sqlite3.Connection, esquema: str, tabla: str) -> list[str]:
    return [fila[1] for fila in con.execute(f"PRAGMA {esquema}.table_info({tabla})")]


def importar(base: Path, rasters: Path, clave: str, reemplazar: bool) -> str:
    backend.iniciar()
    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.services.layers import KIND_FILES, adopt_shared_rasters, upsert_layer

    local = Path(settings.database_url.removeprefix("sqlite:///"))
    con = sqlite3.connect(local)
    try:
        con.execute("ATTACH DATABASE ? AS origen", (str(base),))
        fila = con.execute("SELECT id, name FROM origen.projects WHERE id = ? OR name = ?", (clave, clave)).fetchone()
        if fila is None:
            raise SystemExit(f"No hay un proyecto '{clave}' en esa base.")
        project_id, nombre = fila
        if con.execute("SELECT 1 FROM main.projects WHERE id = ?", (project_id,)).fetchone():
            if not reemplazar:
                raise SystemExit(f"'{nombre}' ya está en la desktop. Usá --reemplazar para traerlo de nuevo.")
            for tabla in ("zones", "layers", "odm_jobs", "tasks", "projects"):
                con.execute(f"DELETE FROM main.{tabla} WHERE {'id' if tabla == 'projects' else 'project_id'} = ?", (project_id,))
        for tabla, filtro in TABLAS:
            columnas = [c for c in _columnas(con, "main", tabla) if c in set(_columnas(con, "origen", tabla))]
            lista = ", ".join(columnas)
            con.execute(
                f"INSERT OR IGNORE INTO main.{tabla} ({lista}) SELECT {lista} FROM origen.{tabla} WHERE {filtro}",
                {"id": project_id},
            )
        con.commit()
    finally:
        con.close()

    destino = settings.projects_dir / project_id
    destino.mkdir(parents=True, exist_ok=True)
    origen = rasters / project_id
    for archivo in KIND_FILES.values():
        if (origen / archivo).is_file():
            print(f"  copiando {archivo} ({(origen / archivo).stat().st_size // 1_048_576} MB)")
            shutil.copy2(origen / archivo, destino / archivo)
    # Las rutas de las capas en la base son las del servidor: se vuelven a registrar con las locales.
    db = SessionLocal()
    try:
        adopt_shared_rasters(db, project_id, force=True)
        diferencia = destino / KIND_FILES["difference"]
        if diferencia.is_file():
            upsert_layer(db, project_id, "difference", diferencia, diferencia.name)
            db.commit()
    finally:
        db.close()
    return nombre


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("proyecto", nargs="?", help="Nombre o id del proyecto en la web")
    parser.add_argument("--base", type=Path, help="Archivo papa.db de la web (se copia antes de leerlo)")
    parser.add_argument("--rasters", type=Path, help="Carpeta con una subcarpeta por proyecto")
    parser.add_argument("--servidor", action="store_true", help="La copia más nueva de P:\\backups y los rásters de P:\\proyectos")
    parser.add_argument("--listar", action="store_true")
    parser.add_argument("--reemplazar", action="store_true")
    args = parser.parse_args()
    if args.servidor:
        copias = sorted((SERVIDOR / "backups").glob("papa-*.db"))
        if not copias:
            raise SystemExit("No hay copias de la base en P:\\backups.")
        args.base = args.base or copias[-1]
        args.rasters = args.rasters or SERVIDOR / "proyectos"
        print(f"Base del servidor: {args.base.name}")
    if not args.base or not args.rasters:
        raise SystemExit("Indicá --servidor, o --base y --rasters.")
    base = copia_segura(args.base)
    if args.listar or not args.proyecto:
        with sqlite3.connect(base) as con:
            for project_id, nombre in con.execute("SELECT id, name FROM projects ORDER BY updated_at DESC"):
                print(f"{project_id}  {nombre}")
        return 0
    nombre = importar(base, args.rasters, args.proyecto, args.reemplazar)
    print(f"Listo: {nombre}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
