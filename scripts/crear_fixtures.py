"""Arma tests/fixtures con recortes chicos de un vuelo real de la web.

Se corre una sola vez (o cuando haga falta cambiar los datos de prueba). Lee los rásters
de papa-analytics/data/projects sin modificarlos.

    python scripts/crear_fixtures.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_bounds
from rasterio.warp import transform_geom
from rasterio.windows import from_bounds as ventana

RAIZ = Path(__file__).resolve().parents[1]
WEB = RAIZ.parent / "papa-analytics" / "data" / "projects" / "5ed94d65-9957-4126-bb85-1a8a5caff454"
DESTINO = RAIZ / "tests" / "fixtures"
ANCHO_M = 200.0
ALTO_M = 150.0


def _recorte(origen: Path, destino: Path, caja, resolucion: float) -> None:
    with rasterio.open(origen) as src:
        ancho = int(round((caja[2] - caja[0]) / resolucion))
        alto = int(round((caja[3] - caja[1]) / resolucion))
        datos = src.read(window=ventana(*caja, transform=src.transform), out_shape=(src.count, alto, ancho))
        perfil = {
            "driver": "GTiff",
            "width": ancho,
            "height": alto,
            "count": src.count,
            "dtype": src.dtypes[0],
            "crs": src.crs,
            "transform": from_bounds(*caja, ancho, alto),
            "nodata": src.nodata,
            "compress": "deflate",
            "tiled": True,
            "blockxsize": 256,
            "blockysize": 256,
        }
        descripciones = src.descriptions
        interpretacion = src.colorinterp
    with rasterio.open(destino, "w", **perfil) as dst:
        dst.write(datos)
        for indice, descripcion in enumerate(descripciones, start=1):
            if descripcion:
                dst.set_band_description(indice, descripcion)
        dst.colorinterp = interpretacion


def _rectangulo(caja, margen: float) -> dict:
    x0, y0, x1, y1 = caja[0] + margen, caja[1] + margen, caja[2] - margen, caja[3] - margen
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _fotos(carpeta: Path, lat: float, lon: float) -> None:
    """Fotos chiquitas con nombre DJI y GPS en EXIF, más un .MRK, para los metadatos del vuelo."""
    carpeta.mkdir(parents=True, exist_ok=True)
    for numero, hora in enumerate(("110250", "110431", "110612"), start=1):
        imagen = Image.new("RGB", (32, 24), (90, 120, 70))
        exif = Image.Exif()
        gps = {
            1: "S",
            2: (abs(int(lat)), int(abs(lat) % 1 * 60), round(abs(lat) * 3600 % 60, 4)),
            3: "W",
            4: (abs(int(lon)), int(abs(lon) % 1 * 60), round(abs(lon) * 3600 % 60, 4)),
        }
        exif[0x8825] = gps
        imagen.save(carpeta / f"DJI_20260918{hora}_{numero:04d}_D.JPG", exif=exif)
    (carpeta / "DJI_202609181102_001_Timestamp.MRK").write_text(
        f"1\t2026-09-18 11:02:50\t{lat:.7f},Lat\t{lon:.7f},Lon\n", encoding="utf-8"
    )


def main() -> int:
    if not WEB.is_dir():
        print(f"No está {WEB}")
        return 1
    DESTINO.mkdir(parents=True, exist_ok=True)
    with rasterio.open(WEB / "orthomosaic_cog.tif") as src:
        crs = src.crs
        cx = (src.bounds.left + src.bounds.right) / 2
        cy = (src.bounds.bottom + src.bounds.top) / 2
    caja = (cx - ANCHO_M / 2, cy - ALTO_M / 2, cx + ANCHO_M / 2, cy + ALTO_M / 2)
    _recorte(WEB / "orthomosaic_cog.tif", DESTINO / "rgb.tif", caja, 0.2)
    _recorte(WEB / "multispectral_cog.tif", DESTINO / "multiespectral.tif", caja, 0.4)

    lote = transform_geom(crs, "EPSG:4326", _rectangulo(caja, 20))
    exclusion = transform_geom(
        crs, "EPSG:4326", _rectangulo((cx - 15, cy - 10, cx + 15, cy + 10), 0)
    )
    (DESTINO / "lote.geojson").write_text(json.dumps({"type": "Feature", "properties": {}, "geometry": lote}), encoding="utf-8")
    (DESTINO / "exclusion.geojson").write_text(json.dumps(exclusion), encoding="utf-8")
    anillo = " ".join(f"{x},{y},0" for x, y in lote["coordinates"][0])
    (DESTINO / "lote.kml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><Polygon>'
        f"<outerBoundaryIs><LinearRing><coordinates>{anillo}</coordinates></LinearRing></outerBoundaryIs>"
        "</Polygon></Placemark></kml>\n",
        encoding="utf-8",
    )
    lon, lat = np.mean(lote["coordinates"][0][:4], axis=0)
    _fotos(DESTINO / "vuelo", float(lat), float(lon))
    for ruta in sorted(DESTINO.rglob("*")):
        if ruta.is_file():
            print(f"{ruta.relative_to(RAIZ)}  {ruta.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
