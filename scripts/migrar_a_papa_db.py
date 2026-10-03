"""Una sola vez: pasa los proyectos del formato viejo de la desktop a papa.db.

Formato viejo: projects/<id>/proyecto.json + zonas.geojson (+ capas.json). Los COG ya están
donde los espera la web (projects/<id>/*_cog.tif), así que no se mueven.

Después de cargar cada proyecto compara el formato viejo con la base (campos, zonas con su
geometría y hectáreas, capas). No borra nada salvo que se pida --limpiar y todo coincida.

    python scripts/migrar_a_papa_db.py            # migra y compara
    python scripts/migrar_a_papa_db.py --limpiar  # además borra los .json viejos de lo que coincidió
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from papa_field import backend  # noqa: E402

VIEJOS = ("proyecto.json", "zonas.geojson", "capas.json")
CAMPOS = (
    "name",
    "notes",
    "flight_lat",
    "flight_lon",
    "weather_json",
    "weather_sky",
    "buffer_m",
    "canopy_pct",
    "canopy_kind",
    "desiccation_json",
    "dose_product",
    "dose_unit",
    "dose_price",
)


def _fecha(texto) -> datetime | None:
    if not texto:
        return None
    valor = datetime.fromisoformat(str(texto))
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


def _leer(carpeta: Path) -> tuple[dict, list[dict], dict]:
    proyecto = json.loads((carpeta / "proyecto.json").read_text(encoding="utf-8"))
    zonas = []
    if (carpeta / "zonas.geojson").is_file():
        zonas = json.loads((carpeta / "zonas.geojson").read_text(encoding="utf-8")).get("features") or []
    capas = {}
    if (carpeta / "capas.json").is_file():
        capas = json.loads((carpeta / "capas.json").read_text(encoding="utf-8"))
    return proyecto, zonas, capas


def migrar(db, carpeta: Path) -> str:
    from app.models import Project, Zone
    from app.services.layers import KIND_FILES, adopt_shared_rasters, upsert_layer
    from app.services.seguimiento import assign_field

    datos, features, capas = _leer(carpeta)
    if db.get(Project, datos["id"]) is not None:
        return "ya estaba en la base"
    project = Project(
        id=datos["id"],
        name=datos.get("name") or "Proyecto sin nombre",
        notes=datos.get("notes") or "",
        flight_started_at=_fecha(datos.get("flight_started_at")),
        flight_ended_at=_fecha(datos.get("flight_ended_at")),
        flight_lat=datos.get("flight_lat"),
        flight_lon=datos.get("flight_lon"),
        weather_json=datos.get("weather_json") or "",
        weather_sky=datos.get("weather_sky") or "",
        buffer_m=float(datos.get("buffer_m") or 0),
        canopy_pct=datos.get("canopy_pct"),
        canopy_kind=datos.get("canopy_kind") or "",
        desiccation_json=datos.get("desiccation_json") or "",
        # La caché de la curva cambió de forma en la web: se recalcula con "Actualizar curva".
        index_json="",
        dose_product=datos.get("dose_product") or "",
        dose_unit=datos.get("dose_unit") or "kg",
        dose_price=datos.get("dose_price"),
    )
    if datos.get("created_at"):
        project.created_at = _fecha(datos["created_at"])
    if datos.get("updated_at"):
        project.updated_at = _fecha(datos["updated_at"])
    db.add(project)
    db.flush()
    if datos.get("field_name"):
        assign_field(db, project, datos["field_name"])
    for feature in features:
        props = feature.get("properties") or {}
        zona = Zone(
            id=props["id"],
            project_id=project.id,
            name=props.get("name") or "ÁREA",
            role=props.get("role") or "annotation",
            class_key=props.get("class_key") or "",
            color=props.get("color") or "#f472b6",
            description=props.get("description") or "",
            geojson=json.dumps(feature["geometry"]),
            area_m2=float(props.get("area_m2") or 0),
            area_ha=float(props.get("area_ha") or 0),
            dose=props.get("dose"),
        )
        if props.get("created_at"):
            zona.created_at = _fecha(props["created_at"])
        db.add(zona)
    db.commit()
    adopt_shared_rasters(db, project.id, force=True)
    diferencia = carpeta / KIND_FILES["difference"]
    if diferencia.is_file():
        upsert_layer(db, project.id, "difference", diferencia, diferencia.name)
    for capa in project.layers:
        original = (capas.get(capa.kind) or {}).get("filename")
        if original:
            capa.filename = original
    db.commit()
    return "migrado"


def comparar(db, carpeta: Path) -> list[str]:
    """Diferencias entre el formato viejo y la base. Lista vacía: coinciden."""
    from app.models import Field, Project, Zone

    datos, features, _ = _leer(carpeta)
    project = db.get(Project, datos["id"])
    if project is None:
        return ["el proyecto no está en la base"]
    diferencias = []
    for campo in CAMPOS:
        viejo = datos.get(campo)
        nuevo = getattr(project, campo)
        if campo == "dose_unit":
            viejo = viejo or "kg"
        if viejo in (None, "") and nuevo not in (None, ""):
            # Lo completó el backend después (clima, centro del vuelo): no se perdió nada del formato viejo.
            continue
        if isinstance(viejo, (int, float)) and isinstance(nuevo, (int, float)):
            if not math.isclose(viejo, nuevo, rel_tol=1e-9, abs_tol=1e-9):
                diferencias.append(f"{campo}: {viejo} → {nuevo}")
        elif (viejo or None) != (nuevo or None):
            diferencias.append(f"{campo}: {viejo!r} → {nuevo!r}")
    for campo in ("flight_started_at", "flight_ended_at"):
        viejo, nuevo = _fecha(datos.get(campo)), project.__dict__.get(campo)
        if nuevo is not None and nuevo.tzinfo is None:
            nuevo = nuevo.replace(tzinfo=timezone.utc)
        if viejo is not None and viejo != nuevo:
            diferencias.append(f"{campo}: {viejo} → {nuevo}")
    lote = ""
    if project.field_id:
        campo = db.get(Field, project.field_id)
        lote = campo.name if campo else ""
    if (datos.get("field_name") or "") != lote:
        diferencias.append(f"lote: {datos.get('field_name')!r} → {lote!r}")

    zonas = {zona.id: zona for zona in db.query(Zone).filter(Zone.project_id == project.id)}
    if len(zonas) != len(features):
        diferencias.append(f"zonas: {len(features)} en el formato viejo, {len(zonas)} en la base")
    for feature in features:
        props = feature["properties"]
        zona = zonas.get(props["id"])
        if zona is None:
            diferencias.append(f"falta la zona {props.get('name')} ({props['id']})")
            continue
        for campo in ("name", "role", "class_key", "color", "description"):
            if (props.get(campo) or "") != (getattr(zona, campo) or ""):
                diferencias.append(f"zona {props.get('name')}: {campo} distinto")
        for campo in ("area_ha", "area_m2"):
            if not math.isclose(float(props.get(campo) or 0), zona.__dict__[campo], rel_tol=1e-9, abs_tol=1e-9):
                diferencias.append(f"zona {props.get('name')}: {campo} {props.get(campo)} → {zona.__dict__[campo]}")
        if (props.get("dose") is None) != (zona.dose is None) or (
            props.get("dose") is not None and not math.isclose(props["dose"], zona.dose)
        ):
            diferencias.append(f"zona {props.get('name')}: dosis {props.get('dose')} → {zona.dose}")
        if json.loads(zona.geojson) != feature["geometry"]:
            diferencias.append(f"zona {props.get('name')}: geometría distinta")

    from app.services.layers import KIND_FILES

    en_disco = {kind for kind, archivo in KIND_FILES.items() if (carpeta / archivo).is_file()}
    en_base = {capa.kind for capa in project.layers}
    if en_disco != en_base:
        diferencias.append(f"capas: en disco {sorted(en_disco)}, en la base {sorted(en_base)}")
    return diferencias


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limpiar", action="store_true", help="Borra los .json viejos de los proyectos que coinciden")
    args = parser.parse_args()
    backend.iniciar()
    from app.core.config import settings
    from app.core.db import SessionLocal

    carpetas = sorted(c for c in settings.projects_dir.iterdir() if (c / "proyecto.json").is_file())
    if not carpetas:
        print("No hay proyectos en el formato viejo.")
        return 0
    todo_bien = True
    for carpeta in carpetas:
        db = SessionLocal()
        try:
            resultado = migrar(db, carpeta)
            diferencias = comparar(db, carpeta)
            nombre = json.loads((carpeta / "proyecto.json").read_text(encoding="utf-8")).get("name")
            zonas = db.query(__import__("app.models", fromlist=["Zone"]).Zone).filter_by(project_id=carpeta.name).all()
            total = sum(z.area_ha for z in zonas)
            print(f"{nombre}: {resultado} · {len(zonas)} zonas · {total:.4f} ha en zonas")
            if diferencias:
                todo_bien = False
                for linea in diferencias:
                    print(f"   DIFERENCIA {linea}")
            else:
                print("   coincide con el formato viejo")
                if args.limpiar:
                    for archivo in VIEJOS:
                        (carpeta / archivo).unlink(missing_ok=True)
                    print("   formato viejo borrado")
        finally:
            db.close()
    if not todo_bien:
        print("\nHay diferencias: no se borró nada de esos proyectos.")
    return 0 if todo_bien else 1


if __name__ == "__main__":
    sys.exit(main())
