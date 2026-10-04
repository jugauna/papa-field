"""Surco multiespectral: las 4 bandas de la DJI Mavic 3M (G, R, RE, NIR) → ortomosaico en reflectancia.

Lo que se midió en 2 RUTA antes de escribir esto (ver experimentos/motor):
- Viñeteo: el polinomio de DJI (VignettingData) corrige de más (predice 35 % en el borde; las fotos
  caen al 57 %). Se mide por banda con el promedio de las fotos, como en RGB.
- Reflectancia con el sensor de sol, como diseñó DJI: (DN − BlackLevel) / (ganancia · exposición) ·
  SensorGainAdjustment / Irradiance. Corrige también las nubes entre fotos. OpenDroneMap no lee el
  Irradiance de DJI y entrega valores relativos.
- Alineación entre bandas: la homografía de fábrica (CalibratedHMatrix) no alinea. Se mide con las
  fotos (ECC sobre bordes) en unas 30 capturas y se usa la mediana por banda: G y RE contra NIR
  (dispersión < 0,5 px); R contra G encadenada a G (el rojo contra el NIR tiene el contraste
  invertido en la vegetación).
- Las cámaras se ubican con el motor RGB sobre imágenes NIR de 8 bits armadas acá.
"""

from __future__ import annotations

import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.windows import Window

from papa_field.surco import motor
from papa_field.surco.motor import ErrorSurco, Reloj

BANDAS = ("G", "R", "RE", "NIR")  # el orden de la web (BAND_ORDER)
NOMBRE_RE = re.compile(r"^(?P<base>.*_\d{4})_MS_(?P<banda>G|R|RE|NIR)\.TIFF?$", re.IGNORECASE)
DJI_RE = re.compile(rb'drone-dji:([A-Za-z]+)="([^"]*)"')
NODATA = -9999.0
ESCALA = 20.0  # lleva la reflectancia relativa de DJI a valores del orden de la reflectancia (fija entre vuelos)
HILOS = motor.HILOS
PRESETS = {
    "rapido": dict(lado=1200, puntos=4000, vecinas=10, veces_gsd=1.6),
    "calidad": dict(lado=1600, puntos=6000, vecinas=12, veces_gsd=1.2),
}


def agrupar(nombres: list[str]) -> dict[str, dict[str, str]]:
    """Disparo (nombre sin la banda) → banda → nombre. Solo disparos con las 4 bandas."""
    grupos: dict[str, dict[str, str]] = {}
    for nombre in nombres:
        m = NOMBRE_RE.match(Path(nombre).name)
        if m:
            base = str(Path(nombre).parent / m.group("base"))
            grupos.setdefault(base, {})[m.group("banda").upper()] = nombre
    return {base: bandas for base, bandas in sorted(grupos.items()) if all(b in bandas for b in BANDAS)}


def xmp_dji(ruta: Path) -> dict[str, str]:
    return {k.decode(): v.decode() for k, v in DJI_RE.findall(ruta.read_bytes()[:300000])}


def leer_dn(ruta: Path) -> np.ndarray:
    with rasterio.open(ruta) as fuente:
        return fuente.read(1).astype(np.float32)


def factor_reflectancia(xmp: dict[str, str]) -> tuple[float, float]:
    """(nivel de negro, factor) tales que reflectancia = (DN − negro) / plano · factor."""
    negro = float(xmp.get("BlackLevel", 0))
    ganancia = float(xmp.get("SensorGain", 1)) or 1.0
    exposicion = float(xmp.get("ExposureTime", 1000)) / 1e6 or 1e-3
    ajuste = float(xmp.get("SensorGainAdjustment", 1))
    irradiancia = float(xmp.get("Irradiance", 0))
    if irradiancia <= 0:
        raise ErrorSurco("Las fotos multiespectrales no traen la lectura del sensor de sol (Irradiance).")
    return negro, ESCALA * ajuste / (65535.0 * ganancia * exposicion * irradiancia)


def planos(fotos: Path, grupos, reloj: Reloj, muestras: int = 60) -> dict[str, np.ndarray]:
    """Viñeteo por banda: promedio de (DN − negro) normalizado de muchas fotos, suavizado."""
    elegidos = list(grupos.values())[:: max(1, len(grupos) // muestras)][:muestras]
    salida = {}
    for banda in BANDAS:
        def cargar(grupo):
            ruta = fotos / grupo[banda]
            negro = float(xmp_dji(ruta).get("BlackLevel", 0))
            dn = cv2.resize(leer_dn(ruta) - negro, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
            return dn / max(1.0, float(np.median(dn)))

        with ThreadPoolExecutor(HILOS) as hilos:
            imagenes = list(hilos.map(cargar, elegidos))
        promedio = cv2.GaussianBlur(np.mean(imagenes, axis=0).astype(np.float32), (0, 0), sigmaX=imagenes[0].shape[1] / 20)
        alto, ancho = promedio.shape
        centro = promedio[alto * 2 // 5 : alto * 3 // 5, ancho * 2 // 5 : ancho * 3 // 5].mean()
        salida[banda] = np.clip(promedio / centro, 0.2, 1.5).astype(np.float32)
    caidas = ", ".join(f"{b} {salida[b][:salida[b].shape[0] // 10, :salida[b].shape[1] // 10].mean() * 100:.0f} %" for b in BANDAS)
    reloj.etapa(f"viñeteo por banda (esquinas: {caidas})")
    return salida  # a 1/4 de la foto


def _bordes(imagen: np.ndarray) -> np.ndarray:
    """Magnitud del gradiente con el contraste estirado (percentiles 1 a 99): así un lote parejo,
    con poco contraste, igual tiene bordes para alinear."""
    bajo, alto = np.percentile(imagen[::4, ::4], (1, 99))
    imagen = cv2.GaussianBlur(((imagen - bajo) / max(float(alto - bajo), 1e-6)).astype(np.float32), (0, 0), 2)
    return cv2.magnitude(cv2.Sobel(imagen, cv2.CV_32F, 1, 0), cv2.Sobel(imagen, cv2.CV_32F, 0, 1))


def _ecc(ref: np.ndarray, mov: np.ndarray, factor: float = 0.5, inicio: np.ndarray | None = None, vueltas: int = 200):
    """Homografía H con mov(H·x) ≈ ref(x), medida sobre los bordes con las imágenes achicadas."""
    escala = np.diag([1 / factor, 1 / factor, 1.0]).astype(np.float32)
    w = np.eye(3, dtype=np.float32) if inicio is None else (np.linalg.inv(escala) @ inicio.astype(np.float32) @ escala)
    try:
        cc, w = cv2.findTransformECC(
            cv2.resize(ref, None, fx=factor, fy=factor), cv2.resize(mov, None, fx=factor, fy=factor), w.astype(np.float32),
            cv2.MOTION_HOMOGRAPHY, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, vueltas, 1e-6), None, 5,
        )
    except cv2.error:
        return None
    h = escala @ w @ np.linalg.inv(escala)
    return float(cc), h / h[2, 2]


def alinear(fotos: Path, grupos, reloj: Reloj, muestras: int = 20, finas: int = 8) -> dict[str, np.ndarray]:
    """Banda → H que lleva coordenadas del NIR a la banda (para warpPerspective con WARP_INVERSE_MAP).
    Primero una estimación a 1/4 en `muestras` disparos (mediana) y después un ajuste corto a 1/2
    en `finas` disparos, arrancando de esa estimación: 4 veces más rápido que todo a 1/2."""
    paso = max(1, len(grupos) // muestras)
    elegidos = list(grupos.values())[::paso][:muestras]

    def mediana(referencia: str, banda: str) -> tuple[np.ndarray, int]:
        bordes = {}

        def cargar(grupo):
            return _bordes(leer_dn(fotos / grupo[referencia])), _bordes(leer_dn(fotos / grupo[banda]))

        with ThreadPoolExecutor(HILOS) as hilos:
            pares = list(hilos.map(cargar, elegidos))
            gruesas = list(hilos.map(lambda par: _ecc(par[0], par[1], factor=0.25), pares))
        buenas = [(i, r[1]) for i, r in enumerate(gruesas) if r and r[0] > 0.5]
        if len(buenas) < 3:
            raise ErrorSurco(f"No se pudo alinear la banda {banda} con la {referencia}: pocas fotos con textura.")
        h0 = np.median(np.array([h for _, h in buenas]), axis=0)
        h0 /= h0[2, 2]
        indices = [i for i, _ in buenas][:finas]
        with ThreadPoolExecutor(HILOS) as hilos:
            finos = list(hilos.map(lambda i: _ecc(pares[i][0], pares[i][1], factor=0.5, inicio=h0, vueltas=60), indices))
        afinadas = [r[1] for r in finos if r and r[0] > 0.5]
        h = np.median(np.array(afinadas), axis=0) if len(afinadas) >= 3 else h0
        del bordes
        return h / h[2, 2], len(buenas)

    g, n_g = mediana("NIR", "G")
    re_, n_re = mediana("NIR", "RE")
    r_g, n_r = mediana("G", "R")
    r = r_g @ g
    alineacion = {"NIR": np.eye(3, dtype=np.float64), "G": g, "RE": re_, "R": r / r[2, 2]}
    reloj.etapa(
        f"bandas alineadas con el NIR (G {n_g}, RE {n_re}, R vía G {n_r} fotos; corridas "
        + ", ".join(f"{b} {alineacion[b][0, 2]:+.0f},{alineacion[b][1, 2]:+.0f} px" for b in ("G", "R", "RE")) + ")"
    )
    return alineacion


def reflectancia(fotos: Path, grupo: dict[str, str], plano: dict[str, np.ndarray], alineacion) -> np.ndarray:
    """Las 4 bandas del disparo en reflectancia, alineadas a la geometría del NIR: (4, alto, ancho)."""
    salida = []
    for banda in BANDAS:
        ruta = fotos / grupo[banda]
        dn = leer_dn(ruta)
        negro, factor = factor_reflectancia(xmp_dji(ruta))
        lente = cv2.resize(plano[banda], (dn.shape[1], dn.shape[0]), interpolation=cv2.INTER_LINEAR)
        valor = np.clip(dn - negro, 0, None) / lente * factor
        if banda != "NIR":
            valor = cv2.warpPerspective(
                valor, alineacion[banda], (dn.shape[1], dn.shape[0]),
                flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT, borderValue=np.nan,
            )
        salida.append(valor.astype(np.float32))
    return np.stack(salida)


def referencias_nir(fotos: Path, grupos, plano, trabajo: Path, reloj: Reloj) -> tuple[Path, list[str]]:
    """Imágenes NIR de 8 bits (viñeteo corregido, misma escala para todas) para ubicar las cámaras."""
    carpeta = trabajo / "nir"
    carpeta.mkdir(parents=True, exist_ok=True)
    muestra = [leer_dn(fotos / g["NIR"]) for g in list(grupos.values())[:: max(1, len(grupos) // 10)][:10]]
    tope = float(np.percentile(np.concatenate([m[::8, ::8].ravel() for m in muestra]), 99.5)) or 1.0
    nombres = []

    def escribir(item):
        base, grupo = item
        ruta = fotos / grupo["NIR"]
        negro = float(xmp_dji(ruta).get("BlackLevel", 0))
        dn = leer_dn(ruta)
        lente = cv2.resize(plano["NIR"], (dn.shape[1], dn.shape[0]), interpolation=cv2.INTER_LINEAR)
        ocho = np.clip((dn - negro) / lente / (tope - negro) * 255, 0, 255).astype(np.uint8)
        nombre = f"{Path(base).name}_NIR.tif"
        cv2.imwrite(str(carpeta / nombre), ocho)
        motor.XMP_ORIGEN[nombre] = ruta  # rumbo del gimbal y calibración de fábrica del NIR
        return nombre

    with ThreadPoolExecutor(HILOS) as hilos:
        nombres = list(hilos.map(escribir, grupos.items()))
    reloj.etapa(f"imágenes NIR para ubicar las cámaras ({len(nombres)})")
    return carpeta, nombres


def pintar(u: motor.Ubicacion, fotos: Path, grupos_por_nombre: dict[str, dict[str, str]], plano, alineacion,
           res: float, salida: Path, trabajo: Path, reloj: Reloj, fundido_m: float = 3.0) -> None:
    """Ortomosaico de 4 bandas en reflectancia: cada lugar con el disparo más vertical que lo ve,
    costuras fundidas en fundido_m metros. Sin igualar brillo: la calibración ya empareja las fotos."""
    rec = u.rec
    imagenes = sorted(rec.images.values(), key=lambda im: im.name)
    puntos = np.array([p.xyz for p in rec.points3D.values() if p.track.length() >= 3])
    x0, y0 = puntos[:, 0].min(), puntos[:, 1].min()
    x1, y1 = puntos[:, 0].max(), puntos[:, 1].max()
    ancho, alto = int(math.ceil((x1 - x0) / res)), int(math.ceil((y1 - y0) / res))
    gruesa = 0.5
    asignada, vistas, (ga, gh) = motor.repartir(rec, imagenes, u.suelo, u.geo, (x0, y0, x1, y1), gruesa, reloj)
    escala = gruesa / res
    margen = int(math.ceil(fundido_m / gruesa))
    suma = np.lib.format.open_memmap(trabajo / "suma_ms.npy", mode="w+", dtype=np.float32, shape=(4, alto, ancho))
    peso_total = np.lib.format.open_memmap(trabajo / "peso_ms.npy", mode="w+", dtype=np.float32, shape=(alto, ancho))

    def proyectar_disparo(indice: int):
        imagen = imagenes[indice]
        filas, cols = np.nonzero(asignada == indice)
        if filas.size == 0:
            return None
        gf0, gf1 = max(0, filas.min() - margen), min(gh, filas.max() + 1 + margen)
        gc0, gc1 = max(0, cols.min() - margen), min(ga, cols.max() + 1 + margen)
        propia = (asignada[gf0:gf1, gc0:gc1] == indice).astype(np.uint8)
        distancia = cv2.distanceTransform(1 - propia, cv2.DIST_L2, 5) * gruesa
        peso_grueso = np.clip(1.0 - distancia / fundido_m, 0.0, 1.0).astype(np.float32)
        visibles = np.zeros(gh * ga, bool)
        visibles[vistas[indice][0]] = True
        peso_grueso *= visibles.reshape(gh, ga)[gf0:gf1, gc0:gc1]
        if not peso_grueso.any():
            return None
        c0, c1 = int(gc0 * escala), min(ancho, int(math.ceil(gc1 * escala)))
        f0, f1 = int(gf0 * escala), min(alto, int(math.ceil(gf1 * escala)))
        peso = cv2.resize(peso_grueso, (c1 - c0, f1 - f0), interpolation=cv2.INTER_LINEAR)
        usar = peso > 0.001
        if not usar.any():
            return None
        xs = x0 + (np.arange(c0, c1) + 0.5) * res
        ys = y1 - (np.arange(f0, f1) + 0.5) * res
        mx, my = np.meshgrid(xs, ys)
        mz = motor.altura(u.suelo, u.geo, mx, my)
        pix, dentro_foto = motor.proyectar(rec, imagen, np.stack([mx[usar], my[usar], mz[usar]], axis=1))
        bandas = reflectancia(fotos, grupos_por_nombre[imagen.name], plano, alineacion)
        mapa_x = np.full(usar.shape, -1, np.float32)
        mapa_y = np.full(usar.shape, -1, np.float32)
        mapa_x[usar], mapa_y[usar] = pix[:, 0] - 0.5, pix[:, 1] - 0.5
        valido = np.zeros(usar.shape, bool)
        valido[usar] = dentro_foto
        aporte = np.empty((4,) + usar.shape, np.float32)
        for b in range(4):
            aporte[b] = cv2.remap(bandas[b], mapa_x, mapa_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=np.nan)
        valido &= np.isfinite(aporte).all(axis=0)
        w = np.where(valido, peso, 0.0).astype(np.float32)
        aporte = np.nan_to_num(aporte) * w
        return f0, f1, c0, c1, aporte, w

    with ThreadPoolExecutor(HILOS) as hilos:
        for inicio in range(0, len(imagenes), HILOS):
            for resultado in hilos.map(proyectar_disparo, range(inicio, min(len(imagenes), inicio + HILOS))):
                if resultado is None:
                    continue
                f0, f1, c0, c1, aporte, w = resultado
                suma[:, f0:f1, c0:c1] += aporte
                peso_total[f0:f1, c0:c1] += w
    reloj.etapa(f"disparos fundidos en las costuras ({fundido_m:.0f} m, {HILOS} hilos)")

    perfil = dict(
        driver="GTiff", width=ancho, height=alto, count=4, dtype="float32", crs=f"EPSG:{u.epsg}", nodata=NODATA,
        transform=from_origin(u.origen[0] + x0, u.origen[1] + y1, res, res),
        tiled=True, blockxsize=512, blockysize=512, compress="deflate", predictor=3, BIGTIFF="IF_SAFER",
    )
    with rasterio.open(salida, "w", **perfil) as destino:
        for posicion, banda in enumerate(BANDAS, start=1):
            destino.set_band_description(posicion, banda)
        bloque = 2048
        for f0 in range(0, alto, bloque):
            f1 = min(alto, f0 + bloque)
            w = np.asarray(peso_total[f0:f1])
            hay = w > 0.01
            for b in range(4):
                datos = np.full(w.shape, NODATA, np.float32)
                datos[hay] = np.asarray(suma[b, f0:f1])[hay] / w[hay]
                destino.write(datos, b + 1, window=Window(0, f0, ancho, f1 - f0))
    reloj.etapa(f"ortomosaico multiespectral {ancho}x{alto} a {res * 100:.1f} cm")
    del suma, peso_total
    for nombre in ("suma_ms.npy", "peso_ms.npy"):
        try:
            (trabajo / nombre).unlink(missing_ok=True)
        except PermissionError:
            pass


def coser(fotos: Path, nombres: list[str], salida: Path, trabajo: Path, preset: str = "rapido", avisar=None) -> dict:
    """Ortomosaico multiespectral (G, R, RE, NIR en reflectancia, float32) de las fotos *_MS_*.TIF."""
    opciones = PRESETS.get(preset, PRESETS["rapido"])
    trabajo.mkdir(parents=True, exist_ok=True)
    reloj = Reloj(avisar)
    reloj.fase(1, "Agrupando las bandas de cada disparo…")
    grupos = agrupar(nombres)
    if len(grupos) < 3:
        raise ErrorSurco("Hacen falta al menos 3 disparos con las 4 bandas (G, R, RE y NIR).")
    plano = planos(fotos, grupos, reloj)
    reloj.fase(3, "Alineando las bandas…")
    alineacion = alinear(fotos, grupos, reloj)
    carpeta_nir, nombres_nir = referencias_nir(fotos, grupos, plano, trabajo, reloj)
    # El GPS sale del .MRK (mismo número de disparo) o del EXIF de la banda NIR.
    posiciones_originales = motor.leer_posiciones(fotos, [g["NIR"] for g in grupos.values()])
    posiciones = {f"{Path(base).name}_NIR.tif": posiciones_originales[g["NIR"]] for base, g in grupos.items() if g["NIR"] in posiciones_originales}
    clave = motor.clave_camara(fotos, next(iter(grupos.values()))["NIR"]) + " NIR"
    u = motor.ubicar_camaras(carpeta_nir, nombres_nir, trabajo / "trabajo", opciones, reloj, posiciones=posiciones, clave=clave)
    res = round(u.gsd * opciones["veces_gsd"], 4)
    reloj.fase(74, f"Armando el ortomosaico multiespectral a {res * 100:.1f} cm…")
    por_nombre = {f"{Path(base).name}_NIR.tif": g for base, g in grupos.items()}
    pintar(u, fotos, por_nombre, plano, alineacion, res, salida, trabajo, reloj)
    reloj.fase(99, "Multiespectral listo")
    return motor.resumen(nombres_nir, u, res, reloj)
