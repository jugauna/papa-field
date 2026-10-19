"""Surco: el motor de cosido de Papa Field. Fotos de dron → ortomosaico RGB, en esta computadora.

Mismo enfoque que el modo rápido de PIX4Dfields: cada cámara arranca en su GPS y con el rumbo
medido con las fotos, un solo ajuste global con el GPS como restricción, el suelo como una
superficie suave y cada lugar con la foto más vertical. Usa pycolmap (COLMAP) y OpenCV; corre
nativo en Windows y Mac, sin WSL ni Docker. El experimento con las mediciones está en
experimentos/motor.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import time
import warnings
from pathlib import Path

import cv2
import numpy as np
import pycolmap
import rasterio
from pyproj import Transformer
from rasterio.enums import ColorInterp, Resampling
from rasterio.transform import from_origin
from rasterio.windows import Window

NUMERO_RE = re.compile(r"_(\d{4})_(?:MS_)?[A-Z]+\.(JPG|JPEG|TIF|TIFF)$", re.IGNORECASE)
CALIBRACIONES: Path | None = None  # lo fija quien llama: <datos>/surco/calibraciones.json


class ErrorSurco(Exception):
    """Para mostrarle a la persona tal cual."""


class Reloj:
    """Tiempos por etapa (al registro) y avance para la ventana."""

    def __init__(self, avisar=None) -> None:
        self.inicio = time.monotonic()
        self.marca = self.inicio
        self.etapas: list[tuple[str, float]] = []
        self.avisar = avisar or (lambda porcentaje, texto: None)

    def fase(self, porcentaje: int, texto: str) -> None:
        self.avisar(porcentaje, texto)

    def etapa(self, nombre: str) -> None:
        ahora = time.monotonic()
        self.etapas.append((nombre, ahora - self.marca))
        print(f"  {nombre}: {ahora - self.marca:.1f} s", flush=True)
        self.marca = ahora

    def total(self) -> float:
        return time.monotonic() - self.inicio


# --- posiciones ----------------------------------------------------------------------------


def leer_mrk(carpeta: Path) -> dict[int, list[tuple[float, float, float | None]]]:
    """Número de foto → (lat, lon, altura elipsoidal) de los .MRK de DJI. Una lista por número:
    con varios vuelos en la misma carpeta (un .MRK por batería) los números se repiten, y cuál
    es de cada foto lo decide leer_posiciones con el GPS de la foto."""
    posiciones: dict[int, list[tuple[float, float, float | None]]] = {}
    for mrk in sorted(carpeta.rglob("*.MRK")):
        for linea in mrk.read_text(encoding="latin-1").splitlines():
            campos = linea.split("	")
            lat = re.search(r"(-?[\d.]+),Lat", linea)
            lon = re.search(r"(-?[\d.]+),Lon", linea)
            alt = re.search(r"(-?[\d.]+),Ellh", linea)
            if campos and campos[0].strip().isdigit() and lat and lon:
                # Sin altura elipsoidal (algunos .MRK no la traen) se completa con la del EXIF.
                posiciones.setdefault(int(campos[0]), []).append(
                    (float(lat.group(1)), float(lon.group(1)), float(alt.group(1)) if alt else None)
                )
    return posiciones


def epsg_utm(lat: float, lon: float) -> int:
    zona = int((lon + 180) // 6) + 1
    return (32700 if lat < 0 else 32600) + zona


# --- aerotriangulación ---------------------------------------------------------------------


def escribir_posiciones(base: Path, posiciones, epsg: int, origen: np.ndarray, reloj: Reloj,
                        sigma_xy: float = 2.0, sigma_z: float = 3.0) -> None:
    """El GPS de cada foto como restricción del ajuste, en metros locales (UTM menos un origen) y
    con su precisión. COLMAP las lee del EXIF en grados y sin precisión, y así no las usa: el
    modelo quedaba abombado (alturas de cámara 30 m fuera del GPS)."""
    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    covarianza = np.diag([sigma_xy**2, sigma_xy**2, sigma_z**2])
    db = pycolmap.Database(str(base))
    db.clear_pose_priors()  # las que COLMAP leyó del EXIF (grados, sin precisión)
    escritas = 0
    for imagen in db.read_all_images():
        if imagen.name not in posiciones:
            continue
        lat, lon, alt = posiciones[imagen.name]
        este, norte = a_utm.transform(lon, lat)
        previa = pycolmap.PosePrior(
            np.array([este - origen[0], norte - origen[1], alt - origen[2]]),
            covarianza,
            pycolmap.PosePriorCoordinateSystem.CARTESIAN,
        )
        db.write_pose_prior(imagen.image_id, previa)
        escritas += 1
    db.close()
    reloj.etapa(f"GPS como restricción ({escritas} fotos, ±{sigma_xy:.0f} m horizontal, ±{sigma_z:.0f} m altura)")


def origen_local(posiciones, epsg: int) -> np.ndarray:
    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    puntos = np.array([(*a_utm.transform(lon, lat), alt) for lat, lon, alt in posiciones.values()])
    return np.array([puntos[:, 0].mean(), puntos[:, 1].mean(), 0.0])


def comparar_flann(base: Path, trabajo: Path, posiciones, epsg: int, vecinas: int, reloj: Reloj) -> None:
    """Pares de puntos entre cada foto y sus `vecinas` más cercanas por GPS, con FLANN de OpenCV
    (búsqueda aproximada, en varios hilos). COLMAP después los verifica geométricamente."""
    from concurrent.futures import ThreadPoolExecutor

    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    db = pycolmap.Database(str(base))
    imagenes = db.read_all_images()
    ids, xy = [], []
    for imagen in imagenes:
        if imagen.name not in posiciones:
            continue
        lat, lon, _alt = posiciones[imagen.name]
        ids.append(imagen.image_id)
        xy.append(a_utm.transform(lon, lat))
    xy = np.array(xy)
    pares = set()
    for i in range(len(ids)):
        cercanas = np.argsort(((xy - xy[i]) ** 2).sum(axis=1))[1 : vecinas + 1]
        for j in cercanas:
            pares.add((min(ids[i], ids[j]), max(ids[i], ids[j])))
    descriptores = {i: db.read_descriptors(i).astype(np.float32) for i in ids}

    def comparar(par):
        a, b = par
        da, dbb = descriptores[a], descriptores[b]
        if len(da) < 2 or len(dbb) < 2:
            return par, np.empty((0, 2), np.uint32)
        buscador = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=48))
        candidatos = buscador.knnMatch(da, dbb, k=2)
        buenos = [(m.queryIdx, m.trainIdx) for m, n in (c for c in candidatos if len(c) == 2) if m.distance < 0.8 * n.distance]
        return par, np.array(buenos, dtype=np.uint32).reshape(-1, 2)

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as hilos:
        resultados = list(hilos.map(comparar, sorted(pares)))
    nombres = {imagen.image_id: imagen.name for imagen in imagenes}
    for (a, b), coincidencias in resultados:
        if len(coincidencias):
            db.write_matches(a, b, coincidencias)
    db.close()
    lista = trabajo / "pares.txt"
    lista.write_text("".join(f"{nombres[a]} {nombres[b]}\n" for (a, b), _ in resultados), encoding="utf-8")
    reloj.etapa(f"pares con FLANN ({len(pares)} pares)")
    pycolmap.verify_matches(str(base), str(lista))
    reloj.etapa("pares verificados")


def triangular(fotos: Path, nombres: list[str], trabajo: Path, lado: int, reloj: Reloj, puntos: int = 8000, vecinas: int = 20,
               posiciones=None, epsg: int = 0, flann: bool = True, calibracion=None, incremental: bool = False):
    """Devuelve el modelo y si ya quedó ajustado con el GPS (camino en un solo paso)."""
    base = trabajo / "base.db"
    if base.exists():
        base.unlink()
    sift = pycolmap.SiftExtractionOptions()
    sift.max_image_size = lado
    sift.max_num_features = puntos
    lector = pycolmap.ImageReaderOptions()
    pycolmap.extract_features(
        str(base),
        str(fotos),
        image_names=nombres,
        camera_mode=pycolmap.CameraMode.SINGLE,
        camera_model="OPENCV",
        reader_options=lector,
        sift_options=sift,
    )
    reloj.etapa("puntos SIFT")
    reloj.fase(35, "Comparando cada foto con sus vecinas…")
    if posiciones:
        escribir_posiciones(base, posiciones, epsg, origen_local(posiciones, epsg), reloj)
    if calibracion:
        usar_calibracion(base, calibracion["params"], reloj)
    elif (fabrica := calibracion_de_fabrica(fotos / nombres[0])) is not None:
        usar_calibracion(base, fabrica, reloj, "calibración de fábrica del XMP (primer vuelo de este dron)")
    if flann and posiciones:
        comparar_flann(base, trabajo, posiciones, epsg, vecinas, reloj)
    else:
        cercanas = pycolmap.SpatialMatchingOptions()
        cercanas.max_num_neighbors = vecinas
        cercanas.ignore_z = True
        pycolmap.match_spatial(str(base), matching_options=cercanas)
        reloj.etapa("pares por GPS")
    if posiciones and flann and not incremental:
        reloj.fase(48, "Ubicando las cámaras…")
        rec = aerotriangular_global(base, fotos, trabajo, reloj)
        if rec.num_reg_images() >= 0.9 * len(nombres) and rec.num_points3D() > 1000:
            return rec, True
        print("  el camino en un solo paso no alcanzó: vuelvo al método incremental", flush=True)
        reloj.fase(55, "Ubicando las cámaras con el método incremental (más lento)…")
    opciones = pycolmap.IncrementalPipelineOptions()
    opciones.use_prior_position = True
    opciones.multiple_models = False
    # Menos reajustes globales: con fotos en grilla y GPS, el modelo no se deforma entre ajustes.
    opciones.ba_global_frames_ratio = 1.4
    opciones.ba_global_points_ratio = 1.4
    opciones.ba_global_max_num_iterations = 25
    if calibracion:
        # Con la lente ya calibrada no se reajusta: el modelo no se arquea y hay menos que calcular.
        opciones.ba_refine_focal_length = False
        opciones.ba_refine_extra_params = False
    salida = trabajo / "sfm"
    if salida.exists():
        shutil.rmtree(salida)
    salida.mkdir(parents=True)
    modelos = pycolmap.incremental_mapping(str(base), str(fotos), str(salida), options=opciones)
    reloj.etapa("aerotriangulación")
    if not modelos:
        raise ErrorSurco("No se pudo armar el mapa: las fotos tienen pocos puntos en común. Revisá que el vuelo tenga buena superposición.")
    return max(modelos.values(), key=lambda r: r.num_reg_images()), False




def clave_camara(fotos: Path, nombre: str) -> str:
    """Modelo de cámara y tamaño de foto, del EXIF: la calibración de la lente vale para todos
    los vuelos de ese dron."""
    from PIL import Image

    with Image.open(fotos / nombre) as foto:
        exif = foto.getexif()
        return f"{exif.get(0x010F, '')} {exif.get(0x0110, '')} {foto.width}x{foto.height}".strip()


def leer_calibracion(clave: str):
    import json

    try:
        return json.loads(CALIBRACIONES.read_text(encoding="utf-8")).get(clave) if CALIBRACIONES else None
    except (OSError, ValueError):
        return None


def guardar_calibracion(clave: str, rec: pycolmap.Reconstruction) -> None:
    import json

    if CALIBRACIONES is None:
        return
    try:
        datos = json.loads(CALIBRACIONES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    camara = next(iter(rec.cameras.values()))
    datos[clave] = {"modelo": str(camara.model.name), "params": [float(v) for v in camara.params]}
    CALIBRACIONES.parent.mkdir(parents=True, exist_ok=True)
    CALIBRACIONES.write_text(json.dumps(datos, indent=2), encoding="utf-8")


def usar_calibracion(base: Path, params, reloj: Reloj, texto: str = "lente calibrada de vuelos anteriores") -> None:
    db = pycolmap.Database(str(base))
    for camara in db.read_all_cameras():
        camara.params = np.array(params)
        db.update_camera(camara)
    db.close()
    reloj.etapa(texto)


def ajustar_con_gps(rec: pycolmap.Reconstruction, base: Path, reloj: Reloj, vueltas: int = 2, iteraciones: int = 50) -> None:
    """Ajuste global final con el GPS de cada foto como restricción fuerte. En un vuelo largo y
    angosto el modelo incremental se arquea (en 2 RUTA, 90 m de altura en la punta): con todas
    las fotos atadas a su GPS, la curvatura se corrige y la lente se recalibra."""
    db = pycolmap.Database(str(base))
    previas = {}
    for imagen_id in rec.reg_image_ids():
        if db.exists_pose_prior(imagen_id):
            previas[imagen_id] = db.read_pose_prior(imagen_id)
    db.close()
    if len(previas) < 3:
        return
    opciones = pycolmap.BundleAdjustmentOptions()
    opciones.refine_focal_length = True
    opciones.refine_extra_params = True
    opciones.refine_principal_point = False
    opciones.solver_options.max_num_iterations = iteraciones
    previo = pycolmap.PosePriorBundleAdjustmentOptions()
    previo.use_robust_loss_on_prior_position = False
    for vuelta in range(vueltas):
        config = pycolmap.BundleAdjustmentConfig()
        for imagen_id in rec.reg_image_ids():
            config.add_image(imagen_id)
        ajustador = pycolmap.create_pose_prior_bundle_adjuster(opciones, previo, config, previas, rec)
        ajustador.solve()
        rec.filter_all_points3D(4.0, 1.5) if hasattr(rec, "filter_all_points3D") else None
    reloj.etapa(f"ajuste global con GPS ({len(previas)} fotos, {vueltas} vueltas)")


# --- aerotriangulación en un solo paso ----------------------------------------------------

XMP_RE = {
    c: re.compile(rb'drone-dji:' + c.encode() + rb'="([^"]*)"')
    for c in ("GimbalYawDegree", "GimbalPitchDegree", "GimbalRollDegree", "DewarpData")
}
MIN_PUNTOS = 50


XMP_ORIGEN: dict[str, Path] = {}  # nombre de imagen armada → foto original con el XMP


def leer_xmp(ruta: Path) -> dict[str, str]:
    ruta = XMP_ORIGEN.get(ruta.name, ruta)
    datos = ruta.read_bytes()[:300000]
    return {c: m.group(1).decode() for c, r in XMP_RE.items() if (m := r.search(datos))}


def calibracion_de_fabrica(ruta: Path) -> list[float] | None:
    """DewarpData del XMP de DJI ("fecha;fx,fy,dx,dy,k1,k2,p1,p2,k3", dx/dy desde el centro)
    pasado a los parámetros OPENCV de COLMAP. Sirve de partida en el primer vuelo de un dron."""
    from PIL import Image

    texto = leer_xmp(ruta).get("DewarpData")
    if not texto or ";" not in texto:
        return None
    try:
        fx, fy, dx, dy, k1, k2, p1, p2 = (float(v) for v in texto.split(";", 1)[1].split(",")[:8])
    except ValueError:
        return None
    with Image.open(ruta) as foto:
        ancho, alto = foto.size
    return [fx, fy, ancho / 2 + dx, alto / 2 + dy, k1, k2, p1, p2]


def rotacion_camara(yaw: float, pitch: float) -> np.ndarray:
    """Mundo (este, norte, arriba) → cámara de COLMAP (x derecha, y abajo, z hacia adelante).
    yaw: rumbo desde el norte, en sentido horario; pitch: -90 es mirar para abajo."""
    psi, theta = math.radians(yaw), math.radians(pitch)
    adelante = np.array([math.sin(psi), math.cos(psi), 0.0])
    derecha = np.array([math.cos(psi), -math.sin(psi), 0.0])
    z = math.cos(theta) * adelante + math.sin(theta) * np.array([0.0, 0.0, 1.0])
    return np.vstack([derecha, np.cross(z, derecha), z])


def diferencia_angular(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def rumbos_medidos(db: pycolmap.Database, previas: dict, pares: list[tuple[int, int]]) -> dict[int, float]:
    """Rumbo de cada foto medido con las fotos mismas: entre dos vecinas con la misma orientación,
    los puntos en común se corren en la imagen al revés del avance, y el GPS dice hacia dónde se
    avanzó. No depende del rumbo del gimbal del XMP, que en algunas pasadas viene invertido 180°."""
    estimaciones: dict[int, list[float]] = {}
    for a, b in pares:
        if a not in previas or b not in previas:
            continue
        coincidencias = db.read_two_view_geometry(a, b).inlier_matches
        if len(coincidencias) < 30:
            continue
        pa = db.read_keypoints(a)[coincidencias[:, 0], :2].astype(np.float32)
        pb = db.read_keypoints(b)[coincidencias[:, 1], :2].astype(np.float32)
        afin, _ = cv2.estimateAffinePartial2D(pa, pb)
        if afin is None or abs(math.degrees(math.atan2(afin[1, 0], afin[0, 0]))) > 20:
            continue  # orientaciones distintas (pasadas opuestas o giro): no sirve para medir
        for i, j, pi, pj in ((a, b, pa, pb), (b, a, pb, pa)):
            d = (pj - pi).mean(axis=0)
            delta = np.array(previas[j].position) - np.array(previas[i].position)
            if math.hypot(delta[0], delta[1]) < 3:
                continue
            # d_x = k(-ΔE·cos ψ + ΔN·sin ψ), d_y = k(ΔE·sin ψ + ΔN·cos ψ)
            kc, ks = np.linalg.solve(np.array([[-delta[0], delta[1]], [delta[1], delta[0]]]), d)
            estimaciones.setdefault(i, []).append(math.atan2(ks, kc))
    return {
        i: math.degrees(math.atan2(np.mean(np.sin(a)), np.mean(np.cos(a)))) for i, a in estimaciones.items()
    }


def registrar_frame(rec: pycolmap.Reconstruction, frame_id: int) -> None:
    """pycolmap 3.12.6 lo llama register_frame; la 3.12.5 hace lo mismo con register_image(frame_id).
    Se usa la 3.12.5 porque el Control inteligente de aplicaciones de Windows bloquea varias DLL
    de la 3.12.6 (FreeImage y WebP) en toda copia nueva desde el 5/10/2026."""
    registrar = getattr(rec, "register_frame", None) or rec.register_image
    registrar(frame_id)


def armar_modelo(base: Path, fotos: Path, pares_txt: Path, reloj: Reloj):
    """Modelo con todas las cámaras ubicadas desde el arranque: posición del GPS y rumbo medido
    (afinado con el del gimbal cuando coincide). Devuelve también las poses de partida."""
    db = pycolmap.Database(str(base))
    rec = pycolmap.Reconstruction()
    for camara in db.read_all_cameras():
        rec.add_camera(camara)
    for rig in db.read_all_rigs():
        rec.add_rig(rig)
    imagenes = {im.image_id: im for im in db.read_all_images()}
    previas = {i: db.read_pose_prior(i) for i in imagenes if db.exists_pose_prior(i)}
    nombre_a_id = {im.name: i for i, im in imagenes.items()}
    pares = [tuple(nombre_a_id[n] for n in linea.split()) for linea in pares_txt.read_text(encoding="utf-8").splitlines()]
    medidos = rumbos_medidos(db, previas, pares)
    poses: dict[int, pycolmap.Rigid3d] = {}
    invertidos = 0
    for frame in db.read_all_frames():
        imagen = imagenes[next(iter(frame.data_ids)).id]
        if imagen.image_id not in previas:
            continue
        xmp = leer_xmp(fotos / imagen.name)
        gimbal = float(xmp.get("GimbalYawDegree", 0))
        rumbo = gimbal
        if imagen.image_id in medidos:
            # El gimbal es más preciso: se usa si coincide con lo medido (o invertido 180°).
            mejor = min((gimbal, gimbal + 180), key=lambda c: diferencia_angular(c, medidos[imagen.image_id]))
            rumbo = mejor if diferencia_angular(mejor, medidos[imagen.image_id]) < 25 else medidos[imagen.image_id]
            invertidos += mejor != gimbal
        R = rotacion_camara(rumbo, float(xmp.get("GimbalPitchDegree", -90)))
        pose = pycolmap.Rigid3d(pycolmap.Rotation3d(R), -R @ np.array(previas[imagen.image_id].position))
        frame.rig_from_world = pose
        poses[frame.frame_id] = pose
        rec.add_frame(frame)
        imagen.frame_id = frame.frame_id
        rec.add_image(imagen)
        registrar_frame(rec, frame.frame_id)
    db.close()
    reloj.etapa(f"cámaras ubicadas por GPS y rumbo medido ({rec.num_reg_images()} fotos; gimbal invertido en {invertidos})")
    return rec, poses


def triangular_sobre_poses(rec, base: Path, fotos: Path, salida: Path, error_px: float, angulo: float):
    opciones = pycolmap.IncrementalPipelineOptions()
    opciones.triangulation.create_max_angle_error = angulo
    opciones.triangulation.continue_max_angle_error = angulo
    opciones.triangulation.merge_max_reproj_error = error_px
    opciones.triangulation.complete_max_reproj_error = error_px
    opciones.mapper.filter_max_reproj_error = error_px
    salida.mkdir(parents=True, exist_ok=True)
    return pycolmap.triangulate_points(rec, str(base), str(fotos), str(salida), clear_points=True, options=opciones, refine_intrinsics=False)


def reponer_sueltas(rec: pycolmap.Reconstruction, poses: dict, reloj: Reloj) -> None:
    """Fotos con muy pocos puntos (giros, bordes) quedan sueltas en el ajuste y se desvían:
    vuelven a la posición del GPS y al rumbo de partida."""
    repuestas = 0
    for imagen in rec.images.values():
        vistos = sum(1 for p in imagen.points2D if p.has_point3D())
        if vistos < MIN_PUNTOS and imagen.frame_id in poses:
            rec.frame(imagen.frame_id).rig_from_world = poses[imagen.frame_id]
            repuestas += 1
    reloj.etapa(f"fotos con menos de {MIN_PUNTOS} puntos devueltas al GPS: {repuestas}")


def aerotriangular_global(base: Path, fotos: Path, trabajo: Path, reloj: Reloj):
    """Cámaras ubicadas por GPS y rumbo, una triangulación y un ajuste corto con el GPS como
    restricción. En 2 RUTA: 63 s contra 287 s del método incremental, y sin curvatura."""
    rec, poses = armar_modelo(base, fotos, trabajo / "pares.txt", reloj)
    rec = triangular_sobre_poses(rec, base, fotos, trabajo / "sfm" / "triangulado", error_px=16.0, angulo=4.0)
    reloj.etapa(f"triangulación sobre las poses ({rec.num_points3D()} puntos)")
    ajustar_con_gps(rec, base, reloj, vueltas=1, iteraciones=25)
    reponer_sueltas(rec, poses, reloj)
    return rec


def cam_desde_mundo(imagen) -> pycolmap.Rigid3d:
    valor = imagen.cam_from_world
    return valor() if callable(valor) else valor


def georreferenciar(rec: pycolmap.Reconstruction, posiciones, epsg: int, reloj: Reloj):
    """Lleva el modelo a UTM (con un origen local para no perder precisión) usando el .MRK."""
    a_utm = Transformer.from_crs(4326, epsg, always_xy=True)
    nombres, destinos = [], []
    for imagen in rec.images.values():
        if imagen.name not in posiciones:
            continue
        lat, lon, alt = posiciones[imagen.name]
        este, norte = a_utm.transform(lon, lat)
        nombres.append(imagen.name)
        destinos.append((este, norte, alt))
    destinos = np.array(destinos, dtype=np.float64)
    origen = np.array([destinos[:, 0].mean(), destinos[:, 1].mean(), 0.0])
    ransac = pycolmap.RANSACOptions()
    ransac.max_error = 3.0  # metros: el .MRK de este vuelo no tiene RTK fijo
    sim = pycolmap.align_reconstruction_to_locations(rec, nombres, destinos - origen, 3, ransac)
    if sim is None:
        raise ErrorSurco("No se pudo ubicar el mapa con el GPS de las fotos.")
    rec.transform(sim)
    reloj.etapa(f"georreferencia ({len(nombres)} fotos con posición, escala {sim.scale:.3f})")
    return origen


# --- suelo ---------------------------------------------------------------------------------


def modelar_suelo(rec: pycolmap.Reconstruction, celda: float, reloj: Reloj):
    """Superficie suave: mediana de alturas por celda, huecos rellenados y suavizada."""
    puntos = np.array([p.xyz for p in rec.points3D.values() if p.track.length() >= 3], dtype=np.float64)
    x0, y0 = puntos[:, 0].min() - 20, puntos[:, 1].min() - 20
    x1, y1 = puntos[:, 0].max() + 20, puntos[:, 1].max() + 20
    ancho, alto = int(math.ceil((x1 - x0) / celda)), int(math.ceil((y1 - y0) / celda))
    col = ((puntos[:, 0] - x0) / celda).astype(int)
    fila = ((y1 - puntos[:, 1]) / celda).astype(int)
    alturas = np.full((alto, ancho), np.nan)
    orden = np.lexsort((puntos[:, 2], fila * ancho + col))
    claves = (fila * ancho + col)[orden]
    zs = puntos[orden, 2]
    unicas, inicio, cuenta = np.unique(claves, return_index=True, return_counts=True)
    medianas = np.array([zs[i + c // 2] for i, c in zip(inicio, cuenta)])
    alturas.flat[unicas] = medianas
    # Rellenar huecos con la vecina más cercana (por dilatación) y suavizar.
    faltan = np.isnan(alturas)
    if faltan.all():
        raise ErrorSurco("No se pudo modelar el suelo: faltan puntos en común entre las fotos.")
    relleno = alturas.copy()
    while np.isnan(relleno).any():
        tmp = np.where(np.isnan(relleno), -1e9, relleno).astype(np.float32)
        dil = cv2.dilate(tmp, np.ones((3, 3), np.uint8))
        nuevos = np.isnan(relleno) & (dil > -1e8)
        relleno[nuevos] = dil[nuevos]
    suelo = cv2.GaussianBlur(relleno.astype(np.float32), (0, 0), sigmaX=2.0)
    reloj.etapa(f"suelo ({len(puntos)} puntos, grilla {ancho}x{alto} de {celda} m)")
    return suelo, (x0, y1, celda)


NODATA_DSM = -9999.0


def quitar_picos(
    alturas: np.ndarray, celda: float, sobre: float = 40.0, bajo: float = 12.0, ventana_m: float = 15.0
) -> tuple[np.ndarray, int]:
    """Celdas con una altura imposible respecto de su entorno (unos pocos puntos mal triangulados:
    en 2 RUTA, parches de 5 x 8 m a entre 15 y 145 m de la mediana, en otro lugar en cada corrida)
    pasan a vacío y después se rellenan con las vecinas. El entorno es la mediana de bloques de
    `ventana_m`, que un parche chico no mueve. Los límites no son iguales: un árbol de cortina o un
    silo puede subir 30 a 40 m sobre el lote (`sobre`), pero un pozo de más de 12 m (`bajo`) en un
    lote es casi siempre un error; un canal o una zanja (unos 3 a 5 m) se quedan. Devuelve la grilla
    limpia y cuántas celdas se descartaron."""
    paso = max(1, round(ventana_m / celda))
    alto, ancho = alturas.shape
    h, w = -(-alto // paso) * paso, -(-ancho // paso) * paso
    relleno = np.full((h, w), np.nan, np.float32)
    relleno[:alto, :ancho] = alturas
    bloques = relleno.reshape(h // paso, paso, w // paso, paso).transpose(0, 2, 1, 3).reshape(h // paso, w // paso, paso * paso)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        referencia = np.nanmedian(bloques, axis=2).astype(np.float32)
    sin_dato = np.isnan(referencia)
    if sin_dato.all():
        return alturas, 0
    referencia[sin_dato] = float(np.nanmedian(referencia))
    ref = cv2.resize(referencia, (w, h), interpolation=cv2.INTER_LINEAR)[:alto, :ancho]
    desvio = alturas - ref
    picos = (desvio > sobre) | (desvio < -bajo)  # NaN no compara: las celdas vacías quedan como están
    if not picos.any():
        return alturas, 0
    limpia = alturas.copy()
    limpia[picos] = np.nan
    return limpia, int(picos.sum())


def superficie(rec: pycolmap.Reconstruction, origen, epsg: int, salida: Path, reloj: Reloj, celda: float = 1.0) -> bool:
    """DSM con los puntos del modelo, como el de OpenDroneMap en fast-orthophoto (que también
    sale de los puntos dispersos): mediana de alturas por celda, huecos chicos rellenados con
    la vecina y sin dato lejos de los puntos. Alturas sobre el elipsoide, como el .MRK."""
    # Vistos en 3 fotos o más y sin el cuarto de error más alto. El error está en píxeles de la
    # foto entera (la búsqueda de puntos es sobre una achicada), así que un tope fijo no sirve.
    vistos = [p for p in rec.points3D.values() if p.track.length() >= 3]
    if len(vistos) < 100:
        return False
    tope = float(np.percentile([p.error for p in vistos], 75))
    puntos = np.array([p.xyz for p in vistos if p.error <= tope], dtype=np.float64)
    x0, y1 = puntos[:, 0].min(), puntos[:, 1].max()
    ancho = int(math.ceil((puntos[:, 0].max() - x0) / celda)) + 1
    alto = int(math.ceil((y1 - puntos[:, 1].min()) / celda)) + 1
    col = ((puntos[:, 0] - x0) / celda).astype(int)
    fila = ((y1 - puntos[:, 1]) / celda).astype(int)
    claves = fila * ancho + col
    orden = np.lexsort((puntos[:, 2], claves))
    unicas, inicio, cuenta = np.unique(claves[orden], return_index=True, return_counts=True)
    zs = puntos[orden, 2]
    alturas = np.full((alto, ancho), np.nan, np.float32)
    alturas.flat[unicas] = [zs[i + c // 2] for i, c in zip(inicio, cuenta)]
    alturas, descartadas = quitar_picos(alturas, celda)
    # Sin dato a más de 4 m del punto más cercano y conectado con el borde: fuera del vuelo no se
    # inventa relieve. Los huecos de adentro (agua, pasto parejo: sin puntos) se rellenan, como ODM.
    vacio = np.isnan(alturas).astype(np.uint8)
    lejos = (cv2.distanceTransform(vacio, cv2.DIST_L2, 5) * celda > 4.0).astype(np.uint8)
    borde = np.ones((alto + 2, ancho + 2), np.uint8)  # un marco "lejos" para arrancar el relleno
    borde[1:-1, 1:-1] = lejos
    cv2.floodFill(borde, None, (0, 0), 2)
    lejos = borde[1:-1, 1:-1] == 2
    relleno = alturas.copy()
    while True:
        faltan = np.isnan(relleno)
        if not faltan.any():
            break
        tmp = np.where(faltan, -1e9, relleno).astype(np.float32)
        dil = cv2.dilate(tmp, np.ones((3, 3), np.uint8))
        nuevos = faltan & (dil > -1e8)
        relleno[nuevos] = dil[nuevos]
    relleno = np.where(np.isnan(relleno), np.nanmedian(alturas), relleno).astype(np.float32)
    dsm = cv2.GaussianBlur(cv2.medianBlur(relleno, 3), (0, 0), sigmaX=0.8) + origen[2]
    dsm[lejos] = NODATA_DSM
    perfil = dict(
        driver="GTiff", width=ancho, height=alto, count=1, dtype="float32", crs=f"EPSG:{epsg}", nodata=NODATA_DSM,
        transform=from_origin(origen[0] + x0, origen[1] + y1, celda, celda),
        tiled=True, blockxsize=256, blockysize=256, compress="deflate", predictor=3,
    )
    with rasterio.open(salida, "w", **perfil) as destino:
        destino.write(dsm, 1)
    extra = f", {descartadas} celdas atípicas descartadas" if descartadas else ""
    reloj.etapa(f"modelo de superficie {ancho}x{alto} a {celda:g} m ({len(puntos)} puntos{extra})")
    return True


def altura(suelo, geo, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    x0, y1, celda = geo
    mx = ((xs - x0) / celda - 0.5).astype(np.float32)
    my = ((y1 - ys) / celda - 0.5).astype(np.float32)
    return cv2.remap(suelo, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


# --- ortomosaico ---------------------------------------------------------------------------


def proyectar(rec, imagen, mundo: np.ndarray, margen: float = 0.0):
    """Puntos del mundo (N, 3) → píxeles de la foto (N, 2) y si caen adentro de la foto."""
    camara = rec.cameras[imagen.camera_id]
    pose = cam_desde_mundo(imagen)
    enc = (pose.rotation.matrix() @ mundo.T).T + pose.translation
    delante = enc[:, 2] > 0
    pix = np.full((len(enc), 2), -1.0)
    if delante.any():
        pix[delante] = camara.img_from_cam(enc[delante])
    mx, my = camara.width * margen, camara.height * margen
    dentro = (
        delante
        & (pix[:, 0] >= mx)
        & (pix[:, 1] >= my)
        & (pix[:, 0] < camara.width - 1 - mx)
        & (pix[:, 1] < camara.height - 1 - my)
    )
    return pix, dentro


def repartir(rec, imagenes, suelo, geo, caja, gruesa: float, reloj: Reloj):
    """Cada lugar va a la foto más vertical **entre las que lo ven**: así no quedan huecos en los
    bordes. Lo que ninguna foto ve queda en -1 (transparente). Devuelve también, por foto, los
    lugares que ve y dónde caen en la foto (para igualar el brillo)."""
    x0, y0, x1, y1 = caja
    ga, gh = int(math.ceil((x1 - x0) / gruesa)), int(math.ceil((y1 - y0) / gruesa))
    mejor = np.full((gh, ga), np.inf, np.float32)
    asignada = np.full((gh, ga), -1, np.int16)
    suelo_medio = float(np.median(suelo))
    vistas: list[tuple[np.ndarray, np.ndarray]] = []
    for indice, imagen in enumerate(imagenes):
        camara = rec.cameras[imagen.camera_id]
        centro = imagen.projection_center()
        altura_vuelo = max(10.0, centro[2] - suelo_medio)
        radio = 1.3 * altura_vuelo * max(camara.width, camara.height) / (2 * camara.focal_length_x)
        c0 = max(0, int((centro[0] - radio - x0) / gruesa))
        c1 = min(ga, int((centro[0] + radio - x0) / gruesa) + 1)
        f0 = max(0, int((y1 - (centro[1] + radio)) / gruesa))
        f1 = min(gh, int((y1 - (centro[1] - radio)) / gruesa) + 1)
        if c0 >= c1 or f0 >= f1:
            vistas.append((np.empty(0, np.int64), np.empty((0, 2))))
            continue
        xs = x0 + (np.arange(c0, c1) + 0.5) * gruesa
        ys = y1 - (np.arange(f0, f1) + 0.5) * gruesa
        mx, my = np.meshgrid(xs, ys)
        mz = altura(suelo, geo, mx, my)
        pix, dentro = proyectar(rec, imagen, np.stack([mx.ravel(), my.ravel(), mz.ravel()], axis=1), margen=0.01)
        dentro = dentro.reshape(mx.shape)
        d = ((mx - centro[0]) ** 2 + (my - centro[1]) ** 2).astype(np.float32)
        ventana_mejor = mejor[f0:f1, c0:c1]
        ventana_asignada = asignada[f0:f1, c0:c1]
        # Solo vista casi vertical: más de ~35° de costado deforma y deja bordes serruchados.
        dentro &= d < (0.7 * altura_vuelo) ** 2
        gana = dentro & (d < ventana_mejor)
        ventana_mejor[gana] = d[gana]
        ventana_asignada[gana] = indice
        filas, cols = np.nonzero(dentro)
        vistas.append(((filas + f0) * ga + (cols + c0), pix.reshape(mx.shape + (2,))[dentro]))
    sin_foto = (asignada < 0).mean() * 100
    reloj.etapa(f"reparto entre fotos que ven cada lugar (grilla {ga}x{gh}, sin foto: {sin_foto:.0f} %)")
    return asignada, vistas, (ga, gh)


HILOS = os.cpu_count() or 4


def viñeteo(fotos: Path, imagenes, reloj: Reloj):
    """Cuánto oscurece la lente hacia las esquinas: el promedio de todas las fotos, suavizado.
    El suelo cambia de foto a foto y se compensa; lo que queda es la caída de la lente.
    Devuelve también las fotos a 1/8, para no volver a leerlas al igualar el brillo."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(HILOS) as hilos:
        chicas = list(hilos.map(lambda im: cv2.imread(str(fotos / im.name), cv2.IMREAD_REDUCED_COLOR_8), imagenes))
    suma = np.zeros(chicas[0].shape, np.float64)
    for chica in chicas:
        suma += chica
    promedio = cv2.GaussianBlur((suma / len(chicas)).astype(np.float32), (0, 0), sigmaX=suma.shape[1] / 20)
    alto, ancho = promedio.shape[:2]
    centro = promedio[alto * 2 // 5 : alto * 3 // 5, ancho * 2 // 5 : ancho * 3 // 5].mean(axis=(0, 1))
    plano = np.clip(promedio / centro, 0.4, 1.2).astype(np.float32)
    reloj.etapa(f"viñeteo de la lente (esquinas al {plano[:alto // 10, :ancho // 10].mean() * 100:.0f} % del centro)")
    return plano, chicas  # BGR, a 1/8 de la foto


def igualar_brillo(imagenes, vistas, chicas, plano, reloj: Reloj, paso: int = 4, vecinas: int = 15) -> np.ndarray:
    """Ganancia por foto y por canal para que las fotos coincidan donde se superponen
    (mínimos cuadrados sobre el logaritmo de los colores, tirando suavemente hacia 1)."""
    n = len(imagenes)
    muestras = []
    for indice in range(n):
        celdas, pix = vistas[indice]
        elegidas = celdas % paso == 0  # una de cada `paso` celdas, la misma para todas las fotos
        celdas, pix = celdas[elegidas], pix[elegidas]
        chica = cv2.blur(chicas[indice], (5, 5)).astype(np.float32) / cv2.resize(plano, (chicas[indice].shape[1], chicas[indice].shape[0]))
        u = np.clip((pix[:, 0] / 8).astype(int), 0, chica.shape[1] - 1)
        v = np.clip((pix[:, 1] / 8).astype(int), 0, chica.shape[0] - 1)
        colores = np.log(chica[v, u][:, ::-1] + 1.0)  # BGR → RGB, sin ceros para el logaritmo
        orden = np.argsort(celdas)
        muestras.append((celdas[orden], colores[orden]))
    centros = np.array([im.projection_center()[:2] for im in imagenes])
    filas, valores, pesos = [], [], []
    vistos = set()
    for a in range(n):
        for b in np.argsort(((centros - centros[a]) ** 2).sum(axis=1))[1 : vecinas + 1]:
            par = (min(a, int(b)), max(a, int(b)))
            if par in vistos:
                continue
            vistos.add(par)
            (ca, la), (cb, lb) = muestras[par[0]], muestras[par[1]]
            _, ia, ib = np.intersect1d(ca, cb, assume_unique=True, return_indices=True)
            if len(ia) < 20:
                continue
            fila = np.zeros(n)
            fila[par[0]], fila[par[1]] = 1.0, -1.0
            filas.append(fila)
            # g_a · c_a = g_b · c_b  →  log g_a − log g_b = log c_b − log c_a
            valores.append((lb[ib] - la[ia]).mean(axis=0))
            pesos.append(math.sqrt(len(ia)))
    if not filas:
        return np.ones((n, 3))
    pesos = np.array(pesos)
    previo = math.sqrt(pesos.mean()) * 1.0  # tira hacia 1: que no se acumule de foto en foto
    A = np.vstack([np.array(filas) * pesos[:, None], np.eye(n) * previo])
    B = np.vstack([np.array(valores) * pesos[:, None], np.zeros((n, 3))])
    log_ganancia, *_ = np.linalg.lstsq(A, B, rcond=None)
    ganancia = np.clip(np.exp(log_ganancia), 0.7, 1.4)
    reloj.etapa(f"brillo igualado ({len(filas)} pares de fotos; ganancias {ganancia.min():.2f} a {ganancia.max():.2f})")
    return ganancia


def pintar_fundido(rec, fotos: Path, imagenes, asignada, vistas, ganancia, plano, suelo, geo, caja, gruesa, res, perfil, salida: Path, trabajo: Path, reloj: Reloj, fundido_m: float = 3.0) -> None:
    """Cada foto pinta su zona con peso 1 y sigue fundido_m metros dentro de las vecinas con un
    peso que baja hasta 0: las costuras quedan como transiciones suaves y no como cortes.
    Las fotos se proyectan en varios hilos; la suma al mapa se hace en este."""
    from concurrent.futures import ThreadPoolExecutor

    x0, y0, x1, y1 = caja
    gh, ga = asignada.shape
    ancho, alto = perfil["width"], perfil["height"]
    escala = gruesa / res
    margen = int(math.ceil(fundido_m / gruesa))
    suma = np.lib.format.open_memmap(trabajo / "suma.npy", mode="w+", dtype=np.float32, shape=(3, alto, ancho))
    peso_total = np.lib.format.open_memmap(trabajo / "peso.npy", mode="w+", dtype=np.float32, shape=(alto, ancho))

    def proyectar_foto(indice: int):
        imagen = imagenes[indice]
        filas, cols = np.nonzero(asignada == indice)
        if filas.size == 0:
            return None
        gf0, gf1 = max(0, filas.min() - margen), min(gh, filas.max() + 1 + margen)
        gc0, gc1 = max(0, cols.min() - margen), min(ga, cols.max() + 1 + margen)
        propia = (asignada[gf0:gf1, gc0:gc1] == indice).astype(np.uint8)
        distancia = cv2.distanceTransform(1 - propia, cv2.DIST_L2, 5) * gruesa  # metros fuera de su zona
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
        mz = altura(suelo, geo, mx, my)
        pix, dentro_foto = proyectar(rec, imagen, np.stack([mx[usar], my[usar], mz[usar]], axis=1))
        foto = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_COLOR)
        mapa_x = np.full(usar.shape, -1, np.float32)
        mapa_y = np.full(usar.shape, -1, np.float32)
        mapa_x[usar], mapa_y[usar] = pix[:, 0] - 0.5, pix[:, 1] - 0.5
        color = cv2.remap(foto, mapa_x, mapa_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        # La corrección de la lente, solo sobre lo que se usa (el plano a 1/8 es suave).
        lente = cv2.remap(plano, mapa_x / 8, mapa_y / 8, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        valido = np.zeros(usar.shape, bool)
        valido[usar] = dentro_foto
        w = np.where(valido, peso, 0.0).astype(np.float32)
        aporte = np.empty((3,) + w.shape, np.float32)
        for banda, canal in ((0, 2), (1, 1), (2, 0)):
            aporte[banda] = color[..., canal] / np.maximum(lente[..., canal], 0.05) * ganancia[indice, banda] * w
        return f0, f1, c0, c1, aporte, w

    with ThreadPoolExecutor(HILOS) as hilos:
        for inicio in range(0, len(imagenes), HILOS * 2):  # de a tandas, para no llenar la memoria
            for resultado in hilos.map(proyectar_foto, range(inicio, min(len(imagenes), inicio + HILOS * 2))):
                if resultado is None:
                    continue
                f0, f1, c0, c1, aporte, w = resultado
                suma[:, f0:f1, c0:c1] += aporte
                peso_total[f0:f1, c0:c1] += w
    reloj.etapa(f"fotos fundidas en las costuras ({fundido_m:.0f} m, {HILOS} hilos)")

    with rasterio.open(salida, "w", **perfil) as destino:
        destino.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
        bloque = 2048
        for f0 in range(0, alto, bloque):
            f1 = min(alto, f0 + bloque)
            w = np.asarray(peso_total[f0:f1])
            hay = w > 0.01
            datos = np.zeros((4, f1 - f0, ancho), np.uint8)
            for banda in range(3):
                datos[banda][hay] = np.clip(np.asarray(suma[banda, f0:f1])[hay] / w[hay], 0, 255).astype(np.uint8)
            datos[3][hay] = 255
            destino.write(datos, window=Window(0, f0, ancho, f1 - f0))
        reloj.etapa(f"ortomosaico {ancho}x{alto} a {res * 100:.1f} cm")
        destino.build_overviews([2, 4, 8, 16, 32], Resampling.average)
        reloj.etapa("pirámides")
    del suma, peso_total
    for nombre in ("suma.npy", "peso.npy"):
        try:
            (trabajo / nombre).unlink(missing_ok=True)
        except PermissionError:
            pass  # Windows lo libera al terminar; se pisa en la próxima corrida


def ortomosaico(rec, fotos: Path, suelo, geo, origen, epsg: int, res: float, salida: Path, reloj: Reloj, trabajo: Path, fundir: bool = True) -> None:
    imagenes = sorted(rec.images.values(), key=lambda im: im.name)
    puntos = np.array([p.xyz for p in rec.points3D.values() if p.track.length() >= 3])
    x0, y0 = puntos[:, 0].min(), puntos[:, 1].min()
    x1, y1 = puntos[:, 0].max(), puntos[:, 1].max()
    ancho, alto = int(math.ceil((x1 - x0) / res)), int(math.ceil((y1 - y0) / res))
    gruesa = 0.5
    asignada, vistas, (ga, gh) = repartir(rec, imagenes, suelo, geo, (x0, y0, x1, y1), gruesa, reloj)
    plano, chicas = viñeteo(fotos, imagenes, reloj)
    ganancia = igualar_brillo(imagenes, vistas, chicas, plano, reloj)
    del chicas

    perfil = dict(
        driver="GTiff", width=ancho, height=alto, count=4, dtype="uint8", crs=f"EPSG:{epsg}",
        transform=from_origin(origen[0] + x0, origen[1] + y1, res, res),
        tiled=True, blockxsize=512, blockysize=512, compress="deflate", photometric="rgb", BIGTIFF="IF_SAFER",
    )
    if fundir:
        pintar_fundido(rec, fotos, imagenes, asignada, vistas, ganancia, plano, suelo, geo, (x0, y0, x1, y1), gruesa, res, perfil, salida, trabajo, reloj)
        return
    escala = gruesa / res
    plano_completo = None
    with rasterio.open(salida, "w+", **perfil) as destino:
        # La cuarta banda es transparencia (alfa), como en OpenDroneMap: sin esto la app la toma
        # como imagen opaca y lo que no tiene foto se ve negro.
        destino.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
        for indice, imagen in enumerate(imagenes):
            filas, cols = np.nonzero(asignada == indice)
            if filas.size == 0:
                continue
            c0, c1 = int(cols.min() * escala), int(math.ceil((cols.max() + 1) * escala))
            f0, f1 = int(filas.min() * escala), int(math.ceil((filas.max() + 1) * escala))
            c1, f1 = min(c1, ancho), min(f1, alto)
            ventana = Window(c0, f0, c1 - c0, f1 - f0)
            xs = x0 + (np.arange(c0, c1) + 0.5) * res
            ys = y1 - (np.arange(f0, f1) + 0.5) * res
            mx, my = np.meshgrid(xs, ys)
            mz = altura(suelo, geo, mx, my)
            mio = asignada[np.minimum((np.arange(f0, f1) / escala).astype(int), gh - 1)][
                :, np.minimum((np.arange(c0, c1) / escala).astype(int), ga - 1)
            ] == indice
            pix, dentro_foto = proyectar(rec, imagen, np.stack([mx[mio], my[mio], mz[mio]], axis=1))
            foto = cv2.imread(str(fotos / imagen.name), cv2.IMREAD_COLOR)
            if plano_completo is None or plano_completo.shape[:2] != foto.shape[:2]:
                plano_completo = cv2.resize(plano, (foto.shape[1], foto.shape[0]), interpolation=cv2.INTER_LINEAR)
            foto = np.clip(foto.astype(np.float32) / plano_completo, 0, 255).astype(np.uint8)
            mapa_x = np.full(mio.shape, -1, np.float32)
            mapa_y = np.full(mio.shape, -1, np.float32)
            mapa_x[mio], mapa_y[mio] = pix[:, 0] - 0.5, pix[:, 1] - 0.5
            color = cv2.remap(foto, mapa_x, mapa_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            dentro = np.zeros(mio.shape, bool)
            dentro[mio] = dentro_foto
            actual = destino.read(window=ventana)
            for banda, canal in ((0, 2), (1, 1), (2, 0)):
                corregido = np.clip(color[..., canal].astype(np.float32) * ganancia[indice, banda], 0, 255)
                actual[banda][dentro] = corregido.astype(np.uint8)[dentro]
            actual[3][dentro] = 255
            destino.write(actual, window=ventana)
        reloj.etapa(f"ortomosaico {ancho}x{alto} a {res * 100:.1f} cm")
        destino.build_overviews([2, 4, 8, 16, 32], Resampling.average)
        reloj.etapa("pirámides")


def gps_exif(ruta: Path) -> tuple[float, float, float] | None:
    from PIL import Image

    try:
        with Image.open(ruta) as foto:
            gps = foto.getexif().get_ifd(0x8825)
    except OSError:
        return None
    if not gps or 2 not in gps or 4 not in gps:
        return None

    def grados(valor, ref):
        numero = float(valor[0]) + float(valor[1]) / 60 + float(valor[2]) / 3600
        return -numero if ref in ("S", "W") else numero

    altura = float(gps.get(6, 0.0)) * (-1 if gps.get(5) == 1 else 1)
    return grados(gps[2], gps.get(1, "N")), grados(gps[4], gps.get(3, "E")), altura


def _mas_cercana(candidatas: list, gps: tuple[float, float, float]):
    """La entrada del .MRK que corresponde a la foto: la más cercana a su GPS (a menos de 50 m;
    el GPS de la foto y el del .MRK difieren en pocos metros)."""
    coseno = math.cos(math.radians(gps[0]))

    def metros(c):
        return math.hypot((c[0] - gps[0]) * 111320, (c[1] - gps[1]) * 111320 * coseno)

    mejor = min(candidatas, key=metros)
    return mejor if metros(mejor) < 50 else None


def leer_posiciones(carpeta: Path, nombres: list[str]) -> dict[str, tuple[float, float, float]]:
    """Foto → (lat, lon, altura): del .MRK de DJI si está (más preciso, con la altura elipsoidal),
    si no, del GPS que trae cada foto en el EXIF.

    El .MRK numera las fotos de cada vuelo desde 0001: con varios vuelos juntos (una carpeta por
    batería, o todo suelto en el Depósito) el número no alcanza y se elige la entrada más cercana
    al GPS de la foto. Antes se usaba la del último .MRK leído y en CAMPO 2027 (tres baterías)
    958 de 1690 fotos quedaban con la posición de otra, a hasta 1,2 km: el mosaico salía roto."""
    mrk = leer_mrk(carpeta)
    posiciones: dict[str, tuple[float, float, float]] = {}
    for nombre in nombres:
        m = NUMERO_RE.search(nombre)
        candidatas = mrk.get(int(m.group(1)), []) if m else []
        exif = None
        if len(candidatas) == 1:
            del_mrk = candidatas[0]
        elif candidatas:
            exif = gps_exif(carpeta / nombre)
            del_mrk = _mas_cercana(candidatas, exif) if exif else None
        else:
            del_mrk = None
        if del_mrk and del_mrk[2] is not None:
            posiciones[nombre] = del_mrk
            continue
        exif = exif or gps_exif(carpeta / nombre)
        if exif is None:
            continue
        if del_mrk:  # .MRK sin altura: posición del .MRK, altura del EXIF
            posiciones[nombre] = (del_mrk[0], del_mrk[1], exif[2])
        else:
            posiciones[nombre] = exif
    return posiciones


PRESETS = {
    # lado de la foto al buscar puntos, puntos por foto, vecinas y resolución en veces el GSD
    "rapido": dict(lado=1200, puntos=4000, vecinas=10, veces_gsd=2.4),
    "calidad": dict(lado=2000, puntos=8000, vecinas=12, veces_gsd=1.6),
}


class Ubicacion:
    """Cámaras ubicadas y georreferenciadas, con el suelo y el tamaño del píxel en el suelo."""

    def __init__(self, rec, origen, epsg, suelo, geo, gsd):
        self.rec, self.origen, self.epsg, self.suelo, self.geo, self.gsd = rec, origen, epsg, suelo, geo, gsd


def ubicar_camaras(fotos: Path, nombres: list[str], trabajo: Path, opciones: dict, reloj: Reloj,
                   posiciones=None, clave: str | None = None) -> Ubicacion:
    """GPS, puntos en común, cámaras ubicadas y ajustadas, georreferencia y suelo."""
    trabajo.mkdir(parents=True, exist_ok=True)
    reloj.fase(1, "Leyendo el GPS de las fotos…")
    posiciones = posiciones or leer_posiciones(fotos, nombres)
    if len(posiciones) < 3:
        raise ErrorSurco("Las fotos no traen GPS (ni un archivo .MRK del dron): no se puede ubicar el mapa.")
    lat, lon, _ = next(iter(posiciones.values()))
    epsg = epsg_utm(lat, lon)
    clave = clave or clave_camara(fotos, nombres[0])
    calibracion = leer_calibracion(clave)
    print(
        f"{len(nombres)} fotos, {len(posiciones)} con posición · cámara {clave} · "
        f"{'calibración guardada' if calibracion else 'sin calibrar todavía'}",
        flush=True,
    )
    reloj.fase(2, f"Buscando puntos en {len(nombres)} fotos…")
    rec, ajustado = triangular(
        fotos, nombres, trabajo, opciones["lado"], reloj, opciones["puntos"], opciones["vecinas"],
        posiciones=posiciones, epsg=epsg, flann=True, calibracion=calibracion,
    )
    if not ajustado:
        ajustar_con_gps(rec, trabajo / "base.db", reloj, vueltas=1 if calibracion else 2)
    if rec.num_reg_images() < 3:
        raise ErrorSurco("No se pudieron ubicar las fotos.")
    guardar_calibracion(clave, rec)
    reloj.fase(70, "Modelando el suelo…")
    origen = georreferenciar(rec, posiciones, epsg, reloj)
    suelo, geo = modelar_suelo(rec, 5.0, reloj)
    # Tamaño del píxel en el suelo (GSD): altura sobre el suelo / focal.
    camara = next(iter(rec.cameras.values()))
    alturas = [im.projection_center()[2] for im in rec.images.values()]
    gsd = max(0.005, (float(np.median(alturas)) - float(np.median(suelo))) / camara.focal_length_x)
    return Ubicacion(rec, origen, epsg, suelo, geo, gsd)


def resumen(nombres, ubicacion: Ubicacion, res: float, reloj: Reloj) -> dict:
    print(f"Listo en {reloj.total():.0f} s", flush=True)
    return {
        "fotos": len(nombres),
        "ubicadas": ubicacion.rec.num_reg_images(),
        "puntos": ubicacion.rec.num_points3D(),
        "resolucion_cm": round(res * 100, 1),
        "segundos": round(reloj.total()),
        "etapas": [(nombre, round(seg, 1)) for nombre, seg in reloj.etapas],
    }


def coser(fotos: Path, nombres: list[str], salida: Path, trabajo: Path, preset: str = "rapido", avisar=None) -> dict:
    """Arma el ortomosaico RGB de `nombres` (dentro de `fotos`) en `salida` (GeoTIFF RGBA).
    `avisar(porcentaje, texto)` recibe el avance. Devuelve un resumen del vuelo."""
    opciones = PRESETS.get(preset, PRESETS["rapido"])
    reloj = Reloj(avisar)
    u = ubicar_camaras(fotos, nombres, trabajo, opciones, reloj)
    res = round(u.gsd * opciones["veces_gsd"], 4)
    reloj.fase(74, f"Armando el ortomosaico a {res * 100:.1f} cm…")
    ortomosaico(u.rec, fotos, u.suelo, u.geo, u.origen, u.epsg, res, salida, reloj, trabajo, fundir=True)
    reloj.fase(97, "Armando el modelo de superficie…")
    con_dsm = superficie(u.rec, u.origen, u.epsg, salida.with_name("dsm.tif"), reloj)
    reloj.fase(99, "Ortomosaico listo")
    return {**resumen(nombres, u, res, reloj), "dsm": con_dsm}
