import sys
import textwrap
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
for ruta in (RAIZ / "src", RAIZ / "scripts"):
    if str(ruta) not in sys.path:
        sys.path.insert(0, str(ruta))

FIXTURES = RAIZ / "tests" / "fixtures"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Cada test con su carpeta de datos y su papa.db, migrada con Alembic."""
    carpeta = tmp_path / "datos"
    monkeypatch.setenv("PAPA_FIELD_HOME", str(carpeta))
    from papa_field import backend, configuracion

    backend.usar_carpeta(carpeta)
    configuracion.guardar(mapa_satelital=False)
    return carpeta


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def lote_con_vari(fixtures):
    """Proyecto con el recorte real de un vuelo de la web, VARI y TGI."""
    from papa_field import api

    project = api.crear_proyecto("Lote prueba")
    api.importar_raster(project.id, fixtures / "rgb.tif", "orthomosaic")
    api.esperar(project.id, api.generar_indices(project.id, ["vari", "tgi"]))
    return project.id


@pytest.fixture
def lote_multiespectral(fixtures):
    """Proyecto con el multiespectral como lo deja la ingesta de ODM, más NDVI y NDRE."""
    from papa_field import api

    from app.core.config import settings
    from app.services.cog import to_cog
    from app.services.multispectral import normalize_multispectral

    project = api.crear_proyecto("Vuelo multiespectral")
    carpeta = settings.projects_dir / project.id
    carpeta.mkdir(parents=True, exist_ok=True)
    ordenado = normalize_multispectral(fixtures / "multiespectral.tif", carpeta / "ms_raw.tif")
    to_cog(ordenado, carpeta / "multispectral_cog.tif")
    ordenado.unlink()
    api.proyecto(project.id)  # adopt_shared_rasters registra el multiespectral
    api.esperar(project.id, api.generar_indices(project.id, ["ndvi", "ndre"]))
    return project.id


@pytest.fixture
def surco_simulado(monkeypatch, fixtures, tmp_path):
    """Reemplaza el proceso de Surco por uno que avisa avance y deja un ortomosaico real."""
    guion = tmp_path / "surco_falso.py"
    guion.write_text(textwrap.dedent(f"""
        import json, shutil, sys, time
        from pathlib import Path
        trabajo = Path(sys.argv[1])
        pedido = json.loads((trabajo / "pedido.json").read_text(encoding="utf-8"))
        (trabajo / "estado.json").write_text(json.dumps({{"porcentaje": 40, "texto": "Ubicando las cámaras…"}}), encoding="utf-8")
        if (trabajo / "colgar").exists():
            time.sleep(60)
        shutil.copy(r"{fixtures / 'rgb.tif'}", pedido["salida"])
        if pedido.get("sensor", "rgb") == "rgb":  # el DSM de los puntos, como el motor real
            import rasterio
            with rasterio.open(pedido["salida"]) as orto:
                perfil = {{k: orto.profile[k] for k in ("driver", "width", "height", "crs", "transform")}}
                alturas = orto.read(1).astype("float32") / 10 + 30
            with rasterio.open(Path(pedido["salida"]).with_name("dsm.tif"), "w", count=1, dtype="float32", nodata=-9999, **perfil) as dsm:
                dsm.write(alturas, 1)
        resumen = {{"fotos": len(pedido["nombres"]), "segundos": 150, "resolucion_cm": 6.9}}
        (trabajo / "fin.json").write_text(json.dumps({{"codigo": 0, "resumen": resumen}}), encoding="utf-8")
    """), encoding="utf-8")
    from papa_field import surco

    monkeypatch.setattr(surco, "comando", lambda trabajo: [sys.executable, str(guion), str(trabajo)])
    return guion
