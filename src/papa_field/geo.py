"""Coordenadas del mapa (Web Mercator, como MapLibre en la web) y geometría de dibujo.

geodesic_distance_m, geodesic_destination y geodesic_circle son el port de
frontend/lib/api.ts: el círculo se guarda como un polígono de 64 lados.
"""

from __future__ import annotations

import math
from functools import lru_cache

from pyproj import Transformer

R = 6378137.0
ORIGEN_MERCATOR = math.pi * R  # 20037508.34…


@lru_cache(maxsize=1)
def _a_mercator() -> Transformer:
    return Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)


@lru_cache(maxsize=1)
def _a_wgs84() -> Transformer:
    return Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)


def a_mercator(lon: float, lat: float) -> tuple[float, float]:
    return _a_mercator().transform(lon, lat)


def a_wgs84(x: float, y: float) -> tuple[float, float]:
    return _a_wgs84().transform(x, y)


def caja_mercator(west: float, south: float, east: float, north: float) -> tuple[float, float, float, float]:
    x0, y0 = a_mercator(west, south)
    x1, y1 = a_mercator(east, north)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def geodesic_distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    phi1 = math.radians(a[1])
    phi2 = math.radians(b[1])
    dphi = phi2 - phi1
    dlmb = math.radians(b[0] - a[0])
    h = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(h)))


def geodesic_destination(origin: tuple[float, float], bearing_deg: float, distance_m: float) -> tuple[float, float]:
    delta = distance_m / R
    theta = math.radians(bearing_deg)
    phi1 = math.radians(origin[1])
    lmb1 = math.radians(origin[0])
    phi2 = math.asin(math.sin(phi1) * math.cos(delta) + math.cos(phi1) * math.sin(delta) * math.cos(theta))
    lmb2 = lmb1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * math.sin(phi2),
    )
    return ((math.degrees(lmb2) + 540) % 360) - 180, math.degrees(phi2)


def geodesic_circle(center: tuple[float, float], radius_m: float, steps: int = 64) -> dict:
    ring = [list(geodesic_destination(center, (i / steps) * 360, radius_m)) for i in range(steps + 1)]
    return {"type": "Polygon", "coordinates": [ring]}


def poligono(puntos_lonlat: list[tuple[float, float]]) -> dict:
    anillo = [list(punto) for punto in puntos_lonlat]
    if anillo and anillo[0] != anillo[-1]:
        anillo.append(list(anillo[0]))
    return {"type": "Polygon", "coordinates": [anillo]}


def rectangulo(a: tuple[float, float], b: tuple[float, float]) -> dict:
    west, east = sorted((a[0], b[0]))
    south, north = sorted((a[1], b[1]))
    return poligono([(west, south), (east, south), (east, north), (west, north)])


def numero_ar(valor: float, decimales: int) -> str:
    """toLocaleString("es-AR"): punto de miles y coma decimal."""
    texto = f"{valor:,.{decimales}f}"
    return texto.replace(",", "§").replace(".", ",").replace("§", ".")


def texto_metros(metros: float) -> str:
    """fmtMeters de DrawHud.tsx."""
    return f"{numero_ar(metros, 2)} m"


def texto_hectareas(metros2: float) -> str:
    """fmtHectares de DrawHud.tsx."""
    return f"área total {numero_ar(metros2 / 10000, 3)} ha"
