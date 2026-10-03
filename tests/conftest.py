import sys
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
