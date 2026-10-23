"""Espacio de trabajo de un proyecto. Sigue a ProjectWorkspace.tsx, LayerPanel.tsx,
Inspector.tsx y CultivoPanel.tsx de la web: mismas capas, pestañas, textos y reglas.

Los datos y las acciones son los endpoints de la web llamados en el proceso (papa_field.api):
el proyecto es un ProjectDetail, las zonas son ZoneOut y el cultivo es CultivoOut.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import tkinter as tk
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from papa_field import api, cosido, proyectos_io, render, revision, surco
from papa_field.rutas import abrir
from papa_field.visor import CapaVista, Visor

from app.services.downloads import download_name  # noqa: E402  (api ya preparó el path)
from app.services.flight import ART, as_utc  # noqa: E402
from app.services.layers import extra_qs  # noqa: E402
from app.services.zoning import INDEX_LABELS  # noqa: E402
from papa_field.widgets import (
    tam_letra,
    AVISO,
    AZUL,
    BLANCO,
    BORDE,
    FONDO,
    FUENTE,
    PANEL,
    SUAVE,
    TARJETA,
    TENUE,
    TEXTO,
    Boton,
    Desplazable,
    boton,
    centrar,
    dialogo,
    entrada,
    etiqueta,
    fila,
    nota,
    px,
    titulo_seccion,
)

INDEX_KINDS = ("vari", "tgi", "ndvi", "ndre")
ORDEN = ("orthomosaic", "multispectral", "dsm", "vari", "tgi", "ndvi", "ndre", "difference")
LABELS = {
    "orthomosaic": "Ortomosaico",
    "dsm": "Modelo de superficie",
    "vari": "VARI",
    "tgi": "TGI",
    "ndvi": "NDVI",
    "ndre": "NDRE",
    "multispectral": "Multiespectral (falso color)",
    "difference": "Diferencia",
}
PUNTO = {"orthomosaic": "#d5d5d5", "dsm": "#c8b8a0", "multispectral": "#6ddeb0", "difference": "#f97316"}
# Grupos de "Lote y zonas" (ProjectWorkspace.tsx): rol de la zona, nombre y color.
VECTORES = (
    ("boundary", "Lote", "#ffffff"),
    ("vari_class", "Zonas", ("#e4c44a", "#7cb342", "#1b7a3d")),
    ("exclusion", "Exclusiones", "#f97316"),
    ("still_green", "Sigue verde", "#22c55e"),
    ("annotation", "Anotaciones", "#f472b6"),
)
ZONE_HELP = {
    "vari": "Suelo por debajo de 0,02. El resto del lote se parte en tercios: débil, media y vigorosa.",
    "tgi": "El suelo es el cuarto más bajo de este lote. El resto se parte en tercios. No usa la tabla de NDVI.",
    "ndvi": "Suelo por debajo de 0,2. El resto del lote se parte en tercios. La tabla de referencia no define estos cortes.",
    "ndre": "El suelo es el cuarto más bajo de este lote. El resto se parte en tercios. El NDRE no usa la tabla de NDVI.",
}
COLORMAPS = (("rdylgn", "Rojo-verde"), ("spectral", "Espectral"), ("viridis", "Viridis"), ("gray", "Gris"))
CIELOS = ("", "Despejado", "Parcialmente nublado", "Nublado", "Lluvia", "Ventoso")
PESTANA_FRANJA = "#08080a"
PESTANA_FONDO = "#111114"
PESTANA_ENCIMA = "#1d1d22"
TABS = (("visual", "Visual"), ("anotaciones", "Anotaciones"), ("info", "Info"), ("cultivo", "Cultivo"), ("reporte", "Informe"))
HERRAMIENTAS = (("pan", "Mover"), ("polygon", "Área"), ("rectangle", "Rectángulo"), ("circle", "Círculo"))
TITULOS_ROL = {
    "boundary": "Lote",
    "exclusion": "Exclusiones",
    "vari_class": "Zonas",
    "still_green": "Sigue verde",
    "annotation": "Anotaciones",
}


class Espacio:
    def __init__(self, app, padre: tk.Misc, project) -> None:
        self.app = app
        self.root = app.root
        self.project = project  # ProjectDetail
        self.zonas: list = []  # ZoneOut
        self._textos: dict[str, str] = {}
        self.tab = "visual"
        self.visible = {kind: kind == "orthomosaic" for kind in ORDEN}
        self.zone_kind: str | None = None
        self.opacity = 1.0
        self.curtain = 0.75
        self.vari_range: tuple[float, float] = (-0.4, 0.4)
        self.colormap = "rdylgn"
        self.solid = False
        self.equalize = False
        self.histogram: dict | None = None
        self.stats: dict[str, dict] = {}
        self.seleccion: str | None = None
        self.draft: dict | None = None
        self.draft_role = "annotation"
        self.cultivo: dict | None = None
        self.muestras: list[dict] = []
        self.por_zona = 3
        self.puntos_informe = 0  # reportSamples: 0 = sin página de muestreo
        self.notas = project.notes or ""
        self.cielo = project.weather_sky or ""
        self._activo_anterior = None
        self._hist_seq = 0
        self._hist_despues = None
        self._ajustado_a = None

        self.marco = tk.Frame(padre, bg=FONDO)
        self.marco.grid(row=0, column=0, sticky="nsew")
        self.marco.grid_rowconfigure(1, weight=1)
        self.marco.grid_columnconfigure(1, weight=1)
        self._armar()
        self.app.ocupado.set("Cargando proyecto…")
        self.recargar(primera=True)

    # --- armado -------------------------------------------------------------------------

    def _armar(self) -> None:
        tope = tk.Frame(self.marco, bg=FONDO)
        tope.grid(row=0, column=0, columnspan=3, sticky="ew", padx=12, pady=(10, 6))
        boton(tope, "← Proyectos", self.app.ver_proyectos).pack(side="left")
        self.titulo = etiqueta(tope, self.project.name, fg=TEXTO, bg=FONDO, tam=14, negrita=True)
        self.titulo.pack(side="left", padx=12)
        etiqueta(tope, "", fg=AVISO, bg=FONDO, textvariable=self.app.ocupado).pack(side="left", padx=8)
        etiqueta(tope, "", fg="#fca5a5", bg=FONDO, textvariable=self.app.error, wraplength=520).pack(side="left", padx=8)

        self.izquierda = tk.Frame(self.marco, bg=PANEL, width=px(self.marco, 232), highlightthickness=1, highlightbackground=BORDE)
        self.izquierda.grid(row=1, column=0, sticky="nsew", padx=(10, 0), pady=(0, 10))
        self.izquierda.grid_propagate(False)
        self.izquierda.pack_propagate(False)

        centro = tk.Frame(self.marco, bg="#0c0c0c")
        centro.grid(row=1, column=1, sticky="nsew", padx=8, pady=(0, 10))
        centro.grid_rowconfigure(0, weight=1)
        centro.grid_columnconfigure(0, weight=1)
        self.visor = Visor(centro, self._al_dibujar, self._al_medir)
        self.visor.al_elegir = self._elegir_desde_mapa
        self.visor.al_editar = self._editar_desde_mapa
        self.visor.set_satelital(bool(self.app.config.get("mapa_satelital", True)))
        self.visor.canvas.grid(row=0, column=0, sticky="nsew")
        barra = tk.Frame(centro, bg="#18181b", highlightthickness=1, highlightbackground=BORDE)
        barra.place(x=12, y=12)
        self._herramientas = {}
        for clave, texto in HERRAMIENTAS:
            lbl = tk.Label(barra, text=texto, bg="#18181b", fg=SUAVE, padx=12, pady=6, cursor="hand2", font=(FUENTE, tam_letra(9)))
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda _e, h=clave: self.elegir_herramienta(h))
            self._herramientas[clave] = lbl
        self.hud = tk.Label(centro, text="", bg="#111113", fg=TEXTO, font=(FUENTE, tam_letra(9), "bold"), padx=8, pady=4)
        self.elegir_herramienta("pan")

        derecha = tk.Frame(self.marco, bg=PANEL, width=px(self.marco, 360), highlightthickness=1, highlightbackground=BORDE)
        derecha.grid(row=1, column=2, sticky="nsew", padx=(0, 10), pady=(0, 10))
        derecha.grid_propagate(False)
        derecha.grid_rowconfigure(1, weight=1)
        derecha.grid_columnconfigure(0, weight=1)
        # Pestañas como las de una planilla, pero arriba: la elegida tiene el fondo del panel,
        # una línea de color arriba y no tiene borde abajo, así se ve unida a su contenido.
        pestanas = tk.Frame(derecha, bg=PESTANA_FRANJA)
        pestanas.grid(row=0, column=0, sticky="ew")
        self._tabs = {}
        for columna, (clave, texto) in enumerate(TABS):
            pestanas.grid_columnconfigure(columna, weight=1, uniform="pestanas")
            caja = tk.Frame(pestanas, bg=PESTANA_FONDO, cursor="hand2")
            caja.grid(row=0, column=columna, sticky="nsew", padx=(0 if columna == 0 else 1, 0), pady=(4, 0))
            acento = tk.Frame(caja, height=2, bg=PESTANA_FONDO)
            acento.pack(fill="x")
            lbl = tk.Label(caja, text=texto, bg=PESTANA_FONDO, fg=TENUE, pady=7, cursor="hand2", font=(FUENTE, tam_letra(8)))
            lbl.pack(fill="x")
            base = tk.Frame(caja, height=1, bg=BORDE)
            base.pack(fill="x", side="bottom")
            for widget in (caja, lbl):
                widget.bind("<Button-1>", lambda _e, t=clave: self.set_tab(t))
                widget.bind("<Enter>", lambda _e, t=clave: self._resaltar_tab(t, True))
                widget.bind("<Leave>", lambda _e, t=clave: self._resaltar_tab(t, False))
            self._tabs[clave] = (caja, acento, lbl, base)
        self.inspector = Desplazable(derecha)
        self.inspector.marco.grid(row=1, column=0, sticky="nsew")

    # --- estado derivado ----------------------------------------------------------------

    def capa(self, kind: str):
        return next((layer for layer in self.project.layers if layer.kind == kind), None)

    @property
    def active_kind(self) -> str | None:
        """activeKind de ProjectWorkspace: el último índice prendido que exista."""
        if self.zone_kind and self.visible.get(self.zone_kind) and self.capa(self.zone_kind):
            return self.zone_kind
        return next((kind for kind in INDEX_KINDS if self.visible.get(kind) and self.capa(kind)), None)

    def set_visible(self, kind: str, valor: bool) -> None:
        """trackVisible: prender un índice lo hace el activo."""
        if valor and not self.visible.get(kind) and kind in INDEX_KINDS:
            self.zone_kind = kind
        self.visible[kind] = valor
        self.refrescar_mapa()
        self._al_cambiar_activo()

    def _al_cambiar_activo(self) -> None:
        activo = self.active_kind
        layer = self.capa(activo) if activo else None
        clave = (activo, layer.value_min if layer else None, layer.value_max if layer else None, layer.file_bytes if layer else None)
        if clave != self._activo_anterior:
            self._activo_anterior = clave
            if layer:
                self.vari_range = (layer.value_min, layer.value_max)
            self.histogram = None
            self.pedir_histograma()
            if self.tab == "visual":
                self.dibujar_tab()

    # --- refresco -----------------------------------------------------------------------

    def recargar(self, primera: bool = False, despues=None) -> None:
        """load() de ProjectWorkspace: proyecto y zonas, en segundo plano.

        GET /projects/{id} puede buscar fecha, GPS y clima del vuelo, y eso no frena la ventana.
        """
        project_id = self.project.id

        def trabajo():
            try:
                proyecto = api.proyecto(project_id)
                zonas = api.zonas(project_id)
                textos = {zona.id: json.dumps(zona.geojson) for zona in zonas}
                estado = cosido.estado(project_id) if primera else {}
            except Exception as exc:  # noqa: BLE001 - se muestra
                self.app.en_ventana(lambda error=exc: self._fallo_carga(error))
                return
            self.app.en_ventana(lambda: self._cargado(proyecto, zonas, textos, primera, estado, despues))

        threading.Thread(target=trabajo, daemon=True).start()

    def _fallo_carga(self, exc: Exception) -> None:
        if self.app.ocupado.get() == "Cargando proyecto…":
            self.app.ocupado.set("")
        self.app.error.set(f"No se pudo cargar el proyecto: {exc}")

    def _cargado(self, proyecto, zonas, textos, primera: bool, estado: dict, despues) -> None:
        if not self.marco.winfo_exists():
            return
        self.project = proyecto
        self.zonas = zonas
        self._textos = textos
        if primera:
            self.app.ocupado.set("")
            self.notas = proyecto.notes or ""
            self.cielo = proyecto.weather_sky or ""
            if self.capa("vari"):
                self.visible["vari"] = True
            if estado.get("status") == "failed":
                self.app.error.set(_falla(estado))
        self.refrescar_todo()
        if despues:
            despues()

    def zona(self, zone_id: str):
        return next((z for z in self.zonas if z.id == zone_id), None)

    def refrescar_todo(self) -> None:
        self.titulo.configure(text=self.project.name)
        self.dibujar_capas()
        self.refrescar_mapa()
        self._ajustar_si_cambio()
        self._al_cambiar_activo()
        self._pedir_cultivo()
        self.dibujar_tab()

    def _ajustar_si_cambio(self) -> None:
        """La web encuadra el ortomosaico cuando cambia (fitBounds con padding 48)."""
        layer = self.capa("orthomosaic") or (self.project.layers[0] if self.project.layers else None)
        if layer is None:
            return
        clave = (layer.kind, layer.file_bytes)
        if clave != self._ajustado_a:
            self._ajustado_a = clave
            self.ajustar_mapa()

    def ajustar_mapa(self) -> None:
        layer = self.capa("orthomosaic") or (self.project.layers[0] if self.project.layers else None)
        if layer is None:
            return
        try:
            self.visor.ajustar(render.caja_mercator(layer.cog_path))
        except Exception as exc:  # noqa: BLE001
            self.app.error.set(f"El GeoTIFF no se puede ubicar en el mapa: {exc}")

    def refrescar_mapa(self) -> None:
        activo = self.active_kind
        alguno = any(self.visible.get(kind) for kind in INDEX_KINDS)
        capas = []
        for kind in ORDEN:
            layer = self.capa(kind)
            if not layer or not self.visible.get(kind):
                continue
            estilo = render.estilo_de(extra_qs(layer))
            opciones = {}
            if kind in INDEX_KINDS and kind == activo:
                opciones = {
                    "rango": self.vari_range,
                    "paleta": self.colormap,
                    "solido": self.solid,
                    "ecualizar": self.equalize,
                    "histograma": self.histogram if (self.histogram or {}).get("kind") == kind else None,
                }
            if kind == "difference":
                opacidad = self.curtain
            elif kind == "orthomosaic" and alguno:
                opacidad = 0.55
            else:
                opacidad = self.opacity
            capas.append(CapaVista(kind, layer.cog_path, estilo, opacidad, opciones))
        self.visor.set_capas(capas)
        # MapCanvas.tsx pinta de blanco la zona elegida. Como ProjectWorkspace.tsx, la zona
        # elegida se sigue viendo aunque su grupo esté apagado, para poder editarla.
        ocultas = self.capas_ocultas()
        zonas = [
            {
                "id": z.id,
                "geojson_texto": self._textos.get(z.id) or json.dumps(z.geojson),
                "role": z.role,
                "color": "#ffffff" if z.id == self.seleccion else z.color,
            }
            for z in self.zonas
            if (z.role or "annotation") not in ocultas or z.id == self.seleccion
        ]
        if self.draft:
            zonas.append(
                {"id": "borrador", "geojson_texto": json.dumps(self.draft["geom"]), "role": "draft", "color": "#f472b6"}
            )
        self.visor.set_zonas(zonas, self.seleccion)
        self.visor.set_puntos([] if "samples" in ocultas else self.muestras)

    def capas_ocultas(self) -> set[str]:
        """Grupos de vectores apagados en Capas. Se recuerdan como "capas-ocultas" en la web."""
        return set(self.app.config.get("capas_ocultas") or [])

    def alternar_vector(self, clave: str) -> None:
        ocultas = self.capas_ocultas()
        ocultas.symmetric_difference_update({clave})
        self.app.guardar_config(capas_ocultas=sorted(ocultas))
        self.refrescar_mapa()

    def _seccion_vectores(self) -> None:
        """'Lote y zonas' de LayerPanel.tsx: solo los grupos que tienen algo, con la cantidad."""
        ocultas = self.capas_ocultas()
        self._vars_vectores: list[tk.BooleanVar] = []
        grupos = [
            (clave, nombre, color, sum(1 for z in self.zonas if (z.role or "annotation") == clave))
            for clave, nombre, color in VECTORES
        ]
        grupos.append(("samples", "Puntos de muestreo", "#ffffff", len(self.muestras)))
        grupos = [grupo for grupo in grupos if grupo[3] > 0]
        if not grupos:
            return
        etiqueta(self.izquierda, "LOTE Y ZONAS", fg=TENUE, tam=8).pack(fill="x", padx=12, pady=(10, 2))
        for clave, nombre, color, cantidad in grupos:
            var = tk.BooleanVar(value=clave not in ocultas)
            # Hay que guardar la variable: si Python la descarta, la casilla se ve destildada
            # aunque el grupo se esté mostrando.
            self._vars_vectores.append(var)
            fila = tk.Frame(self.izquierda, bg=PANEL)
            fila.pack(fill="x", padx=10, pady=1)
            tk.Checkbutton(
                fila,
                variable=var,
                command=lambda c=clave: self.alternar_vector(c),
                bg=PANEL,
                activebackground=PANEL,
                selectcolor=TARJETA,
                fg=TEXTO,
                highlightthickness=0,
            ).pack(side="left")
            muestra = tk.Canvas(fila, width=10, height=10, bg=PANEL, highlightthickness=0)
            colores = color if isinstance(color, tuple) else (color,)
            paso = 8 / len(colores)
            for i, tono in enumerate(colores):
                muestra.create_rectangle(1 + i * paso, 1, 1 + (i + 1) * paso, 9, fill=tono, outline="")
            muestra.pack(side="left", padx=(0, 6))
            etiqueta(fila, nombre, fg=TEXTO).pack(side="left")
            etiqueta(fila, str(cantidad), fg=TENUE, tam=8).pack(side="right", padx=(0, 4))

    def pedir_histograma(self) -> None:
        if self._hist_despues is not None:
            self.root.after_cancel(self._hist_despues)
        self._hist_despues = self.root.after(250, self._histograma_ya)

    def _histograma_ya(self) -> None:
        self._hist_despues = None
        activo = self.active_kind
        if not activo:
            return
        self._hist_seq += 1
        seq = self._hist_seq
        project_id = self.project.id
        lo, hi = self.vari_range

        def trabajo():
            try:
                datos = api.histograma(project_id, activo, lo, hi).model_dump()
            except Exception:  # noqa: BLE001 - como la web: sin histograma, el resto sigue
                return
            self.app.en_ventana(lambda: self._histograma_listo(seq, datos))

        threading.Thread(target=trabajo, daemon=True).start()

    def _histograma_listo(self, seq: int, datos: dict) -> None:
        if seq != self._hist_seq or not self.marco.winfo_exists():
            return
        self.histogram = datos
        if self.equalize:
            self.refrescar_mapa()
        if self.tab == "visual":
            self._dibujar_histograma()

    def _pedir_cultivo(self) -> None:
        project_id = self.project.id

        def trabajo():
            try:
                datos = api.cultivo(project_id).model_dump()
            except Exception:  # noqa: BLE001
                datos = None
            self.app.en_ventana(lambda: self._cultivo_listo(project_id, datos))

        threading.Thread(target=trabajo, daemon=True).start()

    def _cultivo_listo(self, project_id, datos) -> None:
        if project_id != self.project.id or not self.marco.winfo_exists():
            return
        self.cultivo = datos
        if self.tab == "cultivo":
            self.dibujar_tab()

    # --- capas (LayerPanel) ------------------------------------------------------------------

    def dibujar_capas(self) -> None:
        for hijo in self.izquierda.winfo_children():
            hijo.destroy()
        titulo_seccion(self.izquierda, "Capas")
        hay = [kind for kind in ORDEN if self.capa(kind)]
        if not hay:
            nota(self.izquierda, "Todavía no hay capas.", ancho=200)
        for kind in hay:
            var = tk.BooleanVar(value=bool(self.visible.get(kind)))
            color = PUNTO.get(kind, "#38bdf8" if kind in INDEX_KINDS else SUAVE)
            fila_capa = tk.Frame(self.izquierda, bg=PANEL)
            fila_capa.pack(fill="x", padx=10, pady=1)
            tk.Checkbutton(
                fila_capa,
                variable=var,
                command=lambda k=kind, v=var: self.set_visible(k, v.get()),
                bg=PANEL,
                activebackground=PANEL,
                selectcolor=TARJETA,
                fg=TEXTO,
                highlightthickness=0,
            ).pack(side="left")
            punto = tk.Canvas(fila_capa, width=10, height=10, bg=PANEL, highlightthickness=0)
            punto.create_oval(1, 1, 9, 9, fill=color, outline="")
            punto.pack(side="left", padx=(0, 6))
            etiqueta(fila_capa, LABELS.get(kind, kind), fg=TEXTO).pack(side="left")
        self._seccion_vectores()
        satelital = tk.BooleanVar(value=self.visor.satelital)

        def cambiar_satelital():
            self.visor.set_satelital(satelital.get())
            self.app.guardar_config(mapa_satelital=satelital.get())

        tk.Checkbutton(
            self.izquierda,
            text="Mapa base satelital",
            variable=satelital,
            command=cambiar_satelital,
            bg=PANEL,
            fg=SUAVE,
            activebackground=PANEL,
            activeforeground=TEXTO,
            selectcolor=TARJETA,
            font=(FUENTE, tam_letra(8)),
            highlightthickness=0,
        ).pack(anchor="w", padx=10, pady=(8, 0))

        acciones = tk.Frame(self.izquierda, bg=PANEL)
        acciones.pack(side="bottom", fill="x", padx=10, pady=10)
        estado = cosido.estado(self.project.id)
        if estado.get("status") in {"running", "ingesting"}:
            etiqueta(acciones, estado.get("message") or "Procesando vuelo…", fg=AVISO, tam=8, wraplength=200).pack(fill="x")
            etiqueta(acciones, f"Lleva {_reloj(_transcurrido(estado))}", fg=TENUE, tam=8).pack(fill="x", pady=(0, 4))
            boton(acciones, "Ver avance del cosido", self.ver_avance).pack(fill="x", pady=2)
            if estado.get("motor") == cosido.SURCO and estado.get("status") == "running":
                boton(acciones, "Cancelar cosido", self.cancelar_cosido, frente="#fca5a5").pack(fill="x", pady=2)
        boton(acciones, "Procesar vuelo (fotos)", self.dialogo_vuelo, fondo=BLANCO, frente="#111111").pack(fill="x", pady=2)
        boton(acciones, "Generar índice", self.dialogo_indice, fondo=AZUL, frente=BLANCO).pack(fill="x", pady=2)
        boton(acciones, "Importar ortomosaico", lambda: self.importar("orthomosaic")).pack(fill="x", pady=2)
        boton(acciones, "Importar DSM", lambda: self.importar("dsm")).pack(fill="x", pady=2)
        boton(acciones, "Exportar ortomosaico", self.dialogo_exportar).pack(fill="x", pady=2)
        boton(acciones, "Ajustar al ortomosaico", self.ajustar_mapa).pack(fill="x", pady=2)

    # --- herramientas y dibujo -------------------------------------------------------------

    def elegir_herramienta(self, herramienta: str) -> None:
        for clave, lbl in self._herramientas.items():
            activa = clave == herramienta
            lbl.configure(bg="#2a2a2e" if activa else "#18181b", fg=TEXTO if activa else SUAVE)
        self.visor.set_herramienta(herramienta)

    def _al_medir(self, texto: str) -> None:
        if texto:
            self.hud.configure(text=texto)
            self.hud.place(relx=1.0, rely=1.0, x=-12, y=-12, anchor="se")
        else:
            self.hud.place_forget()

    def _al_dibujar(self, geom: dict, tipo: str, radio: float | None) -> None:
        from app.services.zonal import area_from_geojson

        area_m2, _ = area_from_geojson(geom)
        nombre = "EXCLUSIÓN" if self.draft_role == "exclusion" else ("CÍRCULO" if tipo == "circle" else "ÁREA")
        anterior = self.draft or {}
        self.draft = {
            "geom": geom,
            "area": area_m2,
            "radio": radio,
            "name": nombre,
            "color": anterior.get("color", "#f472b6"),
            "desc": "",
        }
        self.refrescar_mapa()
        self.set_tab("anotaciones")

    def guardar_borrador(self, role: str) -> None:
        """persistDraft de ProjectWorkspace."""
        if not self.draft:
            return
        if role != "boundary" and self.draft_role == "exclusion":
            role = "exclusion"
        es_lote = role == "boundary"
        es_exclusion = role == "exclusion"
        nombre = self._draft_nombre.get() if hasattr(self, "_draft_nombre") else self.draft["name"]
        desc = self._draft_desc.get("1.0", "end").strip() if hasattr(self, "_draft_desc") else ""
        if es_lote and nombre in {"ÁREA", "CÍRCULO"}:
            nombre = "LOTE"
        elif es_exclusion:
            nombre = "EXCLUSIÓN"
        try:
            zona = api.crear_zona(
                self.project.id,
                name=nombre,
                role=role,
                color="#ffffff" if es_lote else "#f97316" if es_exclusion else self.draft["color"],
                description="Fuera del cultivo" if es_exclusion else desc,
                geojson=self.draft["geom"],
            )
        except api.ErrorUsuario as exc:
            self.app.error.set(f"No se pudo guardar el lote: {exc}" if es_lote else str(exc))
            return
        self.draft = None
        self.draft_role = "annotation"
        self.seleccion = zona.id
        self.elegir_herramienta("pan")

        def despues():
            self.set_tab("cultivo" if es_exclusion else "anotaciones")
            self._estadistica(zona.id)

        self.recargar(despues=despues)

    def descartar_borrador(self) -> None:
        self.draft = None
        self.draft_role = "annotation"
        self.visor.cancelar_dibujo()
        self.refrescar_mapa()
        self.dibujar_tab()

    def _estadistica(self, zone_id: str, kind: str | None = None) -> None:
        activo = kind or self.active_kind
        if not activo:
            return
        project_id = self.project.id

        def trabajo():
            try:
                datos = api.estadisticas_zona(project_id, zone_id, activo).model_dump()
            except Exception:  # noqa: BLE001
                return

            def listo():
                self.stats[zone_id] = datos
                if self.tab == "anotaciones":
                    self.dibujar_tab()

            self.app.en_ventana(listo)

        threading.Thread(target=trabajo, daemon=True).start()

    # --- pestañas (Inspector) --------------------------------------------------------------

    def set_tab(self, tab: str) -> None:
        self.tab = tab
        self.dibujar_tab()

    def _resaltar_tab(self, clave: str, encima: bool) -> None:
        caja, acento, lbl, base = self._tabs[clave]
        if clave == self.tab:
            fondo, color, letra, borde = PANEL, AZUL, BLANCO, PANEL
        else:
            fondo, color, letra, borde = (PESTANA_ENCIMA if encima else PESTANA_FONDO), (PESTANA_ENCIMA if encima else PESTANA_FONDO), (TEXTO if encima else TENUE), BORDE
        caja.configure(bg=fondo)
        acento.configure(bg=color)
        lbl.configure(bg=fondo, fg=letra, font=(FUENTE, tam_letra(8), "bold" if clave == self.tab else "normal"))
        base.configure(bg=borde)

    def dibujar_tab(self) -> None:
        if not self.marco.winfo_exists():
            return
        for clave in self._tabs:
            self._resaltar_tab(clave, False)
        self.inspector.limpiar()
        padre = self.inspector.interior
        {
            "visual": self._tab_visual,
            "anotaciones": self._tab_anotaciones,
            "info": self._tab_info,
            "cultivo": self._tab_cultivo,
            "reporte": self._tab_informe,
        }[self.tab](padre)
        tk.Frame(padre, bg=PANEL, height=16).pack()

    def _tab_visual(self, padre: tk.Frame) -> None:
        cabeza = tk.Frame(padre, bg=PANEL)
        cabeza.pack(fill="x", padx=12, pady=(12, 0))
        etiqueta(cabeza, "OPACIDAD", tam=8).pack(side="left")
        valor = etiqueta(cabeza, f"{round(self.opacity * 100)}%", fg=TEXTO, tam=8)
        valor.pack(side="right")

        def opacidad(v):
            self.opacity = round(float(v) / 5) * 5 / 100
            valor.configure(text=f"{round(self.opacity * 100)}%")
            self.refrescar_mapa()

        escala = ttk.Scale(padre, from_=15, to=100, orient="horizontal", command=opacidad)
        escala.set(self.opacity * 100)
        escala.pack(fill="x", padx=12, pady=(2, 6))

        activo = self.active_kind
        hay_indice = any(self.capa(kind) for kind in INDEX_KINDS)
        if hay_indice:
            label = INDEX_LABELS.get(activo, "") if activo else ""
            titulo_seccion(padre, f"Zonas {label}" if label else "Zonas")
            generar = boton(
                padre,
                f"Generar zonas {label}" if label else "Generar zonas",
                self.generar_zonas,
                fondo=AZUL,
                frente=BLANCO,
                state="normal" if activo else "disabled",
            )
            generar.pack(fill="x", padx=12, pady=(2, 2))
            ayuda = ZONE_HELP[activo] if activo else "Prendé VARI, TGI, NDVI o NDRE en Capas. Si hay varios, se usa el último que prendiste."
            nota(padre, f"{ayuda} Si hay lote, recorta el análisis.")
            boton(padre, "Detectar lote", self.detectar_lote, state="normal" if activo else "disabled").pack(
                fill="x", padx=12, pady=2
            )
            if self.capa("vari"):
                etiqueta(padre, "LECTURAS VARI", tam=8).pack(fill="x", padx=12, pady=(10, 2))
                for recipe, texto in (
                    ("barbecho", "Malezas en barbecho"),
                    ("pastizal", "Malezas en pastizal"),
                    ("papa", "Papa: emergencia y lomos"),
                ):
                    boton(padre, texto, lambda r=recipe: self.lectura(r), anchor="w").pack(fill="x", padx=12, pady=1)
                nota(padre, "Estas lecturas usan solo VARI, en hectáreas. No separan maleza de papa.")

        if not activo:
            nota(padre, "Prendé VARI, TGI, NDVI o NDRE en Capas para ver paleta e histograma.")
            return
        titulo_seccion(padre, f"Índice {INDEX_LABELS[activo]}")
        etiqueta(padre, "PALETA", tam=8).pack(fill="x", padx=12, pady=(4, 2))
        paletas = tk.Frame(padre, bg=PANEL)
        paletas.pack(fill="x", padx=12)
        for posicion, (clave, texto) in enumerate(COLORMAPS):
            elegido = clave == self.colormap
            b = Boton(
                paletas,
                text=texto,
                command=lambda c=clave: self._set_vista(colormap=c),
                bg="#2a2a2e" if elegido else PANEL,
                fg=BLANCO if elegido else SUAVE,
                activebackground="#2a2a2e",
                activeforeground=BLANCO,
                relief="solid" if elegido else "flat",
                bd=1,
                highlightthickness=0,
                font=(FUENTE, tam_letra(8)),
                cursor="hand2",
            )
            b.grid(row=posicion // 2, column=posicion % 2, sticky="ew", padx=2, pady=2)
        paletas.grid_columnconfigure(0, weight=1)
        paletas.grid_columnconfigure(1, weight=1)

        ecualizar = tk.BooleanVar(value=self.equalize)
        tk.Checkbutton(
            padre,
            text="Ecualización del histograma",
            variable=ecualizar,
            command=lambda: self._set_vista(equalize=ecualizar.get()),
            bg=PANEL,
            fg=TEXTO,
            activebackground=PANEL,
            activeforeground=TEXTO,
            selectcolor=TARJETA,
            font=(FUENTE, tam_letra(8)),
            highlightthickness=0,
        ).pack(anchor="w", padx=10, pady=(6, 0))
        etiqueta(padre, "VALORES FUERA DE RANGO", tam=8).pack(fill="x", padx=12, pady=(6, 0))
        solido = tk.BooleanVar(value=self.solid)
        radios = tk.Frame(padre, bg=PANEL)
        radios.pack(fill="x", padx=10)
        for texto, valor_radio in (("Transparente", False), ("Sólido", True)):
            tk.Radiobutton(
                radios,
                text=texto,
                variable=solido,
                value=valor_radio,
                command=lambda: self._set_vista(solid=solido.get()),
                bg=PANEL,
                fg=TEXTO,
                activebackground=PANEL,
                activeforeground=TEXTO,
                selectcolor=TARJETA,
                font=(FUENTE, tam_letra(8)),
                highlightthickness=0,
            ).pack(side="left")

        etiqueta(padre, "HISTOGRAMA", tam=8).pack(fill="x", padx=12, pady=(8, 2))
        self._hist_canvas = tk.Canvas(padre, height=64, bg="#111114", highlightthickness=0)
        self._hist_canvas.pack(fill="x", padx=12)
        self._hist_canvas.bind("<Configure>", lambda _e: self._dibujar_histograma())
        self._rango_textos = []
        for posicion, texto in enumerate(("Mín", "Máx")):
            marco = tk.Frame(padre, bg=PANEL)
            marco.pack(fill="x", padx=12, pady=1)
            lbl = etiqueta(marco, f"{texto} {self.vari_range[posicion]:.3f}", tam=8, width=11)
            lbl.pack(side="left")
            self._rango_textos.append(lbl)
            escala = ttk.Scale(marco, from_=-1, to=1, orient="horizontal")
            escala.set(self.vari_range[posicion])
            escala.configure(command=lambda v, p=posicion: self._mover_rango(p, float(v)))
            escala.pack(side="left", fill="x", expand=True)
        self._hist_texto = nota(padre, "")
        self._dibujar_histograma()

    def _mover_rango(self, posicion: int, valor: float) -> None:
        valor = round(valor / 0.01) * 0.01
        lo, hi = self.vari_range
        if posicion == 0:
            lo = min(valor, hi - 0.01)
        else:
            hi = max(valor, lo + 0.01)
        self.vari_range = (lo, hi)
        for lbl, texto, numero in zip(self._rango_textos, ("Mín", "Máx"), self.vari_range):
            lbl.configure(text=f"{texto} {numero:.3f}")
        self.refrescar_mapa()
        self.pedir_histograma()

    def _set_vista(self, **cambios) -> None:
        for clave, valor in cambios.items():
            setattr(self, clave, valor)
        self.refrescar_mapa()
        self.dibujar_tab()

    def _dibujar_histograma(self) -> None:
        canvas = getattr(self, "_hist_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        hist = self.histogram
        if not hist or hist.get("kind") != self.active_kind:
            return
        counts = hist["counts"]
        ancho = max(10, canvas.winfo_width())
        tope = max(1, max(counts))
        paso = ancho / max(1, len(counts))
        tabla = render.tabla_paleta(self.colormap)
        for posicion, valor in enumerate(counts):
            alto = max(0.04, valor / tope) * 60
            color = tabla[int(posicion / max(1, len(counts) - 1) * 255)]
            canvas.create_rectangle(
                posicion * paso + 0.5,
                62 - alto,
                (posicion + 1) * paso - 0.5,
                62,
                fill="#%02x%02x%02x" % tuple(int(c) for c in color[:3]),
                outline="",
            )
        texto = f"Media {hist['mean']:.3f} · Desvío {hist['std']:.3f}"
        if hist.get("visible_mean") is not None:
            texto += f" · visible {hist['visible_mean']:.3f}"
        if hist.get("clipped"):
            texto += " · recortado al lote"
        if getattr(self, "_hist_texto", None) is not None and self._hist_texto.winfo_exists():
            self._hist_texto.configure(text=texto)

    def _tab_anotaciones(self, padre: tk.Frame) -> None:
        if self.draft:
            caja = tk.Frame(padre, bg=TARJETA, highlightthickness=1, highlightbackground="#9d4b7a")
            caja.pack(fill="x", padx=12, pady=(12, 6))
            etiqueta(caja, "Nueva área" if self.draft_role != "exclusion" else "Nueva exclusión", fg=TEXTO, bg=TARJETA, negrita=True).pack(
                fill="x", padx=10, pady=(8, 4)
            )
            self._draft_nombre = entrada(caja, self.draft["name"], 30, bg="#111114")
            self._draft_nombre.pack(fill="x", padx=10, ipady=3)
            medida = f"{self.draft['area'] / 10000:.3f} ha · {self.draft['area']:.0f} m²"
            if self.draft.get("radio"):
                medida += f" · radio {self.draft['radio']:.1f} m"
            etiqueta(caja, medida, bg=TARJETA, tam=8).pack(fill="x", padx=10, pady=4)
            colores = tk.Frame(caja, bg=TARJETA)
            colores.pack(fill="x", padx=10)
            for color in ("#f472b6", "#38bdf8", "#facc15", "#22c55e", "#f97316", "#a78bfa", "#ffffff"):
                muestra = tk.Canvas(colores, width=18, height=18, bg=TARJETA, highlightthickness=0, cursor="hand2")
                borde = BLANCO if color == self.draft["color"] else TARJETA
                muestra.create_rectangle(2, 2, 16, 16, fill=color, outline=borde, width=2)
                muestra.pack(side="left", padx=1)
                muestra.bind("<Button-1>", lambda _e, c=color: self._draft_color(c))
            self._draft_desc = tk.Text(caja, height=3, bg="#111114", fg=TEXTO, insertbackground=TEXTO, relief="flat", font=(FUENTE, tam_letra(8)), wrap="word")
            self._draft_desc.insert("1.0", self.draft.get("desc", ""))
            self._draft_desc.pack(fill="x", padx=10, pady=4)
            botones = tk.Frame(caja, bg=TARJETA)
            botones.pack(fill="x", padx=10, pady=(0, 4))
            boton(botones, "Guardar lote", lambda: self.guardar_borrador("boundary"), fondo=BLANCO, frente="#111111").pack(
                side="left", expand=True, fill="x", padx=(0, 4)
            )
            boton(botones, "Anotación", lambda: self.guardar_borrador("annotation"), fondo=AZUL, frente=BLANCO).pack(
                side="left", expand=True, fill="x"
            )
            boton(caja, "Descartar", self.descartar_borrador, fondo=TARJETA, frente=SUAVE).pack(fill="x", padx=10, pady=(0, 8))

        botones = tk.Frame(padre, bg=PANEL)
        botones.pack(fill="x", padx=12, pady=(12, 4))
        boton(botones, "Importar lote", self.importar_lote).pack(side="left", expand=True, fill="x", padx=(0, 4))
        boton(botones, "Exportar GeoJSON", self.exportar_geojson).pack(side="left", expand=True, fill="x")

        for role in ("boundary", "exclusion", "vari_class", "still_green", "annotation"):
            items = [zone for zone in self.zonas if (zone.role or "annotation") == role]
            if not items:
                continue
            etiqueta(padre, TITULOS_ROL[role].upper(), tam=8).pack(fill="x", padx=12, pady=(10, 2))
            for zone in items:
                self._tarjeta_zona(padre, zone, role)
        if not self.zonas and not self.draft:
            nota(padre, "Dibujá el lote (Área + Guardar lote) o importá GeoJSON/KML. Después generá zonas del índice prendido.")
        self._referencias(padre)

    def _draft_color(self, color: str) -> None:
        if self.draft:
            self.draft["name"] = self._draft_nombre.get()
            self.draft["desc"] = self._draft_desc.get("1.0", "end").strip()
            self.draft["color"] = color
            self.dibujar_tab()

    def _tarjeta_zona(self, padre: tk.Frame, zone, role: str) -> None:
        elegida = zone.id == self.seleccion
        tarjeta = tk.Frame(padre, bg=TARJETA, highlightthickness=1, highlightbackground="#f472b6" if elegida else BORDE, cursor="hand2")
        tarjeta.pack(fill="x", padx=12, pady=2)
        cabeza = tk.Frame(tarjeta, bg=TARJETA)
        cabeza.pack(fill="x", padx=8, pady=(6, 0))
        punto = tk.Canvas(cabeza, width=10, height=10, bg=TARJETA, highlightthickness=0)
        punto.create_rectangle(0, 0, 10, 10, fill=zone.color, outline="")
        punto.pack(side="left", padx=(0, 6))
        nombre = etiqueta(cabeza, zone.name, fg=TEXTO, bg=TARJETA)
        nombre.pack(side="left")
        eliminar = etiqueta(cabeza, "Eliminar", fg=TENUE, bg=TARJETA, tam=8, cursor="hand2")
        eliminar.pack(side="right")
        eliminar.bind("<Button-1>", lambda _e, z=zone.id: self.borrar_zona(z))
        detalle = f"{zone.area_ha:.3f} ha" + (f" · {zone.description}" if zone.description else "")
        texto = etiqueta(tarjeta, detalle, bg=TARJETA, tam=8, wraplength=300)
        texto.pack(fill="x", padx=8, pady=(0, 4))
        s = self.stats.get(zone.id)
        if s:
            media = s.get("mean")
            etiqueta(
                tarjeta,
                f"{INDEX_LABELS.get(s.get('layer_kind'), 'Índice')} medio {media:.3f}" if media is not None else "—",
                fg=TENUE,
                bg=TARJETA,
                tam=8,
            ).pack(fill="x", padx=8, pady=(0, 4))
        if role == "annotation":
            usar = etiqueta(tarjeta, "Usar como lote", fg="#38bdf8", bg=TARJETA, tam=8, cursor="hand2")
            usar.pack(fill="x", padx=8, pady=(0, 6))
            usar.bind("<Button-1>", lambda _e, z=zone.id: self.usar_como_lote(z))
        for widget in (tarjeta, cabeza, nombre, texto):
            widget.bind("<Button-1>", lambda _e, z=zone.id: self.elegir_zona(z))

    def _referencias(self, padre: tk.Frame) -> None:
        """IndexReferences del Inspector."""
        tiene = lambda kind: bool(self.capa(kind))  # noqa: E731
        if not (tiene("vari") or tiene("ndvi") or tiene("ndre")):
            return
        tk.Frame(padre, bg=BORDE, height=1).pack(fill="x", padx=12, pady=(12, 4))
        if tiene("vari"):
            titulo_seccion(padre, "Referencia VARI, no es una regla")
            for rango, significado in (
                ("Suelo", "Por debajo de 0,02"),
                ("Débil", "Tercio bajo de la vegetación de este lote"),
                ("Media", "Tercio medio de este lote"),
                ("Vigorosa", "Tercio alto de este lote"),
                ("Barbecho", "Suelo y maleza"),
                ("Pastizal", "Suelo, cubierta rala y cubierta densa"),
                ("Papa", "Suelo, emergencia y lomos"),
            ):
                _fila_ref(padre, rango, significado)
            nota(padre, "Los tercios cambian con el lote. El VARI no usa la tabla de NDVI y no separa maleza de papa.")
        if tiene("ndvi") or tiene("ndre"):
            titulo_seccion(padre, "Referencia NDVI, no es una regla")
            if tiene("ndvi"):
                for rango, significado in (
                    ("−1 a 0", "Agua, nubes, sombras fuertes"),
                    ("0 a 0,15", "Suelo desnudo, caminos, rastrojo"),
                    ("0,15 a 0,3", "Vegetación rala o recién emergida"),
                    ("0,3 a 0,5", "Vegetación moderada o con estrés"),
                    ("0,5 a 0,7", "Cultivo en buen estado, sin cerrar"),
                    ("0,7 a 0,9", "Cultivo denso y sano"),
                ):
                    _fila_ref(padre, rango, significado)
            nota(
                padre,
                "En emergencia un lote bueno da 0,2–0,4. Con el surco cerrado, 0,8–0,9. Al final del ciclo el NDVI baja "
                "porque la planta se seca. Un 0,4 es excelente en emergencia y malo a mitad del ciclo. Menos de 0,2 suele "
                "ser suelo.",
            )
            if tiene("ndre"):
                nota(padre, "El NDRE no usa esta tabla. En cultivo sano suele estar entre 0,2 y 0,6.")

    def _tab_info(self, padre: tk.Frame) -> None:
        """InfoTab.tsx."""
        p = self.project
        etiqueta(padre, "", bg=PANEL).pack(pady=2)
        fila(padre, "Proyecto", p.name)
        fila(padre, "Vuelo", _fecha_ar(p.flight_started_at) if p.flight_started_at else "Sin fecha de fotos")
        marco = tk.Frame(padre, bg=PANEL)
        marco.pack(fill="x", padx=12, pady=(2, 0))
        fecha = entrada(marco, _a_entrada_art(p.flight_started_at), 18)
        fecha.pack(side="left", fill="x", expand=True, ipady=3)
        boton(marco, "Guardar", lambda: self.guardar_fecha_vuelo(fecha.get())).pack(side="left", padx=(6, 0))
        nota(
            padre,
            "Se lee de las fotos del vuelo. Un GeoTIFF importado no las trae: cargala a mano (AAAA-MM-DD HH:MM, hora "
            "argentina) para que el vuelo entre en la curva del lote y tenga clima.",
        )
        segundos = p.flight_duration_seconds
        fila(padre, "Duración", _reloj(segundos) if segundos else "—")
        centro = f"{p.flight_lat:.5f}, {p.flight_lon:.5f}" if p.flight_lat is not None and p.flight_lon is not None else "—"
        fila(padre, "Centro", centro)
        fila(padre, "Clima", _resumen_clima(p.weather.model_dump() if p.weather else None, p.weather_sky))
        fila(padre, "Creado", _fecha_ar(p.created_at))
        fila(padre, "Capas", str(len(p.layers)))
        fila(padre, "Superficie", f"{_hectareas_lote(self.zonas):.3f} ha")
        self._calidad_del_cosido(padre)
        for layer in p.layers:
            caja = tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE)
            caja.pack(fill="x", padx=12, pady=4)
            etiqueta(caja, layer.kind, fg="#e4e4e7").pack(fill="x", padx=6, pady=(4, 0))
            fila(caja, "Píxeles", f"{layer.width} × {layer.height}")
            fila(caja, "GSD", f"{layer.gsd_cm:.2f} cm/px" if layer.gsd_cm is not None else "—")
            fila(caja, "Archivo", _bytes(layer.file_bytes))
            fila(caja, "CRS", layer.crs or "sin CRS")
            if layer.kind == "vari" and self.histogram and self.histogram.get("kind") == "vari":
                fila(caja, "Media", f"{self.histogram['mean']:.3f}")
                fila(caja, "Media visible", f"{(self.histogram.get('visible_mean') or self.histogram['mean']):.3f}")
                fila(caja, "Desvío", f"{self.histogram['std']:.3f}")
            tk.Frame(caja, bg=PANEL, height=4).pack()
        boton(padre, "Abrir carpeta del proyecto", self.abrir_carpeta).pack(fill="x", padx=12, pady=(10, 2))

    def _calidad_del_cosido(self, padre: tk.Frame) -> None:
        """Cómo salió el cosido de cada sensor: sin tener que mirar el mosaico para saber si se rompió."""
        calidades = cosido.leer_calidad(self.project.id)
        if not calidades:
            return
        titulo_seccion(padre, "Calidad del cosido")
        for calidad in calidades:
            caja = tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE)
            caja.pack(fill="x", padx=12, pady=4)
            sensor = "Multiespectral" if calidad["sensor"] == "ms" else "RGB"
            alertas = calidad.get("alertas") or []
            etiqueta(caja, f"{sensor} · {'Revisalo' if alertas else 'Sin alertas'}", fg=AVISO if alertas else "#86efac").pack(fill="x", padx=6, pady=(4, 0))
            fila(caja, "Fotos ubicadas", f"{calidad['ubicadas']} de {calidad['fotos']}")
            if calidad.get("devueltas_al_gps") is not None:
                fila(caja, "Volvieron al GPS", str(calidad["devueltas_al_gps"]))
            if calidad.get("escala") is not None:
                fila(caja, "Escala", f"{calidad['escala']:.3f}")
            if calidad.get("resolucion_cm"):
                fila(caja, "Resolución", f"{calidad['resolucion_cm']} cm/px")
            if calidad.get("segundos"):
                fila(caja, "Duración", _reloj(calidad["segundos"]))
            for aviso in alertas:
                etiqueta(caja, aviso, fg=AVISO, tam=8, wraplength=300, justify="left").pack(fill="x", padx=6, pady=(2, 0))
            tk.Frame(caja, bg=PANEL, height=4).pack()

    def _tab_cultivo(self, padre: tk.Frame) -> None:
        datos = self.cultivo or {}
        flights = datos.get("flights") or []
        titulo_seccion(padre, "Lote en el tiempo")
        nota(padre, "El mismo nombre agrupa vuelos de distintas fechas. La canopia, la diferencia y la desecación usan ese lote.")
        marco = tk.Frame(padre, bg=PANEL)
        marco.pack(fill="x", padx=12, pady=4)
        lote = entrada(marco, datos.get("field_name") or "", 24)
        lote.pack(side="left", fill="x", expand=True, ipady=3)
        boton(marco, "Guardar", lambda: self.guardar_lote_nombre(lote.get())).pack(side="left", padx=(6, 0))
        for flight in flights:
            texto = flight["name"]
            texto += f" · {_fecha_corta(flight['flight_started_at'])}" if flight.get("flight_started_at") else " · sin fecha"
            if flight.get("canopy_pct") is not None:
                texto += f" · canopia {flight['canopy_pct']:.0f} %"
            if flight.get("ndvi_mean") is not None:
                texto += f" · NDVI {flight['ndvi_mean']:.2f}"
            if flight.get("vari_mean") is not None:
                texto += f" · VARI {flight['vari_mean']:.2f}"
            if not flight.get("has_lot") and (flight.get("ndvi_mean") is not None or flight.get("vari_mean") is not None):
                texto += " · sin lote, toda la imagen"
            etiqueta(padre, texto, fg=TEXTO if flight["id"] == self.project.id else SUAVE, tam=8, wraplength=320).pack(
                fill="x", padx=12
            )
        for titulo, clave, dominio, formato in (
            ("Canopia", "canopy_pct", (0, 100), lambda v: f"{v:.0f} %"),
            ("NDVI medio del lote", "ndvi_mean", None, lambda v: f"{v:.2f}"),
            ("VARI medio del lote", "vari_mean", None, lambda v: f"{v:.2f}"),
        ):
            _curva(padre, titulo, flights, clave, self.project.id, dominio, formato)
        medidos = sum(1 for f in flights if f.get("canopy_pct") is not None or f.get("ndvi_mean") is not None or f.get("vari_mean") is not None)
        if flights and medidos < 2:
            nota(padre, "La curva aparece con dos vuelos fechados y medidos.")
        if datos.get("series_stale"):
            boton(padre, "Actualizar curva", self.actualizar_curva).pack(fill="x", padx=12, pady=4)

        titulo_seccion(padre, "Cabeceras")
        nota(
            padre,
            "El margen entra hacia adentro del lote. Las exclusiones (caminos, monte) también salen del histograma y de las "
            "zonas. Volvé a generar las zonas después de cambiarlo.",
        )
        marco = tk.Frame(padre, bg=PANEL)
        marco.pack(fill="x", padx=12, pady=4)
        margen = entrada(marco, f"{datos.get('buffer_m', self.project.buffer_m or 0):g}", 6)
        margen.pack(side="left", ipady=3)
        etiqueta(marco, "metros", tam=8).pack(side="left", padx=6)
        boton(marco, "Aplicar", lambda: self.guardar_margen(margen.get())).pack(side="left")
        boton(padre, "Dibujar exclusión", self.empezar_exclusion).pack(fill="x", padx=12, pady=4)

        titulo_seccion(padre, "Canopia")
        if datos.get("canopy_pct") is not None:
            texto = f"{datos['canopy_pct']:.1f} % con {(datos.get('canopy_kind') or '').upper()}"
        else:
            texto = "Todavía no está medida en este vuelo."
        etiqueta(padre, texto, tam=8, fg="#a1a1aa").pack(fill="x", padx=12)
        boton(padre, "Medir canopia", self.medir_canopia).pack(fill="x", padx=12, pady=4)

        titulo_seccion(padre, "Diferencia y desecación")
        otros = [f for f in flights if f["id"] != self.project.id]
        if not datos.get("field_id"):
            nota(padre, "Poné un nombre de lote para comparar vuelos.")
        elif not otros:
            nota(padre, "No hay otro vuelo con este nombre de lote.")
        else:
            opciones = [f"{f['name']} · {_fecha_corta(f['flight_started_at']) if f.get('flight_started_at') else 'sin fecha'}" for f in otros]
            elegido = ttk.Combobox(padre, values=opciones, state="readonly", font=(FUENTE, tam_letra(8)))
            elegido.current(len(opciones) - 1)
            elegido.pack(fill="x", padx=12, pady=2)
            marco = tk.Frame(padre, bg=PANEL)
            marco.pack(fill="x", padx=12, pady=2)
            for kind in ("ndvi", "ndre"):
                boton(
                    marco,
                    f"Comparar {kind.upper()}",
                    lambda k=kind: self.comparar(otros[elegido.current()]["id"], k),
                ).pack(side="left", expand=True, fill="x", padx=(0, 4) if kind == "ndvi" else 0)
        dry = datos.get("desiccation")
        if dry:
            lineas = [
                f"{(dry.get('kind') or '').upper()} contra {dry.get('other_name')}",
                f"Diferencia media {dry.get('mean_diff', 0):+.3f}",
                f"Ganó vigor {dry.get('gain_pct', 0):.0f} % · perdió {dry.get('loss_pct', 0):.0f} %",
            ]
            if dry.get("ndre_drop") is not None:
                lineas.append(f"Caída de NDRE {dry['ndre_drop']:.3f}")
                lineas.append(f"Sigue verde {dry.get('still_green_pct', 0):.0f} % · {dry.get('still_green_ha', 0):.2f} ha")
            etiqueta(padre, "\n".join(lineas), fg="#d4d4d8", tam=8).pack(fill="x", padx=12, pady=4)
        if self.capa("difference"):
            etiqueta(padre, "CORTINA", tam=8).pack(fill="x", padx=12, pady=(6, 0))
            cortina = ttk.Scale(padre, from_=0, to=100, orient="horizontal", command=lambda v: self._set_cortina(float(v)))
            cortina.set(self.curtain * 100)
            cortina.pack(fill="x", padx=12)
            nota(padre, "Verde ganó vigor, rojo perdió.")

        self._seccion_muestreo(padre, datos)

        titulo_seccion(padre, "Dosis")
        doses = datos.get("doses") or []
        if not doses:
            nota(padre, "Generá las zonas para cargar una dosis por hectárea.")
            return
        nota(
            padre,
            "Kilos o litros por hectárea en cada zona. El total es la suma. Con precio se ve el costo, y el Shapefile lleva "
            "las columnas de dosis y costo.",
        )
        unidad_actual = datos.get("dose_unit") or "kg"
        producto = tk.Frame(padre, bg=PANEL)
        producto.pack(fill="x", padx=12, pady=2)
        nombre = entrada(producto, datos.get("dose_product") or "", 18)
        nombre.pack(side="left", fill="x", expand=True, ipady=3)
        unidad = ttk.Combobox(producto, values=["kg", "L"], state="readonly", width=4, font=(FUENTE, tam_letra(8)))
        unidad.set(unidad_actual)
        unidad.pack(side="left", padx=(4, 0))
        fila_precio = tk.Frame(padre, bg=PANEL)
        fila_precio.pack(fill="x", padx=12, pady=2)
        precio_actual = datos.get("dose_price")
        precio = entrada(fila_precio, "" if precio_actual is None else f"{precio_actual:g}", 12)
        precio.pack(side="left", ipady=3)
        etiqueta(fila_precio, f"$ por {unidad_actual}", tam=8).pack(side="left", padx=6)
        boton(
            fila_precio,
            "Guardar",
            lambda: self.guardar_producto(nombre.get(), unidad.get(), precio.get()),
        ).pack(side="right")
        for linea in doses:
            marco = tk.Frame(padre, bg=PANEL)
            marco.pack(fill="x", padx=12, pady=1)
            etiqueta(marco, f"{linea['name']} · {linea['area_ha']:.2f} ha", tam=8, width=20).pack(side="left")
            campo = entrada(marco, "" if linea.get("dose") is None else f"{linea['dose']:g}", 7)
            campo.pack(side="left", ipady=2)
            campo.bind("<Return>", lambda _e, z=linea["zone_id"], c=campo: self.guardar_dosis(z, c.get()))
            campo.bind("<FocusOut>", lambda _e, z=linea["zone_id"], c=campo: self.guardar_dosis(z, c.get()))
            etiqueta(marco, f"{unidad_actual}/ha", tam=8).pack(side="left", padx=4)
            detalle = f"{linea['total']:.1f} {unidad_actual}"
            if linea.get("cost") is not None and linea.get("dose"):
                detalle += f" · {_plata(linea['cost'])}"
            etiqueta(padre, detalle, tam=8, fg="#a1a1aa").pack(fill="x", padx=24, pady=(0, 3))
        total = f"Total {datos.get('dose_total', 0):.1f} {unidad_actual}"
        if datos.get("dose_cost") is not None:
            total += f" · {_plata(datos['dose_cost'])}"
        if datos.get("dose_cost_ha") is not None:
            total += f" · {_plata(datos['dose_cost_ha'])}/ha"
        etiqueta(padre, total, fg=TEXTO, tam=9, negrita=True, wraplength=320).pack(fill="x", padx=12, pady=4)
        boton(padre, "Exportar Shapefile", self.exportar_dosis).pack(fill="x", padx=12, pady=4)

    def _seccion_muestreo(self, padre: tk.Frame, datos: dict) -> None:
        """Muestreo de CultivoPanel (CU-11)."""
        titulo_seccion(padre, "Muestreo")
        nota(
            padre,
            "Puntos por zona, dentro del lote y fuera de la cabecera, separados entre sí. El KML abre en Google Earth y el GPX en "
            "cualquier GPS o app de campo.",
        )
        doses = datos.get("doses") or []
        if not datos.get("has_lot") or not doses:
            texto = (
                "Marcá o detectá el lote primero: sin lote no hay cabecera que respetar."
                if not datos.get("has_lot")
                else "Generá las zonas primero."
            )
            nota(padre, texto, fg="#fcd34d")
            return
        marco = tk.Frame(padre, bg=PANEL)
        marco.pack(fill="x", padx=12, pady=2)
        cantidad = tk.Spinbox(
            marco,
            from_=1,
            to=10,
            width=4,
            bg="#111114",
            fg=TEXTO,
            buttonbackground=TARJETA,
            insertbackground=TEXTO,
            relief="flat",
            font=(FUENTE, tam_letra(9)),
        )
        cantidad.delete(0, "end")
        cantidad.insert(0, str(self.por_zona))
        cantidad.pack(side="left")
        etiqueta(marco, "puntos por zona", tam=8).pack(side="left", padx=6)

        def leer() -> int:
            try:
                valor = int(cantidad.get())
            except ValueError:
                valor = 1
            self.por_zona = max(1, min(10, valor))
            return self.por_zona

        botones = tk.Frame(padre, bg=PANEL)
        botones.pack(fill="x", padx=12, pady=4)
        boton(botones, "Ver en el mapa", lambda: self.ver_muestreo(leer()), fondo=AZUL, frente=BLANCO).pack(
            side="left", expand=True, fill="x"
        )
        boton(botones, "KML", lambda: self.bajar_muestreo(leer(), "kml")).pack(side="left", padx=(4, 0))
        boton(botones, "GPX", lambda: self.bajar_muestreo(leer(), "gpx")).pack(side="left", padx=(4, 0))
        if self.muestras:
            for punto in self.muestras:
                linea = tk.Frame(padre, bg=PANEL)
                linea.pack(fill="x", padx=12)
                circulo = tk.Canvas(linea, width=10, height=10, bg=PANEL, highlightthickness=0)
                circulo.create_oval(1, 1, 9, 9, fill=punto["color"], outline=BLANCO)
                circulo.pack(side="left", padx=(0, 6))
                etiqueta(linea, punto["name"], fg="#d4d4d8", tam=8).pack(side="left")
                etiqueta(linea, f"{punto['lat']:.6f}, {punto['lon']:.6f}", fg=TENUE, tam=8).pack(side="left", padx=6)
            con_puntos = {punto["zone_id"] for punto in self.muestras}
            sin_lugar = [linea["name"] for linea in doses if linea["zone_id"] not in con_puntos]
            if sin_lugar:
                nota(padre, f"Sin lugar fuera de la cabecera: {', '.join(sin_lugar)}.", fg="#fcd34d")
            ocultar = etiqueta(padre, "Ocultar puntos", fg=TENUE, tam=8, cursor="hand2")
            ocultar.pack(fill="x", padx=12, pady=(2, 0))
            ocultar.bind("<Button-1>", lambda _e: self._set_muestras([]))

    def _set_muestras(self, puntos: list[dict]) -> None:
        self.muestras = puntos
        self.visor.set_puntos([] if "samples" in self.capas_ocultas() else puntos)
        self.dibujar_capas()
        self.dibujar_tab()

    def _set_cortina(self, valor: float) -> None:
        self.curtain = valor / 100
        self.refrescar_mapa()

    def _tab_informe(self, padre: tk.Frame) -> None:
        p = self.project
        titulo_seccion(padre, "Informe en PDF")
        caja = tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE)
        caja.pack(fill="x", padx=12, pady=4)
        fila(caja, "Vuelo", _fecha_ar(p.flight_started_at) if p.flight_started_at else "se lee de las fotos")
        fila(caja, "Clima", _resumen_clima(p.weather.model_dump() if p.weather else None, self.cielo or p.weather_sky))
        etiqueta(padre, "CIELO (OPCIONAL)", tam=8).pack(fill="x", padx=12, pady=(8, 2))
        nombres = ["Automático (Open-Meteo)" if c == "" else c for c in CIELOS]
        cielo = ttk.Combobox(padre, values=nombres, state="readonly", font=(FUENTE, tam_letra(8)))
        cielo.current(CIELOS.index(self.cielo) if self.cielo in CIELOS else 0)
        cielo.bind("<<ComboboxSelected>>", lambda _e: setattr(self, "cielo", CIELOS[cielo.current()]))
        cielo.pack(fill="x", padx=12)
        self._notas = tk.Text(padre, height=6, bg="#111114", fg=TEXTO, insertbackground=TEXTO, relief="flat", font=(FUENTE, tam_letra(8)), wrap="word")
        self._notas.insert("1.0", self.notas)
        self._notas.bind("<KeyRelease>", lambda _e: setattr(self, "notas", self._notas.get("1.0", "end").strip()))
        self._notas.pack(fill="x", padx=12, pady=6)
        etiqueta(padre, "PUNTOS DE MUESTREO", tam=8).pack(fill="x", padx=12, pady=(4, 2))
        opciones = ["No incluir"] + [f"{n} por zona" for n in range(1, 6)]
        muestreo = ttk.Combobox(padre, values=opciones, state="readonly", font=(FUENTE, tam_letra(8)))
        muestreo.current(self.puntos_informe)
        muestreo.bind("<<ComboboxSelected>>", lambda _e: setattr(self, "puntos_informe", muestreo.current()))
        muestreo.pack(fill="x", padx=12)
        nota(
            padre,
            "Portada, el mapa del índice de las zonas, sus hectáreas, la dosis con su costo y la curva del lote si están "
            "cargadas, y la referencia al final. La referencia no define el corte.",
        )
        boton(padre, "Exportar PDF", self.exportar_pdf, fondo=BLANCO, frente="#111111", pady=8).pack(fill="x", padx=12, pady=6)

    # --- acciones ------------------------------------------------------------------------

    def _tarea(self, mensaje: str, funcion, ok=None, error: str = "") -> None:
        """Algo corto o sin tarea en la web, en un hilo."""
        self.app.tarea(mensaje, funcion, ok, error)

    def _tarea_web(self, mensaje: str, inicio, ok=None, error: str = "") -> None:
        """Un cálculo largo de la web: el endpoint devuelve la tarea y se sigue en la tabla tasks."""
        self.app.tarea_web(self.project.id, mensaje, inicio, ok, error)

    def importar(self, kind: str) -> None:
        titulo = "Importar ortomosaico" if kind == "orthomosaic" else "Importar DSM"
        archivo = filedialog.askopenfilename(parent=self.root, title=titulo, filetypes=[("GeoTIFF", "*.tif *.tiff"), ("Todos", "*.*")])
        if not archivo:
            return
        mensaje = "Importando ortomosaico…" if kind == "orthomosaic" else "Importando DSM…"
        self._tarea(
            mensaje,
            lambda: api.importar_raster(self.project.id, Path(archivo), kind),
            lambda _r: self.recargar(despues=lambda: self.set_visible(kind, True)),
            "Error al importar",
        )

    def dialogo_exportar(self) -> None:
        """Guarda el GeoTIFF de una capa (ortomosaico, multiespectral, DSM o un índice) para abrirlo en
        QGIS u otro programa. Se copia el archivo del proyecto, tal cual."""
        capas = [layer for layer in self.project.layers if layer.kind in LABELS]
        if not capas:
            self.app.error.set("Todavía no hay capas para exportar: procesá un vuelo o importá un ortomosaico.")
            return
        orden = ("orthomosaic", "multispectral", "dsm", "ndvi", "ndre", "vari", "tgi", "difference")
        capas.sort(key=lambda layer: orden.index(layer.kind))
        ventana = dialogo(self.root, "Exportar ortomosaico", 440)
        etiqueta(ventana, "Qué guardar", fg=TEXTO, negrita=True).pack(fill="x", padx=18, pady=(14, 2))
        proyecto_completo = "Proyecto completo (para pasarlo a otra computadora)"
        elegida = ttk.Combobox(ventana, values=[LABELS[layer.kind] for layer in capas] + [proyecto_completo], state="readonly")
        elegida.current(0)
        elegida.pack(fill="x", padx=18)
        nota(
            ventana,
            "Una capa se guarda como GeoTIFF con su georreferencia, para QGIS u otro programa. El proyecto completo "
            "lleva todas las capas y las zonas en un archivo .papafield que otra Papa Field puede abrir (Proyectos → "
            "Importar proyecto); no lleva las fotos. Un campo grande pasa los 4 GB: elegí un disco con lugar.",
            ancho=400,
        )
        botones = tk.Frame(ventana, bg=PANEL)
        botones.pack(anchor="e", padx=18, pady=14)

        def guardar():
            if elegida.current() == len(capas):
                return guardar_proyecto()
            kind = capas[elegida.current()].kind
            destino = filedialog.asksaveasfilename(
                parent=ventana,
                title="Exportar ortomosaico",
                defaultextension=".tif",
                initialfile=download_name(self.project.name, "tif", f"_{kind}"),
                filetypes=[("GeoTIFF", "*.tif")],
            )
            if not destino:
                return
            ventana.destroy()
            self._tarea(
                "Guardando el ortomosaico (puede tardar unos minutos)…",
                lambda: api.exportar_capa(self.project.id, kind, Path(destino)),
                lambda ruta: self.app.estado.set(f"Guardado: {ruta}"),
                "No se pudo exportar",
            )

        def guardar_proyecto():
            destino = filedialog.asksaveasfilename(
                parent=ventana,
                title="Exportar proyecto",
                defaultextension=proyectos_io.EXTENSION,
                initialfile=download_name(self.project.name, proyectos_io.EXTENSION.lstrip(".")),
                filetypes=[("Proyecto de Papa Field", "*" + proyectos_io.EXTENSION)],
            )
            if not destino:
                return
            ventana.destroy()
            self._tarea(
                "Guardando el proyecto (puede tardar unos minutos)…",
                lambda: proyectos_io.exportar(self.project.id, Path(destino)),
                lambda ruta: self.app.estado.set(f"Proyecto guardado: {ruta}"),
                "No se pudo exportar el proyecto",
            )

        boton(botones, "Cerrar", ventana.destroy).pack(side="right")
        boton(botones, "Guardar…", guardar, fondo=BLANCO, frente="#111111").pack(side="right", padx=(0, 8))
        centrar(ventana)

    def generar_zonas(self) -> None:
        kind = self.active_kind
        if not kind:
            self.app.error.set("Prendé un índice en Capas.")
            return
        self._tarea_web(
            f"Generando zonas {INDEX_LABELS[kind]}…",
            lambda: api.zonas_de_indice(self.project.id, kind),
            lambda creadas: self._zonas_listas(creadas, kind),
            "No se pudieron generar las zonas",
        )

    def _zonas_listas(self, creadas: list[dict], kind: str | None = None) -> None:
        """generateVariZones: muestra el índice, pasa a Anotaciones y pide el promedio de cada zona."""
        if kind:
            self.visible[kind] = True

        def despues():
            self.set_tab("anotaciones")
            for zona in creadas or []:
                self._estadistica(zona["id"], kind)

        self.recargar(despues=despues)

    def detectar_lote(self) -> None:
        kind = self.active_kind
        if not kind:
            self.app.error.set("Prendé un índice en Capas.")
            return

        def listo(zona):
            self.seleccion = zona["id"]
            self.recargar(despues=lambda: self.set_tab("anotaciones"))

        self._tarea_web("Detectando lote…", lambda: api.detectar_lote(self.project.id, kind), listo, "No se pudo detectar el lote")

    def lectura(self, recipe: str) -> None:
        def listo(creadas):
            self.zone_kind = "vari"
            self._zonas_listas(creadas, "vari")

        self._tarea_web("Generando lectura…", lambda: api.lectura(self.project.id, recipe), listo, "No se pudo generar la lectura")

    def importar_lote(self) -> None:
        archivo = filedialog.askopenfilename(
            parent=self.root, title="Importar lote", filetypes=[("Lote", "*.geojson *.json *.kml"), ("Todos", "*.*")]
        )
        if not archivo:
            return

        def listo(zona):
            self.seleccion = zona.id
            self.recargar(despues=lambda: self.set_tab("anotaciones"))

        self._tarea("Importando lote…", lambda: api.importar_lote(self.project.id, Path(archivo)), listo, "No se pudo importar el lote")

    def exportar_geojson(self) -> None:
        destino = filedialog.asksaveasfilename(
            parent=self.root,
            title="Exportar GeoJSON",
            defaultextension=".geojson",
            initialfile=f"{self.project.name or 'lote'}.geojson",
            filetypes=[("GeoJSON", "*.geojson")],
        )
        if not destino:
            return
        try:
            datos = api.exportar_zonas(self.project.id)
        except api.ErrorUsuario as exc:
            self.app.error.set(f"No se pudo exportar: {exc}")
            return
        Path(destino).write_text(json.dumps(datos, indent=2, ensure_ascii=False), encoding="utf-8")
        self.app.estado.set("Zonas exportadas")

    def elegir_zona(self, zone_id: str) -> None:
        self.seleccion = zone_id
        self.refrescar_mapa()
        self.dibujar_tab()
        if zone_id not in self.stats:
            self._estadistica(zone_id)

    def _elegir_desde_mapa(self, zone_id: str | None) -> None:
        """Clic en el mapa con "Mover": la zona de abajo o ninguna (onSelectZone de MapCanvas)."""
        if zone_id == self.seleccion:
            return
        if zone_id is None:
            self.seleccion = None
            self.refrescar_mapa()
            self.dibujar_tab()
            return
        self.elegir_zona(zone_id)

    def _editar_desde_mapa(self, zone_id: str, geojson: dict) -> None:
        """Vértice arrastrado o agregado: updateZoneGeom de useZones.ts (PATCH con la geometría)."""
        self.stats.pop(zone_id, None)
        self._accion(
            lambda: api.actualizar_zona(self.project.id, zone_id, geojson=geojson),
            "No se pudo guardar la zona",
            self._despues_de_zonas,
        )

    def _accion(self, funcion, error: str, despues=None) -> bool:
        """Una llamada corta a la API; si sale bien, recarga."""
        try:
            funcion()
        except api.ErrorUsuario as exc:
            self.app.error.set(f"{error}: {exc}")
            return False
        self.app.error.set("")
        self.recargar(despues=despues)
        return True

    def borrar_zona(self, zone_id: str) -> None:
        self.stats.pop(zone_id, None)
        self._accion(lambda: api.borrar_zona(self.project.id, zone_id), "No se pudo borrar la zona", self._despues_de_zonas)

    def usar_como_lote(self, zone_id: str) -> None:
        self.seleccion = zone_id
        self._accion(lambda: api.usar_como_lote(self.project.id, zone_id), "No se pudo guardar el lote", self._despues_de_zonas)

    def _despues_de_zonas(self) -> None:
        self._pedir_cultivo()
        self.pedir_histograma()

    def empezar_exclusion(self) -> None:
        """startExclusion."""
        self.draft_role = "exclusion"
        self.elegir_herramienta("polygon")
        self.app.estado.set("Dibujá la exclusión: clics en el mapa y doble clic para cerrar.")

    def guardar_lote_nombre(self, nombre: str) -> None:
        self._accion(lambda: api.actualizar_proyecto(self.project.id, field_name=nombre), "No se pudo guardar el lote")

    def guardar_margen(self, texto: str) -> None:
        try:
            metros = float(texto.replace(",", "."))
        except ValueError:
            self.app.error.set("No se pudo guardar el margen")
            return
        self._accion(lambda: api.actualizar_proyecto(self.project.id, buffer_m=metros), "No se pudo guardar el margen", self._despues_de_zonas)

    def guardar_fecha_vuelo(self, texto: str) -> None:
        """onFlightDate de InfoTab: la fecha se lee en hora argentina; vacía la borra."""
        try:
            fecha = _desde_entrada_art(texto)
        except ValueError:
            self.app.error.set("La fecha va como AAAA-MM-DD HH:MM")
            return
        self._accion(lambda: api.actualizar_proyecto(self.project.id, flight_started_at=fecha), "No se pudo guardar la fecha del vuelo")

    def medir_canopia(self) -> None:
        self._tarea("Midiendo canopia…", lambda: api.medir_canopia(self.project.id), lambda _r: self._pedir_cultivo(), "No se pudo medir la canopia")

    def actualizar_curva(self) -> None:
        self._tarea_web("Armando la curva del lote…", lambda: api.actualizar_curva(self.project.id), lambda _r: self._pedir_cultivo(), "No se pudo armar la curva")

    def comparar(self, other_id: str, kind: str) -> None:
        def listo(_r):
            self.visible["difference"] = True
            self.recargar(despues=lambda: self.set_tab("cultivo"))

        self._tarea_web(f"Comparando {kind.upper()}…", lambda: api.comparar_vuelos(self.project.id, other_id, kind), listo, "No se pudo comparar")

    def guardar_producto(self, nombre: str, unidad: str, precio_texto: str) -> None:
        """saveDoseProduct: producto, unidad y precio de la prescripción."""
        texto = precio_texto.strip().replace(",", ".")
        try:
            precio = None if texto == "" else max(0.0, float(texto))
        except ValueError:
            self.app.error.set("No se pudo guardar el producto: el precio no es un número")
            return
        try:
            api.actualizar_proyecto(self.project.id, dose_product=nombre, dose_unit="L" if unidad == "L" else "kg", dose_price=precio)
        except (api.ErrorUsuario, ValueError) as exc:
            self.app.error.set(f"No se pudo guardar el producto: {exc}")
            return
        self._pedir_cultivo()

    def guardar_dosis(self, zone_id: str, texto: str) -> None:
        texto = texto.strip().replace(",", ".")
        if not texto:
            return
        try:
            valor = float(texto)
        except ValueError:
            self.app.error.set("No se pudo guardar la dosis")
            return
        zona = self.zona(zone_id)
        if zona is not None and zona.dose == valor:
            return
        self._accion(lambda: api.actualizar_zona(self.project.id, zone_id, dose=valor), "No se pudo guardar la dosis", self._pedir_cultivo)

    def exportar_dosis(self) -> None:
        destino = filedialog.asksaveasfilename(
            parent=self.root,
            title="Exportar Shapefile de dosis",
            defaultextension=".zip",
            initialfile=download_name(self.project.name, "zip", "_dosis"),
            filetypes=[("Shapefile en ZIP", "*.zip")],
        )
        if not destino:
            return

        def trabajo():
            Path(destino).write_bytes(api.dosis_zip(self.project.id))
            return destino

        self._tarea("Armando Shapefile…", trabajo, lambda r: self.app.estado.set(f"Guardado {r}"), "No se pudo exportar la dosis")

    def ver_muestreo(self, por_zona: int) -> None:
        self._tarea(
            "Buscando puntos de muestreo…",
            lambda: api.puntos_muestreo(self.project.id, por_zona),
            self._set_muestras,
            "No se pudieron armar los puntos",
        )

    def bajar_muestreo(self, por_zona: int, formato: str) -> None:
        destino = filedialog.asksaveasfilename(
            parent=self.root,
            title=f"Bajar puntos en {formato.upper()}",
            defaultextension=f".{formato}",
            initialfile=download_name(self.project.name, formato, "_muestreo"),
            filetypes=[(formato.upper(), f"*.{formato}")],
        )
        if not destino:
            return

        def trabajo():
            Path(destino).write_bytes(api.muestreo_archivo(self.project.id, por_zona, formato))
            return destino

        self._tarea("Armando los puntos…", trabajo, lambda ruta: self.app.estado.set(f"Puntos guardados: {ruta}"), "No se pudieron bajar los puntos")

    def exportar_pdf(self) -> None:
        """exportPdf de ProjectWorkspace: pide el informe y, cuando está, lo guarda donde se eligió."""
        destino = filedialog.asksaveasfilename(
            parent=self.root,
            title="Exportar PDF",
            defaultextension=".pdf",
            initialfile=download_name(self.project.name or "informe", "pdf"),
            filetypes=[("PDF", "*.pdf")],
        )
        if not destino:
            return
        activo = self.active_kind
        include_vari = bool(
            self.capa(activo) if activo else (self.capa("ndvi") or self.capa("ndre") or self.capa("vari") or self.capa("tgi"))
        )
        captura = self.visor.captura_png()
        imagen = "data:image/png;base64," + base64.b64encode(captura).decode() if captura else None
        campos = {
            "notes": self.notas,
            "include_rgb": True,
            "include_vari": include_vari,
            "include_dsm": bool(self.capa("dsm")),
            "rgb_image": imagen,
            "vari_min": self.vari_range[0] if activo else None,
            "vari_max": self.vari_range[1] if activo else None,
            "index_kind": activo or "",
            "colormap": self.colormap,
            "weather_sky": self.cielo,
            "samples_per_zone": self.puntos_informe,
        }
        project_id = self.project.id

        def listo(resultado):
            try:
                ruta = api.guardar_informe(project_id, resultado, Path(destino))
            except (api.ErrorUsuario, OSError) as exc:
                self.app.error.set(f"Error PDF: {exc}")
                return
            self.app.estado.set(f"Informe guardado: {ruta}")
            self.recargar()
            if messagebox.askyesno("Informe", f"Quedó guardado en\n{ruta}\n\n¿Abrirlo ahora?", parent=self.root):
                abrir(ruta)

        self._tarea_web("Generando PDF…", lambda: api.pedir_informe(project_id, **campos), listo, "Error PDF")

    def abrir_carpeta(self) -> None:
        from app.core.config import settings

        abrir(settings.projects_dir / self.project.id)

    # --- diálogos ------------------------------------------------------------------------

    def dialogo_indice(self) -> None:
        """Generador de índice de LayerPanel."""
        ventana = dialogo(self.root, "Generar índice")
        etiqueta(ventana, "Índices", fg=TEXTO, negrita=True).pack(fill="x", padx=18, pady=(14, 4))
        hay_ms = bool(self.capa("multispectral"))
        variables = {}
        for kind, texto, por_defecto, habilitado in (
            ("vari", "VARI (RGB)", True, True),
            ("tgi", "TGI (RGB)", False, True),
            ("ndvi", "NDVI (multiespectral)", False, hay_ms),
            ("ndre", "NDRE (multiespectral)", False, hay_ms),
        ):
            var = tk.BooleanVar(value=por_defecto and habilitado)
            variables[kind] = var
            tk.Checkbutton(
                ventana,
                text=texto,
                variable=var,
                state="normal" if habilitado else "disabled",
                bg=PANEL,
                fg=TEXTO,
                activebackground=PANEL,
                activeforeground=TEXTO,
                selectcolor=TARJETA,
                disabledforeground=TENUE,
                highlightthickness=0,
            ).pack(anchor="w", padx=16)
        if not hay_ms:
            nota(ventana, "NDVI y NDRE piden el ortomosaico multiespectral (Procesar vuelo → Multiespectral).", ancho=400)
        botones = tk.Frame(ventana, bg=PANEL)
        botones.pack(anchor="e", padx=18, pady=14)

        def generar():
            kinds = [kind for kind, var in variables.items() if var.get()]
            if not kinds:
                return
            ventana.destroy()

            def listo(_r):
                ultimo = kinds[-1]
                self.zone_kind = ultimo
                for kind in INDEX_KINDS:
                    self.visible[kind] = kind == ultimo
                self.recargar(despues=lambda: self.set_tab("visual"))

            self._tarea_web(
                f"Generando {', '.join(k.upper() for k in kinds)}…",
                lambda: api.generar_indices(self.project.id, kinds),
                listo,
                "Error al generar índice",
            )

        boton(botones, "Cerrar", ventana.destroy).pack(side="right")
        boton(botones, "Generar", generar, fondo=AZUL, frente=BLANCO).pack(side="right", padx=(0, 8))
        centrar(ventana)

    def dialogo_vuelo(self) -> None:
        """Procesar vuelo (fotos) de LayerPanel, con el motor local."""
        ventana = dialogo(self.root, "Procesar vuelo", 520)
        etiqueta(ventana, "Une las fotos del vuelo y arma el mapa del lote, en esta computadora.", wraplength=480).pack(
            fill="x", padx=18, pady=(14, 6)
        )
        motor = etiqueta(ventana, "Revisando el motor…", fg=AVISO)
        motor.pack(fill="x", padx=18)
        etiqueta(ventana, "Vuelo del Depósito", fg=TEXTO, negrita=True).pack(fill="x", padx=18, pady=(10, 2))
        vuelos = api.vuelos()
        nombres = [f"{v['name']}  ·  {v['rgb']} RGB, {v['ms']} multiespectrales" for v in vuelos]
        elegido = ttk.Combobox(ventana, values=nombres or ["Todavía no hay vuelos en el Depósito."], state="readonly", width=60)
        elegido.current(0)
        elegido.pack(fill="x", padx=18)
        etiqueta(ventana, "Fotos", fg=TEXTO, negrita=True).pack(fill="x", padx=18, pady=(10, 2))
        sensor = ttk.Combobox(ventana, values=[t for _k, t in cosido.SENSORES], state="readonly")
        sensor.current(0)
        sensor.pack(fill="x", padx=18)
        etiqueta(ventana, "Preset", fg=TEXTO, negrita=True).pack(fill="x", padx=18, pady=(10, 2))
        preset = ttk.Combobox(ventana, values=[t for _k, t in cosido.PRESETS_SURCO], state="readonly")
        preset.current(0)
        preset.pack(fill="x", padx=18)
        pista = etiqueta(ventana, "", wraplength=480, tam=8)
        pista.pack(fill="x", padx=18, pady=(8, 0))
        caja_avisos = tk.Frame(ventana, bg=PANEL)
        caja_avisos.pack(fill="x", padx=18, pady=(4, 0))

        listos = {"rgb": None, "ms": None}  # None: todavía revisando; True/False cuando se sabe
        revisando = {"turno": 0, "bloqueado": False, "estimado": ""}

        def mostrar_revision(resultado: dict | None, turno: int) -> None:
            """Lo que encontró revision.revisar: bloqueos y avisos con color, y el tiempo estimado."""
            if not ventana.winfo_exists() or turno != revisando["turno"]:
                return
            for hijo in caja_avisos.winfo_children():
                hijo.destroy()
            if resultado is None:
                etiqueta(caja_avisos, "Revisando las fotos…", fg=TENUE, tam=8).pack(fill="x")
                revisando.update(bloqueado=False, estimado="")
            else:
                colores = {"bloqueo": "#fca5a5", "aviso": AVISO, "info": TENUE}
                for nivel, texto in resultado["avisos"]:
                    etiqueta(caja_avisos, texto, fg=colores.get(nivel, TENUE), tam=8, wraplength=480, justify="left").pack(fill="x", pady=1)
                revisando["bloqueado"] = resultado["bloqueado"]
                if resultado["estimado_s"]:
                    quien = "según tus cosidos anteriores" if resultado["estimado_propio"] else "de referencia: varía según la computadora"
                    revisando["estimado"] = f"Tiempo estimado: unos {max(1, round(resultado['estimado_s'] / 60))} minutos ({quien})."
                    etiqueta(caja_avisos, revisando["estimado"], fg=TENUE, tam=8, wraplength=480, justify="left").pack(fill="x", pady=1)
            mostrar_motor()

        def revisar_en_hilo() -> None:
            if not vuelos:
                return
            revisando["turno"] += 1
            turno = revisando["turno"]
            nombre, clave = vuelos[elegido.current()]["name"], cosido.SENSORES[sensor.current()][0]
            clave_preset = cosido.PRESETS_SURCO[preset.current()][0]
            mostrar_revision(None, turno)

            def trabajo():
                try:
                    resultado = revision.revisar(nombre, clave, self.project.id, clave_preset)
                except Exception:  # noqa: BLE001 - la revisión es una ayuda: sin ella se puede procesar igual
                    logging.exception("No se pudo revisar el vuelo")
                    resultado = {"avisos": [], "bloqueado": False, "estimado_s": None}
                self.app.en_ventana(lambda: mostrar_revision(resultado, turno))

            threading.Thread(target=trabajo, daemon=True, name="revision-vuelo").start()

        def refrescar(_e=None):
            ms = cosido.SENSORES[sensor.current()][0] == "ms"
            preset.configure(state="readonly")
            vuelo = vuelos[elegido.current()] if vuelos else None
            textos = []
            if ms:
                textos.append("Las 4 bandas se alinean entre sí y se pasan a reflectancia con el sensor de sol del dron.")
            if vuelo:
                omitidas = vuelo["ms"] if not ms else vuelo["rgb"]
                usadas = vuelo["rgb"] if not ms else vuelo["ms"]
                textos.append(f"Se usan {usadas} fotos." + (f" Se omiten {omitidas} del otro sensor." if omitidas else ""))
            textos.append("Dejá la computadora enchufada y despierta.")
            pista.configure(text=" ".join(textos))
            mostrar_motor()
            revisar_en_hilo()

        botones = tk.Frame(ventana, bg=PANEL)
        empezar = boton(botones, "Generar ortomosaico", lambda: None, fondo=BLANCO, frente="#111111", state="disabled")
        for combo in (elegido, sensor, preset):
            combo.bind("<<ComboboxSelected>>", refrescar)
        botones.pack(anchor="e", padx=18, pady=14)

        def mostrar_motor():
            if not ventana.winfo_exists():
                return
            listo = listos["rgb"]
            if listo is None:
                motor.configure(text="Revisando el motor…", fg=AVISO)
            elif listo:
                motor.configure(text="Surco listo: corre en esta computadora, sin instalar nada más.", fg="#86efac")
            else:
                motor.configure(text=f"Surco no puede correr acá: {faltante.get('rgb') or 'faltan librerías'}", fg="#fca5a5")
            empezar.configure(state="normal" if (listo and vuelos and not revisando["bloqueado"]) else "disabled")

        faltante: dict[str, str | None] = {}

        def consultar():
            faltante["rgb"] = surco.disponible()
            listos["rgb"] = faltante["rgb"] is None
            self.app.en_ventana(mostrar_motor)

        refrescar()
        threading.Thread(target=consultar, daemon=True).start()

        def arrancar():
            if not vuelos:
                return
            vuelo = vuelos[elegido.current()]["name"]
            clave_sensor = cosido.SENSORES[sensor.current()][0]
            clave_preset = cosido.PRESETS_SURCO[preset.current()][0]
            ventana.destroy()
            self._tarea(
                "Enviando vuelo al motor…",
                lambda: cosido.empezar(self.project.id, vuelo, clave_preset, clave_sensor),
                lambda _r: (self.dibujar_capas(), self.app.vigilar_cosidos()),
                "No se pudo iniciar el vuelo",
            )

        empezar.configure(command=arrancar)
        empezar.pack(side="right", padx=(0, 8))
        boton(botones, "Cerrar", ventana.destroy).pack(side="right")
        centrar(ventana)

    def ver_avance(self) -> None:
        ventana = dialogo(self.root, "Avance del cosido", 640)
        ventana.resizable(True, True)
        texto = tk.Text(ventana, height=24, width=96, bg="#101410", fg=SUAVE, relief="flat", font=("Consolas", 8), wrap="word")
        texto.pack(fill="both", expand=True, padx=12, pady=12)

        def actualizar():
            if not ventana.winfo_exists():
                return
            texto.configure(state="normal")
            texto.delete("1.0", "end")
            texto.insert("1.0", cosido.registro(self.project.id) or "Todavía no hay registro.")
            texto.see("end")
            texto.configure(state="disabled")
            ventana.after(2000, actualizar)

        actualizar()
        centrar(ventana)
        ventana.grab_release()

    def cosido_terminado(self, estado: dict) -> None:
        """Lo que hace la web cuando el trabajo de ODM termina."""
        if estado.get("status") == "completed":
            self.visible["multispectral" if estado.get("sensor") == "ms" else "orthomosaic"] = True
            self.app.error.set("")
            self.app.estado.set(estado.get("message") or "Ortomosaico listo")
        elif estado.get("status") == "failed":
            self.app.error.set(_falla(estado))
        elif estado.get("status") == "canceled":
            self.app.estado.set("Cosido cancelado")
        self.recargar()

    def cancelar_cosido(self) -> None:
        if not messagebox.askyesno("Papa Field", "¿Cancelar el cosido? Lo hecho hasta ahora se pierde.", parent=self.root):
            return
        self._tarea(
            "Cancelando el cosido…",
            lambda: cosido.cancelar(self.project.id),
            lambda estado: self.cosido_terminado(estado),
            "No se pudo cancelar",
        )


def _fila_ref(padre: tk.Frame, rango: str, significado: str) -> None:
    marco = tk.Frame(padre, bg=PANEL)
    marco.pack(fill="x", padx=12)
    etiqueta(marco, rango, fg="#d4d4d8", tam=8, width=11).pack(side="left", anchor="n")
    etiqueta(marco, significado, tam=8, wraplength=220).pack(side="left", fill="x")


def _curva(padre: tk.Frame, titulo: str, flights: list[dict], clave: str, actual: str, dominio, formato) -> None:
    """LotCurve: el valor de cada vuelo fechado, en orden."""
    puntos = [(f, f[clave]) for f in flights if f.get(clave) is not None and f.get("flight_started_at")]
    if len(puntos) < 2:
        return
    etiqueta(padre, titulo.upper(), tam=8).pack(fill="x", padx=12, pady=(8, 0))
    canvas = tk.Canvas(padre, height=70, bg="#111114", highlightthickness=0)
    canvas.pack(fill="x", padx=12, pady=2)

    def dibujar(_e=None):
        canvas.delete("all")
        ancho = max(60, canvas.winfo_width())
        valores = [v for _f, v in puntos]
        lo, hi = dominio if dominio else (min(valores), max(valores))
        if hi <= lo:
            hi = lo + 1e-6
        coords = []
        for posicion, (_f, valor) in enumerate(puntos):
            x = 14 + posicion * (ancho - 28) / max(1, len(puntos) - 1)
            y = 60 - (valor - lo) / (hi - lo) * 48
            coords.append((x, y))
        canvas.create_line(*[v for p in coords for v in p], fill="#38bdf8", width=2)
        for (f, valor), (x, y) in zip(puntos, coords):
            color = BLANCO if f["id"] == actual else "#38bdf8"
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline="")
            canvas.create_text(x, y - 9, text=formato(valor), fill=SUAVE, font=(FUENTE, tam_letra(7)))

    canvas.bind("<Configure>", dibujar)


def _resumen_clima(weather: dict | None, sky: str = "") -> str:
    """weatherSummary del Inspector."""
    label = sky or (weather or {}).get("label")
    if not label and (weather or {}).get("temperature_c") is None:
        return "Sin datos"
    partes = [label] if label else []
    if (weather or {}).get("temperature_c") is not None:
        partes.append(f"{weather['temperature_c']:.0f} °C")
    if (weather or {}).get("wind_kmh") is not None:
        partes.append(f"{weather['wind_kmh']:.0f} km/h")
    return " · ".join(partes)


def _fecha_ar(valor: datetime | None) -> str:
    valor = as_utc(valor)
    if valor is None:
        return "—"
    return valor.astimezone(ART).strftime("%d/%m/%Y, %H:%M:%S")


def _fecha_corta(valor) -> str:
    valor = as_utc(valor)
    return valor.astimezone(ART).strftime("%d/%m/%Y") if valor else "sin fecha"


def _reloj(segundos: float) -> str:
    total = max(0, int(round(segundos)))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _plata(valor: float) -> str:
    """money de CultivoPanel: $ redondeado, con punto de miles."""
    return "$ " + f"{round(valor):,}".replace(",", ".")


def _bytes(valor: int) -> str:
    if not valor:
        return "—"
    if valor >= 1_073_741_824:
        return f"{valor / 1_073_741_824:.1f} GB"
    if valor >= 1_048_576:
        return f"{valor / 1_048_576:.0f} MB"
    return f"{max(1, round(valor / 1024))} KB"


def _transcurrido(estado: dict) -> float:
    inicio = as_utc(estado.get("started_at"))
    if inicio is None:
        return 0.0
    fin = as_utc(estado.get("finished_at")) or datetime.now(timezone.utc)
    return max(0.0, (fin - inicio).total_seconds())


def _hectareas_lote(zonas) -> float:
    """loteHectares del Inspector."""
    lote = next((z for z in zonas if z.role == "boundary"), None)
    if lote:
        return lote.area_ha
    clases = [z for z in zonas if z.role == "vari_class"]
    if clases:
        return sum(z.area_ha for z in clases)
    return sum(z.area_ha for z in zonas)


def _a_entrada_art(valor) -> str:
    """toArtInput de InfoTab: UTC a hora argentina, para editar."""
    valor = as_utc(valor)
    return valor.astimezone(ART).strftime("%Y-%m-%d %H:%M") if valor else ""


def _desde_entrada_art(texto: str) -> datetime | None:
    """fromArtInput: lo escrito se lee como hora argentina (-03:00). Vacío borra la fecha."""
    texto = texto.strip().replace("T", " ")
    if not texto:
        return None
    formato = "%Y-%m-%d %H:%M" if " " in texto else "%Y-%m-%d"
    return datetime.strptime(texto, formato).replace(tzinfo=timezone(timedelta(hours=-3)))


def _falla(estado: dict) -> str:
    return f"Falló a los {_reloj(_transcurrido(estado))}. {estado.get('message') or 'Error al procesar el vuelo'}"
