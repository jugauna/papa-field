"""El script de una sola vez que pasa el formato viejo de la desktop a papa.db."""

import json
import shutil
import uuid

import migrar_a_papa_db as migracion


def _proyecto_viejo(home, fixtures):
    project_id = str(uuid.uuid4())
    carpeta = home / "projects" / project_id
    carpeta.mkdir(parents=True)
    from app.services.cog import to_cog

    to_cog(fixtures / "rgb.tif", carpeta / "orthomosaic_cog.tif")
    lote = json.loads((fixtures / "lote.geojson").read_text(encoding="utf-8"))["geometry"]
    (carpeta / "proyecto.json").write_text(
        json.dumps(
            {
                "version": 1,
                "id": project_id,
                "name": "Lote viejo",
                "notes": "notas",
                "created_at": "2026-09-30T10:00:00+00:00",
                "updated_at": "2026-10-01T10:00:00+00:00",
                "flight_started_at": "2026-09-18T14:02:50+00:00",
                "flight_ended_at": "2026-09-18T14:12:50+00:00",
                "flight_lat": -37.78,
                "flight_lon": -57.64,
                "weather_json": "",
                "weather_sky": "Nublado",
                "field_name": "Otamendi",
                "buffer_m": 5.0,
                "canopy_pct": None,
                "canopy_kind": "",
                "desiccation_json": "",
                "index_json": "",
                "dose_product": "Urea",
                "dose_unit": "kg",
                "dose_price": 2.5,
            }
        ),
        encoding="utf-8",
    )
    (carpeta / "zonas.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "id": str(uuid.uuid4()),
                            "name": "LOTE",
                            "role": "boundary",
                            "class_key": "",
                            "color": "#ffffff",
                            "description": "",
                            "area_m2": 17612.69,
                            "area_ha": 1.761269,
                            "dose": 12.5,
                            "created_at": "2026-10-01T10:00:00+00:00",
                        },
                        "geometry": lote,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return carpeta


def test_migra_compara_y_solo_borra_si_coincide(home, fixtures, monkeypatch):
    carpeta = _proyecto_viejo(home, fixtures)
    monkeypatch.setattr("sys.argv", ["migrar"])
    assert migracion.main() == 0
    assert (carpeta / "proyecto.json").is_file()  # sin --limpiar no se borra nada

    from papa_field import api

    detalle = api.proyecto(carpeta.name)
    assert detalle.name == "Lote viejo" and detalle.buffer_m == 5
    assert api.cultivo(carpeta.name).field_name == "Otamendi"
    assert [z.dose for z in api.zonas(carpeta.name)] == [12.5]
    assert api.cultivo(carpeta.name).dose_price == 2.5

    monkeypatch.setattr("sys.argv", ["migrar", "--limpiar"])
    assert migracion.main() == 0
    assert not (carpeta / "proyecto.json").exists()
    assert (carpeta / "orthomosaic_cog.tif").is_file()


def test_si_algo_no_coincide_no_borra(home, fixtures, monkeypatch):
    carpeta = _proyecto_viejo(home, fixtures)
    monkeypatch.setattr("sys.argv", ["migrar"])
    migracion.main()
    # Alguien cambió la zona en la base: la comparación lo encuentra y --limpiar no borra.
    from app.core.db import SessionLocal
    from app.models import Zone

    db = SessionLocal()
    db.query(Zone).update({Zone.area_ha: 9.9})
    db.commit()
    db.close()
    monkeypatch.setattr("sys.argv", ["migrar", "--limpiar"])
    assert migracion.main() == 1
    assert (carpeta / "proyecto.json").is_file()
    shutil.rmtree(carpeta)
