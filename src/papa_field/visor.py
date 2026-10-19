"""Mapa del lote: capas, zonas y dibujo, en Web Mercator como el MapCanvas de la web."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import sys
import queue
import threading
import tkinter as tk
from dataclasses import dataclass, field

import numpy as np
import shapely
from PIL import Image, ImageDraw, ImageTk
from rasterio.features import rasterize
from rasterio.transform import from_bounds
from shapely.geometry import shape

from papa_field import geo, render, teselas
from papa_field.widgets import FUENTE, tam_letra

FONDO = (16, 20, 16, 255)
# Colores y opacidades de zonas de MapCanvas.tsx (zones-fill / zones-line).
RELLENO = {"boundary": 0.05, "exclusion": 0.35, "still_green": 0.45, "vari_class": 0.4, "draft": 0.22}
BORDE = {"boundary": "#ffffff", "exclusion": "#f97316", "still_green": "#22c55e", "draft": "#ffffff"}
CERRAR_PX = 12
# Las zonas de clase llegan con miles de manchas: se pasan a imagen una vez, con este lado máximo,
# y cada vista recorta esa imagen. Lote, exclusiones y anotaciones se dibujan como vectores.
RASTERIZADAS = {"vari_class", "still_green"}
GRILLA_LADO = 4096
GRILLA_RES_MIN = 0.2
_SIN_CAMBIO = object()


@dataclass
class CapaVista:
    kind: str
    path: str
    estilo: render.Estilo
    opacidad: float = 1.0
    opciones: dict = field(default_factory=dict)


@dataclass
class _Pedido:
    caja: tuple[float, float, float, float]
    ancho: int
    alto: int
    capas: tuple[tuple[str, tuple[int, ...]], ...]
    satelital: bool
    zonas: tuple = ()
    seleccion: str | None = None


class Visor:
    def __init__(self, padre: tk.Misc, al_dibujar, al_medir=None, fondo: str = "#101410") -> None:
        self.canvas = tk.Canvas(padre, bg=fondo, highlightthickness=0, cursor="fleur")
        self.al_dibujar = al_dibujar
        self.al_medir = al_medir or (lambda _texto: None)
        self.herramienta = "pan"
        # Como MapCanvas.tsx: con "Mover", un clic elige la zona de abajo (o ninguna) y la zona
        # elegida muestra sus vértices para arrastrarlos o sumar uno en el medio de un lado.
        self.al_elegir = lambda _zone_id: None
        self.al_editar = lambda _zone_id, _geojson: None
        self._vertice: int | None = None  # índice del vértice que se arrastra
        self._edicion: list[tuple[float, float]] | None = None  # anillo mientras se arrastra
        self._clic: tuple[int, int] | None = None  # dónde se apretó, para distinguir clic de arrastre
        self.capas: list[CapaVista] = []
        self.zonas: list[dict] = []
        self.puntos: list[dict] = []
        self.seleccion: str | None = None
        self.satelital = True
        self.cx = 0.0
        self.cy = 0.0
        self.res = 1.0
        self._ajustado = False
        self._pendiente_ajuste: tuple[float, float, float, float] | None = None
        self._lecturas: dict[str, render.Lectura] = {}
        self._base: Image.Image | None = None
        self._clave_datos = None
        self._foto = None
        self._imagen: Image.Image | None = None
        self._arrastre = None
        self._puntos: list[tuple[float, float]] = []  # lon/lat del polígono en curso
        self._inicio = None  # lon/lat de rectángulo o centro de círculo
        self._cursor = None
        self._cola: queue.Queue = queue.Queue()
        self._pedido: _Pedido | None = None
        self._evento = threading.Event()
        self._despues = None
        self._zonas_merc: dict[str, list[list[np.ndarray]]] = {}
        self._zonas_img: Image.Image | None = None
        self._cache_lecturas: dict = {}
        self._grilla_clave = None
        self._grilla = None
        # El mapa satelital se baja en su propio hilo desde que se pide la vista, en paralelo con
        # la lectura de las capas: antes empezaba recién después de leerlas y el fondo tardaba.
        self._evento_base = threading.Event()
        self._bloqueo_base = threading.Lock()
        self._base_lista: tuple | None = None  # (pedido, imagen) del último fondo completo
        self._grilla_armando: str | None = None  # clave de la imagen de zonas que se está armando
        threading.Thread(target=self._trabajar, daemon=True).start()
        threading.Thread(target=self._trabajar_base, daemon=True).start()

        c = self.canvas
        c.bind("<Configure>", lambda _e: self._al_cambiar_tamano())
        c.bind("<ButtonPress-1>", self._pulsar)
        c.bind("<B1-Motion>", self._mover)
        c.bind("<ButtonRelease-1>", self._soltar)
        c.bind("<Double-Button-1>", self._doble)
        c.bind("<Motion>", self._sobre)
        c.bind("<MouseWheel>", self._rueda)
        c.bind("<Escape>", lambda _e: self.cancelar_dibujo())
        c.after(40, self._atender)

    # --- estado ---------------------------------------------------------------------

    def set_capas(self, capas: list[CapaVista]) -> None:
        anterior = [(capa.path, capa.estilo.bidx) for capa in self.capas]
        self.capas = capas
        if anterior != [(capa.path, capa.estilo.bidx) for capa in capas]:
            self._pedir()
        else:
            self._componer()

    def set_zonas(self, zonas: list[dict], seleccion: str | None = None) -> None:
        self.zonas = zonas
        self.seleccion = seleccion
        self._pedir()

    def set_puntos(self, puntos: list[dict]) -> None:
        """Puntos de muestreo: lon, lat y color de su zona."""
        self.puntos = puntos
        self._dibujar_vectores()

    def set_satelital(self, valor: bool) -> None:
        if valor != self.satelital:
            self.satelital = valor
            self._pedir()

    def set_herramienta(self, herramienta: str) -> None:
        self.cancelar_dibujo()
        self.herramienta = herramienta
        self.canvas.configure(cursor="fleur" if herramienta == "pan" else "crosshair")
        self.canvas.focus_set()

    def ajustar(self, caja: tuple[float, float, float, float], margen_px: int = 48) -> None:
        """fitBounds con padding 48, como la web al abrir el ortomosaico."""
        ancho, alto = self._tamano()
        if ancho < 20 or alto < 20:
            self._pendiente_ajuste = caja
            return
        self._pendiente_ajuste = None
        self.cx = (caja[0] + caja[2]) / 2
        self.cy = (caja[1] + caja[3]) / 2
        self.res = max(
            (caja[2] - caja[0]) / max(1, ancho - 2 * margen_px),
            (caja[3] - caja[1]) / max(1, alto - 2 * margen_px),
            0.005,
        )
        self._ajustado = True
        self._pedir()

    @property
    def ajustado(self) -> bool:
        return self._ajustado

    def cancelar_dibujo(self) -> None:
        self._puntos = []
        self._inicio = None
        self._dibujar_vectores()
        self.al_medir("")

    def captura_png(self) -> bytes | None:
        if self._imagen is None:
            return None
        salida = io.BytesIO()
        self._imagen.convert("RGB").save(salida, format="PNG")
        return salida.getvalue()

    # --- coordenadas ----------------------------------------------------------------

    def _tamano(self) -> tuple[int, int]:
        return self.canvas.winfo_width(), self.canvas.winfo_height()

    def _caja(self) -> tuple[float, float, float, float]:
        ancho, alto = self._tamano()
        return (
            self.cx - ancho / 2 * self.res,
            self.cy - alto / 2 * self.res,
            self.cx + ancho / 2 * self.res,
            self.cy + alto / 2 * self.res,
        )

    def a_pantalla(self, x: float, y: float) -> tuple[float, float]:
        ancho, alto = self._tamano()
        return (x - self.cx) / self.res + ancho / 2, (self.cy - y) / self.res + alto / 2

    def a_mercator(self, px: float, py: float) -> tuple[float, float]:
        ancho, alto = self._tamano()
        return self.cx + (px - ancho / 2) * self.res, self.cy - (py - alto / 2) * self.res

    def a_lonlat(self, px: float, py: float) -> tuple[float, float]:
        return geo.a_wgs84(*self.a_mercator(px, py))

    def lonlat_a_pantalla(self, lon: float, lat: float) -> tuple[float, float]:
        return self.a_pantalla(*geo.a_mercator(lon, lat))

    # --- render ---------------------------------------------------------------------

    def _al_cambiar_tamano(self) -> None:
        if self._pendiente_ajuste is not None:
            self.ajustar(self._pendiente_ajuste)
        else:
            self._pedir()

    def refrescar(self) -> None:
        self._clave_datos = None
        self._pedir()

    def _pedir(self) -> None:
        if self._despues is not None:
            self.canvas.after_cancel(self._despues)
        self._despues = self.canvas.after(25, self._pedir_ya)

    def _pedir_ya(self) -> None:
        self._despues = None
        ancho, alto = self._tamano()
        if ancho < 20 or alto < 20:
            return
        pedido = _Pedido(
            self._caja(),
            ancho,
            alto,
            tuple((capa.path, capa.estilo.bidx) for capa in self.capas),
            self.satelital,
            tuple(self.zonas),
            self.seleccion,
        )
        self._pedido = pedido
        self._evento.set()
        if pedido.satelital:
            self._evento_base.set()

    def _trabajar(self) -> None:
        while True:
            self._evento.wait()
            self._evento.clear()
            pedido = self._pedido
            if pedido is None:
                continue
            vista = (pedido.caja, pedido.ancho, pedido.alto)
            lecturas = {}
            for path, bidx in pedido.capas:
                guardada = self._cache_lecturas.get((vista, path, bidx))
                if guardada is not None:
                    lecturas[path] = guardada
                    continue
                try:
                    lecturas[path] = render.leer(path, pedido.caja, pedido.ancho, pedido.alto, bidx)
                except Exception:  # noqa: BLE001 - una capa rota no frena el mapa
                    continue
                if self._pedido is not pedido:
                    break
            if self._pedido is not pedido:
                continue
            self._cache_lecturas = {(vista, path, bidx): lecturas[path] for path, bidx in pedido.capas if path in lecturas}
            # Pasar zonas de clase a imagen tarda unos segundos la primera vez: se arma en otro
            # hilo y, mientras, la vista sale con el fondo, las capas y el contorno del lote.
            pendiente = self._grilla_pendiente(pedido)
            if pendiente:
                self._armar_grilla(pedido)
            try:
                zonas = self._capa_zonas(pedido, con_clases=not pendiente)
            except Exception:  # noqa: BLE001 - sin zonas, el mapa se ve igual
                zonas = None
            if self._pedido is not pedido:
                continue
            self._cola.put(("capas", pedido, lecturas, self._fondo_para(pedido), zonas))

    def _fondo_para(self, pedido: _Pedido) -> Image.Image | None:
        """El fondo completo si el otro hilo ya lo bajó; si no, lo que haya en el disco."""
        if not pedido.satelital:
            return None
        with self._bloqueo_base:
            lista = self._base_lista
        if lista is not None and lista[0] is pedido:
            return lista[1]
        try:
            base, _faltan = teselas.componer(pedido.caja, pedido.ancho, pedido.alto, bajar=False)
        except Exception:  # noqa: BLE001 - sin fondo el mapa se ve igual; una falla acá mataba el hilo que dibuja
            logging.exception("No se pudo armar el mapa base")
            return None
        return base

    def _armar_grilla(self, pedido: _Pedido) -> None:
        clases = [zona for zona in pedido.zonas if (zona.get("role") or "annotation") in RASTERIZADAS]
        clave = self._clave_grilla(clases)
        if self._grilla_armando == clave:
            return
        self._grilla_armando = clave

        def armar():
            try:
                self._grilla_de(clases)
            except Exception:  # noqa: BLE001 - sin imagen de zonas, el mapa se ve igual
                logging.exception("No se pudieron pasar las zonas a imagen")
            finally:
                self._grilla_armando = None
            self._cola.put(("grilla", None, None, None, _SIN_CAMBIO))

        threading.Thread(target=armar, name="zonas-a-imagen", daemon=True).start()

    def _trabajar_base(self) -> None:
        while True:
            self._evento_base.wait()
            self._evento_base.clear()
            pedido = self._pedido
            if pedido is None or not pedido.satelital:
                continue
            try:
                base, _faltan = teselas.componer(pedido.caja, pedido.ancho, pedido.alto, bajar=True)
            except Exception:  # noqa: BLE001 - sin internet o una tesela rota: el mapa sigue sin fondo
                continue
            with self._bloqueo_base:
                self._base_lista = (pedido, base)
            if self._pedido is pedido:
                self._cola.put(("fondo", pedido, None, base, _SIN_CAMBIO))

    def _atender(self) -> None:
        try:
            while True:
                tipo, pedido, lecturas, base, zonas = self._cola.get_nowait()
                if tipo == "grilla":
                    self._pedir()  # misma vista: las capas salen de la caché, solo se suman las zonas
                    continue
                if pedido is not self._pedido:
                    continue
                if tipo == "fondo":
                    # Llegó el fondo completo: si las capas de esta vista ya están, se recompone;
                    # si no, el hilo de capas lo toma cuando termina.
                    if self._clave_datos == (pedido.caja, pedido.ancho, pedido.alto):
                        self._base = base
                        self._componer()
                    continue
                with self._bloqueo_base:
                    lista = self._base_lista
                if lista is not None and lista[0] is pedido:
                    base = lista[1]  # el fondo completo pudo llegar mientras se leían las capas
                self._lecturas = lecturas
                self._base = base
                if zonas is not _SIN_CAMBIO:
                    self._zonas_img = zonas
                self._clave_datos = (pedido.caja, pedido.ancho, pedido.alto)
                self._componer()
        except queue.Empty:
            pass
        if self.canvas.winfo_exists():
            self.canvas.after(40, self._atender)

    def _componer(self) -> None:
        if self._clave_datos is None:
            return
        caja, ancho, alto = self._clave_datos
        if self._base is not None:
            imagen = self._base.convert("RGBA")
        else:
            imagen = Image.new("RGBA", (ancho, alto), FONDO)
        for capa in self.capas:
            lectura = self._lecturas.get(capa.path)
            if lectura is None or capa.opacidad <= 0:
                continue
            rgba = render.colorear(lectura, capa.estilo, **capa.opciones)
            if capa.opacidad < 1:
                rgba[..., 3] = (rgba[..., 3].astype(np.float32) * capa.opacidad).astype(np.uint8)
            imagen = Image.alpha_composite(imagen, Image.fromarray(rgba, "RGBA"))
        if self._zonas_img is not None and self._zonas_img.size == imagen.size:
            imagen = Image.alpha_composite(imagen, self._zonas_img)
        self._imagen = imagen
        self._foto = ImageTk.PhotoImage(imagen)
        c = self.canvas
        c.delete("mapa")
        dx, dy = self._desplazamiento(caja)
        c.create_image(dx, dy, image=self._foto, anchor="nw", tags="mapa")
        c.tag_lower("mapa")
        self._dibujar_vectores()

    def _desplazamiento(self, caja) -> tuple[float, float]:
        """Dónde va la imagen compuesta si la vista se movió desde que se pidió."""
        x, y = self.a_pantalla(caja[0], caja[3])
        return round(x), round(y)

    def _anillos(self, zona: dict) -> list[list[np.ndarray]]:
        clave = f"{zona['id']}|{hash(zona['geojson_texto'])}"
        if clave not in self._zonas_merc:
            geom = json.loads(zona["geojson_texto"])
            poligonos = geom["coordinates"] if geom.get("type") == "MultiPolygon" else [geom.get("coordinates") or []]
            salida = []
            for poligono in poligonos:
                anillos = []
                for anillo in poligono:
                    puntos = np.asarray(anillo, dtype=np.float64)
                    if puntos.ndim != 2 or len(puntos) < 3:
                        continue
                    xs, ys = geo._a_mercator().transform(puntos[:, 0], puntos[:, 1])
                    anillos.append(np.column_stack([xs, ys]))
                if anillos:
                    salida.append(anillos)
            self._zonas_merc[clave] = salida
        return self._zonas_merc[clave]

    def _capa_zonas(self, pedido: _Pedido, con_clases: bool = True) -> Image.Image | None:
        """Las zonas de la vista, en el hilo de fondo. Sin `con_clases`, solo las de vector."""
        if not pedido.zonas:
            return None
        caja, ancho, alto = pedido.caja, pedido.ancho, pedido.alto
        imagen = Image.new("RGBA", (ancho, alto), (0, 0, 0, 0))
        clases = [zona for zona in pedido.zonas if (zona.get("role") or "annotation") in RASTERIZADAS]
        if clases and con_clases:
            grilla = self._grilla_de(clases)
            if grilla is not None:
                caja_g, res_g, imagen_g = grilla
                recorte = imagen_g.transform(
                    (ancho, alto),
                    Image.Transform.EXTENT,
                    (
                        (caja[0] - caja_g[0]) / res_g,
                        (caja_g[3] - caja[3]) / res_g,
                        (caja[2] - caja_g[0]) / res_g,
                        (caja_g[3] - caja[1]) / res_g,
                    ),
                    resample=Image.Resampling.NEAREST,
                )
                imagen = Image.alpha_composite(imagen, recorte)
        res = (caja[2] - caja[0]) / max(1, ancho)
        for zona in pedido.zonas:
            rol = zona.get("role") or "annotation"
            if rol in RASTERIZADAS:
                continue
            relleno = _rgb(zona.get("color") or "#f472b6") + (int(255 * RELLENO.get(rol, 0.28)),)
            linea = _rgb(BORDE.get(rol, zona.get("color") or "#f472b6")) + (255,)
            grosor = 3 if rol == "boundary" else 2  # line-width de zones-line
            capa = Image.new("RGBA", (ancho, alto), (0, 0, 0, 0))
            dibujo = ImageDraw.Draw(capa)
            anillos_pantalla = []
            for poligono in self._anillos(zona):
                pantalla = [
                    [(float((x - caja[0]) / res), float((caja[3] - y) / res)) for x, y in anillo] for anillo in poligono
                ]
                if pantalla and len(pantalla[0]) >= 3:
                    anillos_pantalla.append(pantalla)
                    dibujo.polygon(pantalla[0], fill=relleno)
            # Los huecos se vacían después, para que una parte no tape el hueco de otra.
            for pantalla in anillos_pantalla:
                for interior in pantalla[1:]:
                    dibujo.polygon(interior, fill=(0, 0, 0, 0))
            for pantalla in anillos_pantalla:
                for anillo in pantalla:
                    dibujo.line(anillo + [anillo[0]], fill=linea, width=grosor)
            imagen = Image.alpha_composite(imagen, capa)
        return imagen

    @staticmethod
    def _clave_grilla(zonas) -> str:
        """Huella estable del contenido de las zonas (sirve también entre aperturas de la app)."""
        huella = hashlib.sha1()
        for zona in zonas:
            for valor in (zona["id"], zona.get("color") or "", zona.get("role") or "", zona["geojson_texto"]):
                huella.update(str(valor).encode("utf-8"))
                huella.update(b"\0")
        return f"{huella.hexdigest()}-{GRILLA_LADO}"

    def _grilla_pendiente(self, pedido: _Pedido) -> bool:
        clases = [zona for zona in pedido.zonas if (zona.get("role") or "annotation") in RASTERIZADAS]
        return bool(clases) and self._clave_grilla(clases) != self._grilla_clave

    def _grilla_de(self, zonas: list[dict]):
        """Zonas de clase pasadas a imagen en Web Mercator. Se rehace solo si cambian."""
        clave = self._clave_grilla(zonas)
        if clave == self._grilla_clave:
            return self._grilla
        guardada = _cache_grilla(clave)
        if guardada.is_file():
            try:
                with np.load(guardada) as datos:
                    caja = tuple(float(v) for v in datos["caja"])
                    self._grilla = (caja, float(datos["res"]), Image.fromarray(datos["rgba"], "RGBA"))
                self._grilla_clave = clave
                return self._grilla
            except (OSError, ValueError, KeyError):
                guardada.unlink(missing_ok=True)
        transformador = geo._a_mercator()

        def a_mercator(coords: np.ndarray) -> np.ndarray:
            xs, ys = transformador.transform(coords[:, 0], coords[:, 1])
            return np.column_stack([xs, ys])

        geoms = [shapely.transform(shape(json.loads(z["geojson_texto"])), a_mercator) for z in zonas]
        limites = np.array([g.bounds for g in geoms if not g.is_empty])
        if limites.size == 0:
            self._grilla_clave, self._grilla = clave, None
            return None
        caja = (limites[:, 0].min(), limites[:, 1].min(), limites[:, 2].max(), limites[:, 3].max())
        res = max((caja[2] - caja[0]) / GRILLA_LADO, (caja[3] - caja[1]) / GRILLA_LADO, GRILLA_RES_MIN)
        ancho = max(1, int(math.ceil((caja[2] - caja[0]) / res)))
        alto = max(1, int(math.ceil((caja[3] - caja[1]) / res)))
        caja = (caja[0], caja[3] - alto * res, caja[0] + ancho * res, caja[3])
        indice = rasterize(
            [(g, numero) for numero, g in enumerate(geoms, start=1) if not g.is_empty],
            out_shape=(alto, ancho),
            transform=from_bounds(*caja, ancho, alto),
            fill=0,
            dtype="uint16",
        )
        relleno = np.zeros((len(zonas) + 1, 4), np.uint8)
        linea = np.zeros((len(zonas) + 1, 4), np.uint8)
        for numero, zona in enumerate(zonas, start=1):
            rol = zona.get("role") or "vari_class"
            relleno[numero] = _rgb(zona.get("color") or "#f472b6") + (int(255 * RELLENO.get(rol, 0.4)),)
            linea[numero] = _rgb(BORDE.get(rol, zona.get("color") or "#f472b6")) + (255,)
        rgba = relleno[indice]
        borde = np.zeros(indice.shape, bool)
        borde[1:, :] |= indice[1:, :] != indice[:-1, :]
        borde[:-1, :] |= indice[:-1, :] != indice[1:, :]
        borde[:, 1:] |= indice[:, 1:] != indice[:, :-1]
        borde[:, :-1] |= indice[:, :-1] != indice[:, 1:]
        borde &= indice > 0
        rgba[borde] = linea[indice[borde]]
        self._grilla_clave = clave
        self._grilla = (caja, res, Image.fromarray(rgba, "RGBA"))
        try:
            guardada.parent.mkdir(parents=True, exist_ok=True)
            temporal = guardada.with_name(guardada.stem + ".tmp.npz")
            np.savez_compressed(temporal, rgba=rgba, caja=np.array(caja), res=np.array(res))
            temporal.replace(guardada)
        except OSError:
            pass
        return self._grilla

    # --- vectores encima (dibujo en curso, escala) ----------------------------------

    def _dibujar_vectores(self) -> None:
        c = self.canvas
        c.delete("dibujo")
        for punto in self.puntos:
            x, y = self.lonlat_a_pantalla(punto["lon"], punto["lat"])
            c.create_oval(x - 6, y - 6, x + 6, y + 6, fill=punto.get("color") or "#ffffff", outline="#ffffff", width=2, tags="dibujo")
        amarillo = "#f472b6"
        anillo = self._anillo_editable()
        if anillo:
            pantalla = [self.lonlat_a_pantalla(*punto) for punto in anillo]
            for (xa, ya), (xb, yb) in zip(pantalla, pantalla[1:] + pantalla[:1]):
                xm, ym = (xa + xb) / 2, (ya + yb) / 2
                c.create_oval(xm - 3, ym - 3, xm + 3, ym + 3, fill="#ffffff", outline="", stipple="gray50", tags="dibujo")
            for x, y in pantalla:
                c.create_oval(x - 5, y - 5, x + 5, y + 5, fill="#ffffff", outline=amarillo, width=2, tags="dibujo")
        if self._puntos:
            pantalla = [self.lonlat_a_pantalla(*punto) for punto in self._puntos]
            if self._cursor is not None:
                pantalla_cursor = pantalla + [self._cursor]
            else:
                pantalla_cursor = pantalla
            if len(pantalla_cursor) >= 2:
                c.create_line(*[v for p in pantalla_cursor for v in p], fill="#ffffff", width=2, tags="dibujo")
            for x, y in pantalla:
                c.create_oval(x - 5, y - 5, x + 5, y + 5, fill="#ffffff", outline=amarillo, width=2, tags="dibujo")
            puntos = list(self._puntos)
            if self._cursor is not None:
                puntos.append(self.a_lonlat(*self._cursor))
            for (a, b), (pa, pb) in zip(zip(puntos, puntos[1:]), zip(pantalla_cursor, pantalla_cursor[1:])):
                texto = geo.texto_metros(geo.geodesic_distance_m(a, b))
                self._etiqueta((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2, texto)
            if len(puntos) >= 3:
                self.al_medir(geo.texto_hectareas(_area(puntos)))
        if self._inicio is not None and self._cursor is not None:
            x0, y0 = self.lonlat_a_pantalla(*self._inicio)
            x1, y1 = self._cursor
            if self.herramienta == "rectangle":
                c.create_rectangle(x0, y0, x1, y1, outline="#ffffff", width=2, tags="dibujo")
                fin = self.a_lonlat(x1, y1)
                self.al_medir(geo.texto_hectareas(_area_geojson(geo.rectangulo(self._inicio, fin))))
            elif self.herramienta == "circle":
                radio = math.hypot(x1 - x0, y1 - y0)
                c.create_oval(x0 - radio, y0 - radio, x0 + radio, y0 + radio, outline="#ffffff", width=2, tags="dibujo")
                metros = geo.geodesic_distance_m(self._inicio, self.a_lonlat(x1, y1))
                self._etiqueta((x0 + x1) / 2, (y0 + y1) / 2, geo.texto_metros(metros))
                self.al_medir(geo.texto_hectareas(math.pi * metros * metros))
        self._escala()

    def _etiqueta(self, x: float, y: float, texto: str) -> None:
        c = self.canvas
        item = c.create_text(x, y, text=texto, fill="#ffffff", font=(FUENTE, tam_letra(9), "bold"), tags="dibujo")
        caja = c.bbox(item)
        if caja:
            fondo = c.create_rectangle(caja[0] - 4, caja[1] - 2, caja[2] + 4, caja[3] + 2, fill="#111113", outline="", tags="dibujo")
            c.tag_lower(fondo, item)

    def _escala(self) -> None:
        c = self.canvas
        ancho, alto = self._tamano()
        if ancho < 50:
            return
        lat = geo.a_wgs84(self.cx, self.cy)[1]
        metros_por_px = self.res * math.cos(math.radians(lat))
        objetivo = 110 * metros_por_px
        paso = 10 ** math.floor(math.log10(max(objetivo, 1e-6)))
        metros = paso
        for factor in (1, 2, 5, 10):
            if paso * factor <= objetivo:
                metros = paso * factor
        largo = metros / max(metros_por_px, 1e-9)
        x, y = 18, alto - 22
        c.create_rectangle(x - 6, y - 20, x + largo + 8, y + 8, fill="#101410", outline="", tags="dibujo")
        c.create_line(x, y, x + largo, y, fill="#f3f3f3", width=2, tags="dibujo")
        c.create_line(x, y - 5, x, y + 3, fill="#f3f3f3", width=2, tags="dibujo")
        c.create_line(x + largo, y - 5, x + largo, y + 3, fill="#f3f3f3", width=2, tags="dibujo")
        texto = f"{metros / 1000:g} km" if metros >= 1000 else f"{metros:g} m"
        c.create_text(x + largo / 2, y - 11, text=texto, fill="#f3f3f3", font=(FUENTE, tam_letra(9)), tags="dibujo")
        if self.satelital:
            c.create_text(ancho - 6, alto - 4, text="Esri", anchor="se", fill="#d4d4d8", font=(FUENTE, tam_letra(8)), tags="dibujo")

    # --- mouse ----------------------------------------------------------------------

    def _anillo_editable(self) -> list[tuple[float, float]]:
        """Anillo exterior (lon/lat, sin repetir el primero) de la zona elegida si es un polígono
        simple; las zonas de varias partes no se editan, como en la web."""
        if self._edicion is not None:
            return self._edicion
        if self.herramienta != "pan" or not self.seleccion or self._puntos:
            return []
        zona = next((z for z in self.zonas if z["id"] == self.seleccion), None)
        if zona is None:
            return []
        geom = json.loads(zona["geojson_texto"])
        if geom.get("type") != "Polygon" or not geom.get("coordinates"):
            return []
        anillo = [tuple(punto[:2]) for punto in geom["coordinates"][0]]
        if len(anillo) > 1 and anillo[0] == anillo[-1]:
            anillo = anillo[:-1]
        return anillo if len(anillo) >= 3 else []

    def _cerca(self, x: float, y: float, puntos, radio: float = 8.0) -> int | None:
        for indice, punto in enumerate(puntos):
            px, py = self.lonlat_a_pantalla(*punto)
            if math.hypot(x - px, y - py) <= radio:
                return indice
        return None

    def _zona_en(self, x: float, y: float) -> str | None:
        """La zona dibujada más arriba bajo el cursor (queryRenderedFeatures de zones-fill)."""
        from shapely.geometry import Point

        punto = Point(*self.a_lonlat(x, y))
        for zona in reversed(self.zonas):
            if zona["id"] == "borrador":
                continue
            try:
                if shape(json.loads(zona["geojson_texto"])).contains(punto):
                    return zona["id"]
            except (ValueError, TypeError, KeyError):
                continue
        return None

    def _pulsar(self, evento: tk.Event) -> None:
        self.canvas.focus_set()
        if self.herramienta == "pan":
            self._clic = (evento.x, evento.y)
            anillo = self._anillo_editable()
            indice = self._cerca(evento.x, evento.y, anillo) if anillo else None
            if indice is not None:
                self._vertice, self._edicion = indice, list(anillo)
                return
            self._arrastre = (evento.x, evento.y, self.cx, self.cy)
            return
        punto = self.a_lonlat(evento.x, evento.y)
        if self.herramienta == "polygon":
            if len(self._puntos) >= 3:
                x0, y0 = self.lonlat_a_pantalla(*self._puntos[0])
                if math.hypot(evento.x - x0, evento.y - y0) <= CERRAR_PX:
                    self._cerrar_poligono()
                    return
            self._puntos.append(punto)
            self._dibujar_vectores()
            return
        self._inicio = punto
        self._cursor = (evento.x, evento.y)

    def _mover(self, evento: tk.Event) -> None:
        if self._vertice is not None and self._edicion is not None:
            self._edicion[self._vertice] = self.a_lonlat(evento.x, evento.y)
            self._dibujar_vectores()
            return
        if self.herramienta == "pan" and self._arrastre is not None:
            x0, y0, cx, cy = self._arrastre
            self.cx = cx - (evento.x - x0) * self.res
            self.cy = cy + (evento.y - y0) * self.res
            self._reubicar()
            return
        if self._inicio is not None:
            self._cursor = (evento.x, evento.y)
            self._dibujar_vectores()

    def _reubicar(self) -> None:
        if self._clave_datos is not None:
            x, y = self._desplazamiento(self._clave_datos[0])
            self.canvas.coords("mapa", x, y)
        self._dibujar_vectores()
        self._pedir()

    def _soltar(self, evento: tk.Event) -> None:
        if self.herramienta == "pan":
            self._arrastre = None
            clic = self._clic is not None and math.hypot(evento.x - self._clic[0], evento.y - self._clic[1]) < 4
            self._clic = None
            if self._vertice is not None:
                anillo, self._vertice, self._edicion = self._edicion, None, None
                if not clic and anillo and len(anillo) >= 3 and self.seleccion:
                    self.al_editar(self.seleccion, _poligono(anillo))
                self._dibujar_vectores()
                return
            if not clic:
                return
            anillo = self._anillo_editable()
            if anillo and self.seleccion:
                medios = [
                    ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(anillo, anillo[1:] + anillo[:1])
                ]
                lado = self._cerca(evento.x, evento.y, medios)
                if lado is not None:
                    nuevo = list(anillo)
                    nuevo.insert(lado + 1, medios[lado])
                    self.al_editar(self.seleccion, _poligono(nuevo))
                    return
            self.al_elegir(self._zona_en(evento.x, evento.y))
            return
        if self._inicio is None:
            return
        inicio, self._inicio = self._inicio, None
        fin = self.a_lonlat(evento.x, evento.y)
        self._cursor = None
        if self.herramienta == "rectangle":
            x0, y0 = self.lonlat_a_pantalla(*inicio)
            if abs(evento.x - x0) < 4 and abs(evento.y - y0) < 4:
                self._dibujar_vectores()
                return
            geom = geo.rectangulo(inicio, fin)
            self._dibujar_vectores()
            self.al_dibujar(geom, "rectangle", None)
        elif self.herramienta == "circle":
            radio = geo.geodesic_distance_m(inicio, fin)
            self._dibujar_vectores()
            if radio >= 2:
                self.al_dibujar(geo.geodesic_circle(inicio, radio), "circle", radio)

    def _doble(self, _evento: tk.Event) -> None:
        if self.herramienta == "polygon" and len(self._puntos) >= 3:
            # El doble clic sumó un vértice repetido con el segundo clic.
            if len(self._puntos) >= 4:
                self._puntos.pop()
            self._cerrar_poligono()

    def _cerrar_poligono(self) -> None:
        puntos, self._puntos = self._puntos, []
        self._cursor = None
        self._dibujar_vectores()
        self.al_dibujar(geo.poligono(puntos), "polygon", None)

    def _sobre(self, evento: tk.Event) -> None:
        if self.herramienta == "polygon" and self._puntos:
            self._cursor = (evento.x, evento.y)
            self._dibujar_vectores()

    def _rueda(self, evento: tk.Event) -> None:
        if sys.platform == "darwin":
            # El trackpad manda muchos eventos chicos por gesto: zoom proporcional a cada uno.
            factor = 1.04 ** -max(-10, min(10, evento.delta))
        else:
            factor = 1 / 1.25 if evento.delta > 0 else 1.25
        mx, my = self.a_mercator(evento.x, evento.y)
        self.res = min(20000.0, max(0.005, self.res * factor))
        ancho, alto = self._tamano()
        self.cx = mx - (evento.x - ancho / 2) * self.res
        self.cy = my + (evento.y - alto / 2) * self.res
        self._escalar_vista_previa()
        self._pedir()

    def _escalar_vista_previa(self) -> None:
        """Mientras llega la lectura nueva, estira la imagen anterior."""
        if self._imagen is None or self._clave_datos is None:
            return
        caja, ancho, alto = self._clave_datos
        x0, y0 = self.a_pantalla(caja[0], caja[3])
        x1, y1 = self.a_pantalla(caja[2], caja[1])
        nuevo_ancho, nuevo_alto = int(x1 - x0), int(y1 - y0)
        if nuevo_ancho < 2 or nuevo_alto < 2 or nuevo_ancho > 8000 or nuevo_alto > 8000:
            return
        self._foto = ImageTk.PhotoImage(self._imagen.resize((nuevo_ancho, nuevo_alto), Image.Resampling.NEAREST))
        self.canvas.delete("mapa")
        self.canvas.create_image(x0, y0, image=self._foto, anchor="nw", tags="mapa")
        self.canvas.tag_lower("mapa")
        self._dibujar_vectores()


def _poligono(anillo: list[tuple[float, float]]) -> dict:
    puntos = [list(punto) for punto in anillo]
    return {"type": "Polygon", "coordinates": [puntos + [puntos[0]]]}


def _cache_grilla(clave: str):
    from papa_field.rutas import carpeta_datos

    return carpeta_datos() / "cache" / "zonas" / f"{clave}.npz"


def _rgb(color: str) -> tuple[int, int, int]:
    texto = color.lstrip("#")
    if len(texto) == 3:
        texto = "".join(ch * 2 for ch in texto)
    try:
        return int(texto[0:2], 16), int(texto[2:4], 16), int(texto[4:6], 16)
    except ValueError:
        return 244, 114, 182


def _area(puntos: list[tuple[float, float]]) -> float:
    return _area_geojson(geo.poligono(puntos))


def _area_geojson(geom: dict) -> float:
    from app.services.zonal import area_from_geojson

    return area_from_geojson(geom)[0]
