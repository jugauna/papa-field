"""Pinta los COG como lo hace TiTiler en la web.

La web pide teselas con parámetros como `bidx=1&bidx=2&bidx=3` o
`rescale=lo,hi&colormap_name=rdylgn` (services/layers.extra_qs). Acá se leen esos
mismos parámetros y se aplica lo mismo que rio-tiler: reescala lineal a 0–255,
paleta de matplotlib y transparencia donde no hay dato.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import parse_qsl

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.transform import from_bounds as transform_from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

PALETAS = {"rdylgn": "RdYlGn", "spectral": "Spectral", "viridis": "viridis", "gray": "gray"}


@dataclass
class Estilo:
    bidx: tuple[int, ...] = (1, 2, 3)
    rescale: tuple[float, float] | None = None
    colormap: str | None = None


def estilo_de(extra: str) -> Estilo:
    """Lee los parámetros de TiTiler que arma extra_qs()."""
    estilo = Estilo()
    bandas = []
    for clave, valor in parse_qsl((extra or "").replace("bidx=1,2,3", "bidx=1&bidx=2&bidx=3")):
        if clave == "bidx":
            bandas.extend(int(parte) for parte in valor.split(","))
        elif clave == "rescale":
            lo, hi = (float(parte) for parte in valor.split(",")[:2])
            estilo.rescale = (lo, hi)
        elif clave == "colormap_name":
            estilo.colormap = valor
    if bandas:
        estilo.bidx = tuple(bandas)
    elif estilo.colormap or estilo.rescale:
        estilo.bidx = (1,)
    return estilo


@lru_cache(maxsize=8)
def tabla_paleta(nombre: str) -> np.ndarray:
    """256 colores RGBA, como las paletas de rio-tiler (salen de matplotlib)."""
    from matplotlib import colormaps

    mapa = colormaps[PALETAS.get(nombre, nombre)]
    return (mapa(np.linspace(0, 1, 256)) * 255).round().astype(np.uint8)


@dataclass
class Lectura:
    """Datos de una capa en una caja de Web Mercator."""

    datos: np.ndarray  # (bandas, alto, ancho) float32
    valido: np.ndarray  # (alto, ancho) bool
    caja: tuple[float, float, float, float]

    @property
    def ancho(self) -> int:
        return int(self.datos.shape[2])

    @property
    def alto(self) -> int:
        return int(self.datos.shape[1])


def caja_mercator(path: str) -> tuple[float, float, float, float]:
    with rasterio.open(path) as src:
        return _caja_en(src, "EPSG:3857")


def _caja_en(src, crs) -> tuple[float, float, float, float]:
    if src.crs is None:
        raise ValueError("El GeoTIFF no tiene georreferencia")
    return transform_bounds(src.crs, crs, *src.bounds, densify_pts=21)


def _nivel_overview(path: str, resolucion: float) -> int | None:
    """El overview más chico que todavía alcanza para la resolución pedida (m/px Mercator)."""
    with rasterio.open(path) as src:
        caja = _caja_en(src, "EPSG:3857")
        res_origen = (caja[2] - caja[0]) / max(1, src.width)
        factores = src.overviews(1)
    elegido = None
    for indice, factor in enumerate(factores):
        if res_origen * factor <= resolucion * 1.0001:
            elegido = indice
    return elegido


def leer(path: str, caja: tuple[float, float, float, float], ancho: int, alto: int, bidx: tuple[int, ...]) -> Lectura:
    """Lee la capa reproyectada a Web Mercator en la caja pedida, usando overviews."""
    ancho = max(1, int(ancho))
    alto = max(1, int(alto))
    resolucion = (caja[2] - caja[0]) / ancho
    nivel = _nivel_overview(path, resolucion)
    opciones = {} if nivel is None else {"overview_level": nivel}
    destino = transform_from_bounds(*caja, ancho, alto)
    with rasterio.open(path, **opciones) as src:
        bandas = [banda for banda in bidx if banda <= src.count] or [1]
        with WarpedVRT(
            src,
            crs="EPSG:3857",
            transform=destino,
            width=ancho,
            height=alto,
            resampling=Resampling.bilinear,
        ) as vrt:
            datos = vrt.read(bandas, masked=True).astype(np.float32)
            mascara = vrt.dataset_mask() > 0
    valido = mascara & ~np.ma.getmaskarray(datos).any(axis=0) & np.isfinite(datos.filled(np.nan)).all(axis=0)
    return Lectura(np.asarray(datos.filled(0), np.float32), valido, caja)


def leer_nativo(path: str, max_size: int, bidx: tuple[int, ...]) -> Lectura:
    """Toda la capa en su propio CRS, con el lado mayor en max_size (el preview de TiTiler)."""
    with rasterio.open(path) as src:
        escala = max(src.width, src.height) / max_size
        ancho = max(1, int(round(src.width / max(escala, 1))))
        alto = max(1, int(round(src.height / max(escala, 1))))
        bandas = [banda for banda in bidx if banda <= src.count] or [1]
        datos = src.read(bandas, out_shape=(len(bandas), alto, ancho), masked=True, resampling=Resampling.nearest)
        mascara = src.dataset_mask(out_shape=(alto, ancho)) > 0
        caja = tuple(src.bounds)
    datos = datos.astype(np.float32)
    valido = mascara & ~np.ma.getmaskarray(datos).any(axis=0) & np.isfinite(datos.filled(np.nan)).all(axis=0)
    return Lectura(np.asarray(datos.filled(0), np.float32), valido, caja)


def colorear(
    lectura: Lectura,
    estilo: Estilo,
    *,
    rango: tuple[float, float] | None = None,
    paleta: str | None = None,
    solido: bool = True,
    histograma: dict | None = None,
    ecualizar: bool = False,
) -> np.ndarray:
    """RGBA uint8. `rango`, `paleta`, `solido` y `ecualizar` son los controles del panel Visual."""
    datos = lectura.datos
    alto, ancho = datos.shape[1], datos.shape[2]
    salida = np.zeros((alto, ancho, 4), np.uint8)
    rescale = rango or estilo.rescale
    nombre = paleta or estilo.colormap
    if nombre and datos.shape[0] == 1:
        valores = datos[0]
        if rescale:
            lo, hi = rescale
        else:
            validos = valores[lectura.valido]
            lo, hi = (float(validos.min()), float(validos.max())) if validos.size else (0.0, 1.0)
        if ecualizar and histograma and histograma.get("max", 0) > histograma.get("min", 0):
            colores = _ecualizado(valores, nombre, histograma)
        else:
            indice = _a_byte(valores, lo, hi)
            colores = tabla_paleta(nombre)[indice]
        salida[:] = colores
        visible = lectura.valido.copy()
        if not solido:
            visible &= (valores >= lo) & (valores <= hi)
        salida[..., 3] = np.where(visible, 255, 0)
        return salida
    for posicion in range(min(3, datos.shape[0])):
        banda = datos[posicion]
        salida[..., posicion] = _a_byte(banda, *rescale) if rescale else np.clip(banda, 0, 255).astype(np.uint8)
    if datos.shape[0] == 1:
        salida[..., 1] = salida[..., 0]
        salida[..., 2] = salida[..., 0]
    salida[..., 3] = np.where(lectura.valido, 255, 0)
    return salida


def _a_byte(valores: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """linear_rescale de rio-tiler: lo..hi a 0..255, recortado."""
    span = (hi - lo) or 1e-9
    escala = (valores.astype(np.float64) - lo) / span * 255.0
    return np.clip(np.nan_to_num(escala, nan=0.0), 0, 255).astype(np.uint8)


def _ecualizado(valores: np.ndarray, nombre: str, histograma: dict) -> np.ndarray:
    """La idea de equalizedColormap (rasterStyle.ts): el color sigue la distribución del lote."""
    bins = np.asarray(histograma["bins"], np.float64)
    counts = np.asarray(histograma["counts"], np.float64)
    total = counts.sum() or 1.0
    acumulado = np.concatenate([[0.0], np.cumsum(counts) / total])
    t = np.interp(np.nan_to_num(valores, nan=bins[0]), bins, acumulado)
    return tabla_paleta(nombre)[np.clip((t * 255).round(), 0, 255).astype(np.uint8)]


def vista_previa_png(layer, extra: str, max_size: int = 1400) -> bytes:
    """Lo que la web baja de TiTiler (/cog/preview.png) para el PDF."""
    estilo = estilo_de(extra)
    lectura = leer_nativo(layer.cog_path, max_size, estilo.bidx)
    imagen = Image.fromarray(colorear(lectura, estilo), "RGBA")
    salida = io.BytesIO()
    imagen.save(salida, format="PNG")
    return salida.getvalue()
