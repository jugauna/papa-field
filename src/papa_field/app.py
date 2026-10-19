"""Ventana principal de Papa Field, la versión de escritorio de Papa Analytics."""

from __future__ import annotations

import logging
import os
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import papa_field
from papa_field import api, backend, configuracion, cosido, licencia, portal, proyectos_io
from papa_field.rutas import carpeta_datos, ruta_icono
from papa_field.widgets import (
    tam_letra,
    AVISO,
    BLANCO,
    BORDE,
    FONDO,
    FUENTE,
    PANEL,
    PELIGRO,
    SUAVE,
    TARJETA,
    TENUE,
    TEXTO,
    VERDE,
    Desplazable,
    boton,
    centrar,
    confirmar_borrado,
    dialogo,
    entrada,
    estilo_ttk,
    etiqueta,
    nota,
    pedir_texto,
    px,
)


ENVIO_CADA_MS = 30 * 60 * 1000  # errores e informes de cosido, con la app abierta


def main() -> None:
    _preparar_windows()
    _configurar_registro()
    portal.instalar_anotador()
    # Como el lifespan del backend: esquema con Alembic y tareas cortadas marcadas como fallidas.
    backend.iniciar()
    root = tk.Tk()
    Aplicacion(root)
    root.mainloop()
    # Cerrada la ventana, se sale sin esperar a los hilos que quedan: el pool de teselas del
    # mapa satelital bajaba todo lo encolado antes de dejar terminar el proceso, y en Mac la app
    # quedaba "sin responder" (y al actualizar, macOS reabría esa en vez de la nueva). Los
    # cosidos y Surco para la web son procesos aparte y siguen.
    logging.shutdown()
    os._exit(0)


class Aplicacion:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.config = configuracion.leer()
        self.estado = tk.StringVar(value="")
        self.ocupado = tk.StringVar(value="")
        self.error = tk.StringVar(value="")
        self.espacio = None
        self.project_abierto = None
        self.vuelo_elegido: str | None = None
        self._resultados: queue.Queue = queue.Queue()
        self._vigilando = False

        root.title("Papa Field")
        root.configure(bg=FONDO)
        root.option_add("*Font", f"{{{FUENTE}}} 9")
        root.report_callback_exception = self._error_inesperado
        estilo_ttk(root)
        icono = ruta_icono()
        if icono is not None:
            try:
                root.iconbitmap(str(icono))
            except tk.TclError:
                logging.exception("No se pudo cargar el icono")
        root.bind("<Control-n>", lambda _e: self.nuevo_proyecto())
        self._armar()
        self._ubicar()
        root.after(60, self._atender)
        root.protocol("WM_DELETE_WINDOW", self._cerrar)

        ultimo = self.config.get("ultimo_proyecto_id")
        if ultimo:
            self.abrir_proyecto(ultimo, avisar=False)
        else:
            self.ver_proyectos()
        self.vigilar_cosidos()
        root.after(3000, self._portal_al_abrir)
        root.after(2000, self._nodo_al_abrir)
        root.after(ENVIO_CADA_MS, self._enviar_periodico)

    def _nodo_al_abrir(self) -> None:
        """Si esta computadora cose para la web, que Surco esté prendido: al actualizar la app el
        instalador lo cierra y si no volvería recién en el próximo inicio de Windows."""
        if sys.platform != "win32":
            return
        from papa_field import nodo

        def trabajo():
            try:
                if nodo.arranca_con_windows() and not nodo.contesta():
                    nodo.encender()
            except Exception:  # noqa: BLE001 - la app abre igual; queda anotado para el portal
                logging.exception("No se pudo prender Surco para la web")

        threading.Thread(target=trabajo, daemon=True, name="surco-web").start()

    # --- marco --------------------------------------------------------------------------

    def _armar(self) -> None:
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_columnconfigure(0, weight=1)
        barra = tk.Frame(self.root, bg="#0a0a0b", height=50)
        barra.grid(row=0, column=0, sticky="ew")
        barra.grid_propagate(False)
        barra.grid_columnconfigure(1, weight=1)
        marca = tk.Frame(barra, bg="#0a0a0b")
        marca.grid(row=0, column=0, sticky="w", padx=16, pady=10)
        logo = tk.Canvas(marca, width=24, height=24, bg="#0a0a0b", highlightthickness=0)
        logo.create_rectangle(0, 0, 24, 24, fill=VERDE, outline="")
        logo.create_text(12, 12, text="P", fill=BLANCO, font=(FUENTE, tam_letra(11), "bold"))
        logo.pack(side="left")
        etiqueta(marca, "Papa Field", fg=TEXTO, bg="#0a0a0b", tam=12, negrita=True).pack(side="left", padx=8)
        nav = tk.Frame(barra, bg="#0a0a0b")
        nav.grid(row=0, column=1)
        self._nav = {}
        for clave, texto, comando in (("proyectos", "Proyectos", self.ver_proyectos), ("deposito", "Depósito", self.ver_deposito)):
            lbl = tk.Label(nav, text=texto, bg="#0a0a0b", fg=SUAVE, padx=14, pady=14, cursor="hand2", font=(FUENTE, tam_letra(10)))
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda _e, c=comando: c())
            self._nav[clave] = lbl
        derecha = tk.Frame(barra, bg="#0a0a0b")
        derecha.grid(row=0, column=2, sticky="e", padx=14)
        etiqueta(derecha, "", fg=TENUE, bg="#0a0a0b", tam=8, textvariable=self.estado).pack(side="left", padx=10)
        self._licencia = tk.Label(derecha, text="", bg="#0a0a0b", cursor="hand2", font=(FUENTE, tam_letra(9)))
        self._licencia.pack(side="left", padx=(0, 14))
        self._licencia.bind("<Button-1>", lambda _e: self.dialogo_configuracion())
        self.mostrar_licencia()
        ajustes = tk.Label(derecha, text="Configuración", bg="#0a0a0b", fg=SUAVE, cursor="hand2", font=(FUENTE, tam_letra(9)))
        ajustes.pack(side="left")
        ajustes.bind("<Button-1>", lambda _e: self.dialogo_configuracion())
        self.cuerpo = tk.Frame(self.root, bg=FONDO)
        self.cuerpo.grid(row=1, column=0, sticky="nsew")
        self.cuerpo.grid_rowconfigure(0, weight=1)
        self.cuerpo.grid_columnconfigure(0, weight=1)

    def mostrar_licencia(self) -> None:
        """Días de prueba que quedan, o solo lectura, en la barra (licencia.py)."""
        estado = licencia.estado()
        color = PELIGRO if estado.solo_lectura else AVISO if estado.dias is not None and estado.dias <= 7 else SUAVE
        self._licencia.configure(text=estado.texto(), fg=color)

    def _limpiar(self, vista: str) -> None:
        for clave, lbl in self._nav.items():
            activa = clave == vista
            lbl.configure(fg=TEXTO if activa else SUAVE, font=(FUENTE, tam_letra(10), "bold" if activa else "normal"))
        for hijo in self.cuerpo.winfo_children():
            hijo.destroy()
        self.espacio = None
        self.error.set("")

    # --- tareas en segundo plano --------------------------------------------------------

    def tarea(self, mensaje: str, funcion, ok=None, error: str = "") -> None:
        """Corre `funcion` en un hilo. `ok(resultado)` vuelve al hilo de la ventana."""
        if self.ocupado.get():
            self.estado.set("Esperá a que termine lo que está corriendo.")
            return
        self.ocupado.set(mensaje)
        self.error.set("")

        def trabajo():
            try:
                resultado = funcion()
            except api.ErrorUsuario as exc:
                self._resultados.put(("error", str(exc), error))
                return
            except Exception as exc:  # noqa: BLE001 - se muestra y se registra
                logging.exception("Falló: %s", mensaje)
                self._resultados.put(("error", f"{exc}", error))
                return
            self._resultados.put(("ok", resultado, ok))

        threading.Thread(target=trabajo, daemon=True).start()

    def tarea_web(self, project_id: str, mensaje: str, inicio, ok=None, error: str = "") -> None:
        """Un cálculo en segundo plano de la web: el endpoint devuelve la tarea (TaskStartOut) y se
        consulta GET /projects/{id}/tasks/{task_id} hasta que termina, como hace el frontend."""
        if self.ocupado.get():
            self.estado.set("Esperá a que termine lo que está corriendo.")
            return
        self.error.set("")
        try:
            tarea = inicio()
        except api.ErrorUsuario as exc:
            self.error.set(f"{error}: {exc}" if error else str(exc))
            return
        comienzo = time.monotonic()
        self.ocupado.set(mensaje)

        def mirar():
            try:
                estado = api.tarea(project_id, tarea.id)
            except api.ErrorUsuario as exc:
                self.ocupado.set("")
                self.error.set(str(exc))
                return
            if estado.status == "running":
                segundos = int(time.monotonic() - comienzo)
                self.ocupado.set(f"{mensaje} {segundos // 60}:{segundos % 60:02d}" if segundos >= 5 else mensaje)
                self.root.after(400, mirar)
                return
            self.ocupado.set("")
            if estado.status == "completed":
                if ok:
                    ok(estado.result)
            else:
                texto = estado.message or "Falló el cálculo"
                self.error.set(f"{error}: {texto}" if error else texto)

        self.root.after(400, mirar)

    def en_ventana(self, funcion) -> None:
        """Desde un hilo: la función corre después en el hilo de la ventana (Tkinter no es thread-safe)."""
        self._resultados.put(("llamar", funcion, None))

    def _atender(self) -> None:
        try:
            while True:
                tipo, valor, extra = self._resultados.get_nowait()
                if tipo == "llamar":
                    try:
                        valor()
                    except tk.TclError:
                        pass  # la pantalla que lo pidió ya se cerró
                    continue
                self.ocupado.set("")
                if tipo == "ok":
                    if extra:
                        extra(valor)
                else:
                    texto = f"{extra}: {valor}" if extra and valor else (valor or extra or "Error")
                    self.error.set(texto)
                    if self.espacio is None:
                        messagebox.showerror("Papa Field", texto, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(60, self._atender)

    def _error_inesperado(self, tipo, valor, rastro) -> None:
        logging.error("Error en la ventana", exc_info=(tipo, valor, rastro))
        self.error.set(f"Algo falló: {valor}. Quedó anotado en papa-field.log.")
        self.ocupado.set("")

    # --- cosido en curso ---------------------------------------------------------------

    def vigilar_cosidos(self) -> None:
        if self._vigilando:
            return
        self._vigilando = True
        self.root.after(1000, self._revisar_cosidos)

    def _revisar_cosidos(self) -> None:
        def trabajo():
            terminados = []
            seguir = False
            for project in api.proyectos():
                estado = cosido.estado(project.id)
                if estado.get("status") not in {"running", "ingesting"}:
                    continue
                if estado.get("status") == "running" and "exit_code" not in estado:
                    seguir = True
                    continue
                if estado.get("status") == "running":
                    terminados.append((project.id, cosido.revisar(project.id)))
            self.en_ventana(lambda: self._cosidos_revisados(terminados, seguir))

        threading.Thread(target=trabajo, daemon=True).start()

    def _cosidos_revisados(self, terminados: list, seguir: bool) -> None:
        if terminados:
            self._enviar_pendientes()  # el informe del cosido llega apenas termina
        for project_id, estado in terminados:
            if self.espacio is not None and self.espacio.project.id == project_id:
                self.espacio.cosido_terminado(estado)
            else:
                self.estado.set(estado.get("message") or "Terminó un cosido")
        if self.espacio is not None:
            self.espacio.dibujar_capas()
        if seguir:
            self.root.after(5000, self._revisar_cosidos)
        else:
            self._vigilando = False

    # --- proyectos ------------------------------------------------------------------------

    def ver_proyectos(self) -> None:
        self._limpiar("proyectos")
        self.root.title("Papa Field")
        marco = tk.Frame(self.cuerpo, bg=FONDO)
        marco.grid(row=0, column=0, sticky="nsew")
        marco.grid_rowconfigure(1, weight=1)
        marco.grid_columnconfigure(0, weight=1)
        cabeza = tk.Frame(marco, bg=FONDO)
        cabeza.grid(row=0, column=0, sticky="ew", padx=28, pady=(22, 6))
        importar = etiqueta(cabeza, "Importar proyecto…", fg=SUAVE, bg=FONDO, tam=9, cursor="hand2")
        importar.pack(side="right", anchor="n", pady=(6, 0))
        importar.bind("<Button-1>", lambda _e: self.importar_proyecto())
        etiqueta(cabeza, "Todos los proyectos", fg=TEXTO, bg=FONDO, tam=17, negrita=True).pack(anchor="w")
        etiqueta(cabeza, "Los lotes quedan en esta computadora, en una base igual a la de la web.", bg=FONDO).pack(anchor="w", pady=(4, 0))
        lista = Desplazable(marco, bg=FONDO)
        lista.marco.grid(row=1, column=0, sticky="nsew", padx=20, pady=(8, 16))
        try:
            items = api.proyectos()
        except api.ErrorUsuario as exc:
            self.error.set(str(exc))
            items = []
        for indice, project in enumerate(items):
            self._tarjeta(lista.interior, project).grid(row=indice // 3, column=indice % 3, padx=8, pady=8, sticky="nsew")
        nueva = tk.Frame(lista.interior, bg=FONDO, highlightthickness=1, highlightbackground=BORDE, cursor="hand2")
        texto = etiqueta(nueva, "+  Nuevo proyecto", fg=SUAVE, bg=FONDO, tam=11, anchor="center", cursor="hand2")
        texto.pack(expand=True, fill="both", pady=40)
        for widget in (nueva, texto):
            widget.bind("<Button-1>", lambda _e: self.nuevo_proyecto())
        posicion = len(items)
        nueva.grid(row=posicion // 3, column=posicion % 3, padx=8, pady=8, sticky="nsew")
        for columna in range(3):
            lista.interior.grid_columnconfigure(columna, weight=1, uniform="tarjetas")

    def importar_proyecto(self) -> None:
        """Abre un .papafield que exportó otra Papa Field. Crea un proyecto nuevo: nunca pisa uno existente."""
        archivo = filedialog.askopenfilename(
            parent=self.root,
            title="Importar proyecto",
            filetypes=[("Proyecto de Papa Field", "*" + proyectos_io.EXTENSION), ("Todos", "*.*")],
        )
        if not archivo:
            return
        self.tarea(
            "Importando el proyecto (puede tardar unos minutos)…",
            lambda: proyectos_io.importar(Path(archivo)),
            lambda proyecto: (self.estado.set(f"Proyecto importado: {proyecto.name}"), self.abrir_proyecto(proyecto.id, avisar=False)),
            "No se pudo importar el proyecto",
        )

    def _tarjeta(self, padre: tk.Misc, project) -> tk.Frame:
        tarjeta = tk.Frame(padre, bg=TARJETA, highlightthickness=1, highlightbackground=BORDE, cursor="hand2")
        cabeza = tk.Frame(tarjeta, bg=TARJETA)
        cabeza.pack(fill="x", padx=14, pady=(10, 0))
        etiqueta(cabeza, "▣", fg=VERDE, bg=TARJETA, tam=13).pack(side="left")
        borrar = etiqueta(cabeza, "Borrar proyecto", fg=TENUE, bg=TARJETA, tam=8, cursor="hand2")
        borrar.pack(side="right")
        borrar.bind("<Button-1>", lambda _e, p=project: self._borrar_proyecto(p))
        nombre = etiqueta(tarjeta, project.name, fg=TEXTO, bg=TARJETA, tam=12, negrita=True, cursor="hand2")
        nombre.pack(fill="x", padx=14, pady=(10, 0))
        capas = project.layer_count
        zonas = project.zone_count
        detalle_texto = f"{capas} {'capa' if capas == 1 else 'capas'}  ·  {zonas} {'zona' if zonas == 1 else 'zonas'}"
        detalle = etiqueta(tarjeta, detalle_texto, bg=TARJETA, cursor="hand2")
        detalle.pack(fill="x", padx=14, pady=(4, 12))
        if not capas:
            etiqueta(tarjeta, "A este proyecto le faltan datos", fg=TENUE, bg=TARJETA, tam=8).pack(fill="x", padx=14, pady=(0, 12))
        for widget in (tarjeta, nombre, detalle):
            widget.bind("<Button-1>", lambda _e, p=project: self.abrir_proyecto(p.id))
        return tarjeta

    def nuevo_proyecto(self) -> None:
        def crear(nombre: str):
            try:
                project = api.crear_proyecto(nombre)
            except api.ErrorUsuario as exc:
                return str(exc)
            self.abrir_proyecto(project.id)
            return None

        pedir_texto(self.root, "Nuevo proyecto", "Nombre del proyecto", crear, "Proyecto sin nombre")

    def _borrar_proyecto(self, project) -> None:
        def borrar():
            try:
                api.borrar_proyecto(project.id)
            except api.ErrorUsuario as exc:
                self.error.set(f"No se pudo eliminar: {exc}")
                return
            if self.config.get("ultimo_proyecto_id") == project.id:
                self.guardar_config(ultimo_proyecto_id="")
            self.ver_proyectos()

        confirmar_borrado(
            self.root,
            "Borrar proyecto",
            "Se borran el proyecto, sus capas y sus zonas de esta computadora. El Depósito no se toca.",
            project.name,
            "Escribí el nombre del proyecto para confirmar",
            "Borrar proyecto",
            borrar,
        )

    def abrir_proyecto(self, identificador: str, avisar: bool = True) -> None:
        """La pantalla abre enseguida con lo básico; el detalle (GET /projects/{id}) llega en segundo plano."""
        from app.schemas import ProjectDetail

        try:
            basico = next((p for p in api.proyectos() if p.id == identificador), None)
        except api.ErrorUsuario as exc:
            basico, motivo = None, str(exc)
        else:
            motivo = "Proyecto no encontrado"
        if basico is None:
            logging.warning("No se pudo abrir el proyecto %s: %s", identificador, motivo)
            if avisar:
                messagebox.showerror("Papa Field", motivo, parent=self.root)
            self.ver_proyectos()
            return
        project = ProjectDetail(**basico.model_dump(), layers=[])
        from papa_field.espacio import Espacio

        self._limpiar("")
        self.guardar_config(ultimo_proyecto_id=project.id)
        self.project_abierto = project
        self.root.title(f"Papa Field — {project.name}")
        self.espacio = Espacio(self, self.cuerpo, project)

    # --- depósito -------------------------------------------------------------------------

    def ver_deposito(self) -> None:
        """deposito/page.tsx: carpetas a la izquierda (con la card Nueva carpeta) y los archivos de la elegida a la derecha."""
        self._limpiar("deposito")
        self.root.title("Papa Field — Depósito")
        marco = tk.Frame(self.cuerpo, bg=FONDO)
        marco.grid(row=0, column=0, sticky="nsew", padx=28, pady=20)
        marco.grid_columnconfigure(0, weight=1)
        marco.grid_rowconfigure(3, weight=1)
        etiqueta(marco, "Depósito", fg=TEXTO, bg=FONDO, tam=17, negrita=True).grid(row=0, column=0, sticky="w")
        etiqueta(
            marco,
            "Creá una carpeta con fecha y lote, después agregá las fotos del vuelo. Se aceptan JPEG, TIFF, PNG y los "
            "archivos .mrk, .txt, .json y .csv del dron, hasta 90 MB por archivo. Si se corta, al repetir saltea las que ya están.",
            bg=FONDO,
            wraplength=900,
        ).grid(row=1, column=0, sticky="w", pady=(4, 4))
        vuelos = api.vuelos()
        self._procesados = cosido.vuelos_procesados()
        try:
            libre = shutil.disk_usage(carpeta_datos()).free
        except OSError:
            libre = None
        total = sum(v["bytes"] for v in vuelos)
        etiqueta(
            marco,
            f"El Depósito ocupa {_bytes(total)} en {len(vuelos)} carpetas" + (f" y quedan {_bytes(libre)} libres en este disco." if libre is not None else "."),
            bg=FONDO,
            fg=TENUE,
            tam=8,
        ).grid(row=2, column=0, sticky="w", pady=(0, 10))

        cuerpo = tk.Frame(marco, bg=FONDO)
        cuerpo.grid(row=3, column=0, sticky="nsew")
        cuerpo.grid_columnconfigure(0, minsize=px(cuerpo, 290))
        cuerpo.grid_columnconfigure(1, weight=1)
        cuerpo.grid_rowconfigure(0, weight=1)
        izquierda = tk.Frame(cuerpo, bg=FONDO, width=px(cuerpo, 290))
        izquierda.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        izquierda.grid_columnconfigure(0, weight=1)
        izquierda.grid_rowconfigure(1, weight=1)
        self._nueva_carpeta(izquierda)

        nombres = [v["name"] for v in vuelos]
        if self.vuelo_elegido not in nombres:
            self.vuelo_elegido = nombres[0] if nombres else None
        carpetas = tk.Frame(izquierda, bg=PANEL, highlightthickness=1, highlightbackground=BORDE)
        carpetas.grid(row=1, column=0, sticky="nsew", pady=(16, 0))
        etiqueta(carpetas, "CARPETAS", fg=TENUE, tam=8).pack(fill="x", padx=12, pady=(8, 6))
        tk.Frame(carpetas, bg=BORDE, height=1).pack(fill="x")
        lista = Desplazable(carpetas)
        lista.marco.pack(fill="both", expand=True, padx=6, pady=6)
        if not vuelos:
            etiqueta(lista.interior, "Todavía no hay vuelos en el Depósito.").pack(anchor="w", padx=6, pady=8)
        self._deposito = {"cuerpo": cuerpo, "vuelos": vuelos, "filas": {}, "detalle": None}
        for vuelo in vuelos:
            self._fila_vuelo(lista.interior, vuelo)
        elegido = next((v for v in vuelos if v["name"] == self.vuelo_elegido), None)
        self._detalle_vuelo(cuerpo, elegido)

    def _nueva_carpeta(self, padre: tk.Misc) -> None:
        card = tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE)
        card.grid(row=0, column=0, sticky="ew")
        etiqueta(card, "NUEVA CARPETA", fg=TENUE, tam=8).pack(fill="x", padx=12, pady=(10, 6))
        nombre = entrada(card, "", 20)
        nombre.pack(fill="x", padx=12, ipady=5)
        etiqueta(card, "Ej.: 2026-09-18_2-ruta", fg=TENUE, tam=8).pack(fill="x", padx=12, pady=(2, 0))
        error = etiqueta(card, "", fg=PELIGRO, tam=8, wraplength=250, justify="left")

        def crear(_e=None):
            texto = nombre.get().strip()
            if len(texto) < 2:
                error.configure(text="Nombre: 2–80 caracteres (letras, números, . _ -)")
                return
            try:
                fila = api.crear_vuelo(texto)
            except (api.ErrorUsuario, ValueError) as exc:
                error.configure(text=str(exc))
                return
            self.vuelo_elegido = fila["name"]
            self.ver_deposito()

        boton(card, "Crear", crear, fondo=BLANCO, frente="#111111").pack(fill="x", padx=12, pady=(8, 4))
        error.pack(fill="x", padx=12, pady=(0, 8))
        nombre.bind("<Return>", crear)

    def _fila_vuelo(self, padre: tk.Misc, vuelo: dict) -> None:
        activo = vuelo["name"] == self.vuelo_elegido
        fondo = "#1e3324" if activo else PANEL
        borde = "#10b981" if activo else PANEL
        fila = tk.Frame(padre, bg=fondo, highlightthickness=1, highlightbackground=borde, cursor="hand2")
        fila.pack(fill="x", pady=2)
        fotos = f"{vuelo['rgb']} RGB · {vuelo['ms']} multiespectrales" if vuelo["ms"] > 0 else f"{vuelo['images']} fotos"
        detalle = f"{fotos} · {_bytes(vuelo['bytes'])}"
        if vuelo.get("mosaicos"):
            detalle += f" · {vuelo['mosaicos']} mosaicos"
        hecho = self._procesados.get(vuelo["name"])
        if hecho:
            detalle += " · procesada"
        titulo = etiqueta(fila, vuelo["name"], fg=TEXTO, bg=fondo, negrita=True, anchor="w", cursor="hand2")
        titulo.pack(fill="x", padx=10, pady=(6, 0))
        sub = etiqueta(fila, detalle, bg=fondo, tam=8, anchor="w", cursor="hand2")
        sub.pack(fill="x", padx=10, pady=(0, 6))
        for widget in (fila, titulo, sub):
            widget.bind("<Button-1>", lambda _e, n=vuelo["name"]: self._elegir_vuelo(n))
        self._deposito["filas"][vuelo["name"]] = (fila, titulo, sub)

    def _elegir_vuelo(self, nombre: str) -> None:
        """Cambiar de carpeta toca solo el resaltado y el panel de archivos. Antes rehacía toda la
        pantalla (resumen de todas las carpetas y ~1.200 widgets): ~2 s por clic con 11.000 fotos."""
        self.vuelo_elegido = nombre
        deposito = getattr(self, "_deposito", None)
        if not deposito or not deposito["cuerpo"].winfo_exists() or nombre not in deposito["filas"]:
            self.ver_deposito()
            return
        for clave, (fila, titulo, sub) in deposito["filas"].items():
            activo = clave == nombre
            fondo, borde = ("#1e3324", "#10b981") if activo else (PANEL, PANEL)
            for widget in (fila, titulo, sub):
                widget.configure(bg=fondo)
            fila.configure(highlightbackground=borde)
        if deposito["detalle"] is not None:
            deposito["detalle"].destroy()
        self._detalle_vuelo(deposito["cuerpo"], next((v for v in deposito["vuelos"] if v["name"] == nombre), None))

    def _detalle_vuelo(self, padre: tk.Misc, vuelo: dict | None) -> None:
        marco = tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE)
        marco.grid(row=0, column=1, sticky="nsew")
        if getattr(self, "_deposito", None):
            self._deposito["detalle"] = marco
        cabeza = tk.Frame(marco, bg=PANEL)
        cabeza.pack(fill="x", padx=14, pady=(10, 8))
        etiqueta(cabeza, "ARCHIVOS", fg=TENUE, tam=8, anchor="w").pack(fill="x")
        etiqueta(cabeza, vuelo["name"] if vuelo else "Elegí una carpeta", fg=TEXTO, negrita=True, anchor="w").pack(
            side="left"
        )
        if vuelo:
            boton(cabeza, "Eliminar", lambda: self._borrar_vuelo(vuelo), fondo=PANEL, frente="#fca5a5").pack(side="right")
        tk.Frame(marco, bg=BORDE, height=1).pack(fill="x")
        if not vuelo:
            nota(marco, "Elegí una carpeta para ver sus archivos.").pack_configure(padx=14, pady=12)
            return
        archivos = api.archivos_vuelo(vuelo["name"])["files"]
        texto = "Continuar subiendo archivos a " + vuelo["name"] if archivos else "Carpeta elegida para subir archivos"
        progreso = etiqueta(marco, "", fg=AVISO, tam=8)
        subir = tk.Label(
            marco,
            text=f"{texto}\nElegí la carpeta con las fotos",
            bg=TARJETA,
            fg="#d4d4d8",
            font=(FUENTE, tam_letra(9)),
            pady=22,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground="#3f3f46",
        )
        subir.pack(fill="x", padx=14, pady=(12, 4))
        subir.bind("<Button-1>", lambda _e: self._agregar_fotos(vuelo["name"], progreso))
        progreso.pack(fill="x", padx=14)
        estado_proceso = _estado_de_proceso(vuelo, self._procesados.get(vuelo["name"]))
        if estado_proceso:
            etiqueta(marco, estado_proceso[0], fg=estado_proceso[1], tam=8, wraplength=640, justify="left", anchor="w").pack(
                fill="x", padx=14, pady=(6, 0)
            )
        if not archivos:
            nota(marco, "Esta carpeta no tiene archivos.").pack_configure(padx=14, pady=8)
            return
        # Un solo widget de texto con todos los archivos: 8.400 filas de etiquetas tardaban ~1 s en armarse.
        caja = tk.Frame(marco, bg=TARJETA)
        caja.pack(fill="both", expand=True, padx=14, pady=(8, 14))
        caja.grid_rowconfigure(0, weight=1)
        caja.grid_columnconfigure(0, weight=1)
        lista = tk.Text(
            caja, bg=TARJETA, fg="#e4e4e7", font=(FUENTE, tam_letra(8)), wrap="none", relief="flat", bd=0,
            highlightthickness=0, padx=10, pady=6, spacing1=2, spacing3=2, cursor="arrow",
        )
        barra = ttk.Scrollbar(caja, orient="vertical", command=lista.yview)
        lista.configure(yscrollcommand=barra.set)
        lista.grid(row=0, column=0, sticky="nsew")
        barra.grid(row=0, column=1, sticky="ns")
        lista.insert("1.0", "\n".join(f"{archivo['name']}\t{_bytes(archivo['bytes'])}" for archivo in archivos))
        lista.bind("<Configure>", lambda _e: lista.configure(tabs=(max(240, lista.winfo_width() - 30), "right")))
        lista.configure(state="disabled")

    def _agregar_fotos(self, vuelo: str, progreso: tk.Label) -> None:
        carpeta = filedialog.askdirectory(parent=self.root, title="Carpeta con las fotos del vuelo")
        if not carpeta:
            return

        def avance(numero, total):
            self.en_ventana(lambda: progreso.winfo_exists() and progreso.configure(text=f"Copiando {numero} de {total}…"))

        def trabajo():
            """La subida de la web (POST /deposito/vuelos/{name}/archivos), archivo por archivo."""
            archivos = sorted(ruta for ruta in Path(carpeta).rglob("*") if ruta.is_file())
            copiados, repetidos, rechazados, enlazados = 0, 0, [], 0
            for numero, ruta in enumerate(archivos, start=1):
                try:
                    fila = api.subir_archivo(vuelo, ruta)
                except api.ErrorUsuario as exc:
                    rechazados.append(f"{ruta.name}: {exc}")
                else:
                    if fila.get("skipped"):
                        repetidos += 1
                    else:
                        copiados += 1
                        enlazados += bool(fila.get("enlazado"))
                avance(numero, len(archivos))
            return copiados, repetidos, rechazados, enlazados

        def listo(resultado):
            copiados, repetidos, rechazados, enlazados = resultado
            texto = f"Se copiaron {copiados} archivos." if copiados != 1 else "Se copió 1 archivo."
            if enlazados:
                texto += f" {enlazados} no ocuparon lugar: estaban en el mismo disco y quedaron enlazados."
            if repetidos:
                texto += f" {repetidos} ya estaban."
            if rechazados:
                texto += f" {len(rechazados)} no se copiaron (tipo, tamaño o archivo ilegible)."
            self.ver_deposito()
            self.estado.set(texto)
            detalle = texto + ("\n\n" + "\n".join(rechazados[:12]) if rechazados else "")
            messagebox.showinfo("Depósito", detalle, parent=self.root)

        self.tarea("Copiando fotos…", trabajo, listo, "Falló la subida")

    def _borrar_vuelo(self, vuelo: dict) -> None:
        def borrar():
            try:
                api.borrar_vuelo(vuelo["name"])
            except api.ErrorUsuario as exc:
                self.error.set(f"No se pudo borrar el vuelo: {exc}")
                return
            self.vuelo_elegido = None
            self.ver_deposito()

        confirmar_borrado(
            self.root,
            "Borrar vuelo",
            f"Se borra la carpeta del vuelo con {vuelo['files']} archivos. Los proyectos no se tocan.",
            vuelo["name"],
            "Escribí el nombre del vuelo para confirmar",
            "Borrar vuelo",
            borrar,
        )

    # --- configuración ---------------------------------------------------------------------

    def guardar_config(self, **cambios) -> None:
        self.config = configuracion.guardar(**cambios)

    def dialogo_configuracion(self) -> None:
        ventana = dialogo(self.root, "Configuración", 480)
        etiqueta(ventana, "Organización (pie del informe)", tam=8).pack(fill="x", padx=18, pady=(14, 2))
        org = entrada(ventana, self.config.get("report_org", ""), 44)
        org.pack(fill="x", padx=18, ipady=4)
        etiqueta(ventana, "Contacto (pie del informe)", tam=8).pack(fill="x", padx=18, pady=(10, 2))
        contacto = entrada(ventana, self.config.get("report_contact", ""), 44)
        contacto.pack(fill="x", padx=18, ipady=4)
        satelital = tk.BooleanVar(value=bool(self.config.get("mapa_satelital")))
        tk.Checkbutton(
            ventana,
            text="Mapa base satelital ESRI (usa internet, queda guardado)",
            variable=satelital,
            bg=PANEL,
            fg=TEXTO,
            activebackground=PANEL,
            activeforeground=TEXTO,
            selectcolor=TARJETA,
        ).pack(anchor="w", padx=14, pady=(8, 0))
        nota(ventana, "El clima del vuelo lo busca el backend de la web en Open-Meteo, como en el servidor.", ancho=440)
        self._seccion_licencia(ventana)
        self._seccion_portal(ventana)
        para_web = self._seccion_nodo(ventana)
        errores = tk.BooleanVar(value=bool(self.config.get("enviar_errores", True)))
        tk.Checkbutton(
            ventana,
            text="Avisar al portal los errores y el resumen de cada cosido (sin datos de proyectos)",
            variable=errores,
            bg=PANEL,
            fg=TEXTO,
            activebackground=PANEL,
            activeforeground=TEXTO,
            selectcolor=TARJETA,
        ).pack(anchor="w", padx=14, pady=(6, 0))
        etiqueta(ventana, f"Datos: {carpeta_datos()}", fg=TENUE, tam=8, wraplength=440).pack(fill="x", padx=18, pady=(12, 0))
        etiqueta(ventana, _texto_version(), fg=TENUE, tam=8).pack(fill="x", padx=18)
        botones = tk.Frame(ventana, bg=PANEL)
        botones.pack(anchor="e", padx=18, pady=14)

        def guardar():
            self.guardar_config(
                report_org=org.get().strip() or "Papa Analytics",
                report_contact=contacto.get().strip(),
                mapa_satelital=satelital.get(),
                enviar_errores=errores.get(),
            )
            backend.actualizar_configuracion()
            if para_web is not None:
                self._aplicar_nodo(para_web.get())
            ventana.destroy()
            if self.espacio is not None:
                self.espacio.visor.set_satelital(satelital.get())
                self.espacio.dibujar_capas()

        boton(botones, "Cancelar", ventana.destroy).pack(side="right")
        boton(botones, "Guardar", guardar, fondo=BLANCO, frente="#111111").pack(side="right", padx=(0, 8))
        centrar(ventana)

    def _seccion_licencia(self, ventana) -> None:
        estado = licencia.estado()
        etiqueta(ventana, "LICENCIA", fg=TENUE, tam=8).pack(fill="x", padx=18, pady=(14, 2))
        color = PELIGRO if estado.solo_lectura else TEXTO
        self._detalle_licencia = etiqueta(ventana, estado.detalle(), fg=color, tam=8, wraplength=440, justify="left")
        self._detalle_licencia.pack(fill="x", padx=18)

    def _licencia_cambio(self) -> None:
        """Después de ingresar o buscar actualización: el portal pudo mandar la licencia."""
        self.mostrar_licencia()
        detalle = getattr(self, "_detalle_licencia", None)
        if detalle is not None and detalle.winfo_exists():
            estado = licencia.estado()
            detalle.configure(text=estado.detalle(), fg=PELIGRO if estado.solo_lectura else TEXTO)

    # --- cosido para la web (Surco con la API de NodeODM) ---------------------------------------

    def _seccion_nodo(self, ventana) -> tk.BooleanVar | None:
        """Solo en Windows: la Yoga cose para la web (papa-analytics) con Surco en el puerto 3001."""
        if sys.platform != "win32":
            return None
        from papa_field import nodo

        etiqueta(ventana, "COSIDO PARA LA WEB", tam=8).pack(fill="x", padx=18, pady=(12, 2))
        estado = etiqueta(ventana, "Revisando…", fg=TENUE, tam=8, wraplength=440)
        estado.pack(fill="x", padx=18)
        activo = tk.BooleanVar(value=nodo.arranca_con_windows())
        tk.Checkbutton(
            ventana,
            text="Coser para Papa Analytics desde esta computadora (arranca con Windows)",
            variable=activo,
            bg=PANEL,
            fg=TEXTO,
            activebackground=PANEL,
            activeforeground=TEXTO,
            selectcolor=TARJETA,
        ).pack(anchor="w", padx=14, pady=(4, 0))
        nota(ventana, "La web le manda las fotos por la red local al puerto 3001, como a NodeODM.", ancho=440)
        firewall = tk.Frame(ventana, bg=PANEL)
        firewall.pack(fill="x", padx=18)

        def permitir():
            for hijo in firewall.winfo_children():
                hijo.destroy()
            etiqueta(firewall, "Esperando el permiso de administrador…", fg=AVISO, tam=8).pack(anchor="w")

            def trabajo():
                try:
                    nodo.permitir_en_firewall()
                    texto, color = "Firewall: la red local ya puede llegar a Surco.", "#86efac"
                except RuntimeError as exc:
                    texto, color = str(exc), "#fca5a5"

                def mostrar():
                    for hijo in firewall.winfo_children():
                        hijo.destroy()
                    etiqueta(firewall, texto, fg=color, tam=8, wraplength=440).pack(anchor="w")

                self.en_ventana(lambda: firewall.winfo_exists() and mostrar())

            threading.Thread(target=trabajo, daemon=True).start()

        def ofrecer_firewall():
            if not firewall.winfo_exists():
                return
            etiqueta(firewall, "El firewall de Windows no deja que la web llegue a Surco.", fg=AVISO, tam=8).pack(anchor="w")
            boton(firewall, "Permitir en el firewall (pide administrador)", permitir).pack(anchor="w", pady=(2, 0))

        def revisar():
            motor = nodo.contesta()
            texto = {
                "surco": ("Surco para la web: prendido en el puerto 3001.", "#86efac"),
                "odm": ("El puerto 3001 lo usa NodeODM (Docker). Para usar Surco: docker compose --profile odm stop nodeodm", AVISO),
                "": ("Surco para la web: apagado.", TENUE),
            }.get(motor, (f"El puerto 3001 lo usa otro programa ({motor}).", AVISO))
            self.en_ventana(lambda: estado.winfo_exists() and estado.configure(text=texto[0], fg=texto[1]))
            # Consultar el firewall tarda unos segundos: va después del estado del motor.
            if nodo.arranca_con_windows() and not nodo.firewall_permite():
                self.en_ventana(ofrecer_firewall)

        threading.Thread(target=revisar, daemon=True).start()
        return activo

    def _aplicar_nodo(self, activo: bool) -> None:
        from papa_field import nodo

        try:
            nodo.arrancar_con_windows(activo)
            if activo:
                nodo.encender()
            else:
                nodo.apagar()
        except RuntimeError as exc:
            self.error.set(str(exc))
            return
        self.estado.set("Surco cose para la web desde esta computadora" if activo else "Surco para la web apagado")

    # --- portal: actualizaciones y errores -----------------------------------------------------

    def _en_hilo(self, funcion, ok, falla) -> None:
        """Para el portal: corre en un hilo y vuelve a la ventana con el resultado o el error,
        sin tocar el estado de "ocupado" de los cálculos."""

        def trabajo():
            try:
                resultado = funcion()
            except portal.ErrorPortal as exc:
                self.en_ventana(lambda e=exc: falla(e))
            except Exception as exc:  # noqa: BLE001 - es un bug: queda anotado para el portal
                logging.exception("Falló la conexión con el portal")
                self.en_ventana(lambda e=exc: falla(e))
            else:
                self.en_ventana(lambda: ok(resultado))

        threading.Thread(target=trabajo, daemon=True).start()

    def _portal_al_abrir(self) -> None:
        """Al abrir, si hay internet: manda los errores anotados y avisa si hay versión nueva."""
        if not portal.vinculada():
            return
        enviar = bool(self.config.get("enviar_errores", True))
        commit = _origen_web()

        def trabajo():
            if enviar:
                try:
                    portal.enviar_todo()
                except portal.ErrorPortal:
                    pass
            return portal.buscar_actualizacion(commit)

        def listo(resultado):
            self.mostrar_licencia()
            if resultado.get("hay_nueva"):
                self.estado.set(f"Hay una versión nueva: {resultado['ultima']['version']} · Configuración")

        self._en_hilo(trabajo, listo, lambda _exc: None)

    def _enviar_pendientes(self) -> None:
        """Manda en segundo plano los errores y los informes de cosido anotados, si hay internet y
        la persona no lo apagó en Configuración. Sin conexión quedan para la próxima."""
        if not portal.vinculada() or not self.config.get("enviar_errores", True):
            return

        def trabajo():
            try:
                portal.enviar_todo()
            except portal.ErrorPortal:
                pass

        threading.Thread(target=trabajo, daemon=True, name="portal-envio").start()

    def _enviar_periodico(self) -> None:
        self._enviar_pendientes()
        self.root.after(ENVIO_CADA_MS, self._enviar_periodico)

    def _seccion_portal(self, padre: tk.Misc) -> None:
        marco = tk.Frame(padre, bg=PANEL)
        marco.pack(fill="x", padx=18, pady=(14, 0))

        def dibujar(mensaje: str = "", color: str = TENUE, ultima: dict | None = None) -> None:
            if not marco.winfo_exists():
                return
            for hijo in marco.winfo_children():
                hijo.destroy()
            etiqueta(marco, "ACTUALIZACIONES", fg=TENUE, tam=8).pack(fill="x")
            datos = portal.leer()
            progreso = None
            if not datos.get("token"):
                etiqueta(
                    marco,
                    f"Ingresá una sola vez con tu usuario de {portal.url_portal()}. La app sigue funcionando sin internet.",
                    tam=8,
                    wraplength=440,
                    justify="left",
                ).pack(fill="x", pady=(2, 6))
                fila = tk.Frame(marco, bg=PANEL)
                fila.pack(fill="x")
                columnas = []
                for rotulo in ("Usuario", "Contraseña"):
                    columna = tk.Frame(fila, bg=PANEL)
                    columna.pack(side="left", padx=(0, 6))
                    etiqueta(columna, rotulo, tam=8).pack(anchor="w")
                    columnas.append(columna)
                usuario = entrada(columnas[0], datos.get("usuario", ""), 16)
                usuario.pack(ipady=3)
                clave = entrada(columnas[1], "", 16)
                clave.configure(show="•")
                clave.pack(ipady=3)

                def ingresar(_e=None):
                    texto_usuario, texto_clave = usuario.get().strip(), clave.get()
                    if not texto_usuario or not texto_clave:
                        dibujar("Completá usuario y contraseña.", PELIGRO)
                        return
                    dibujar("Ingresando…")
                    self._en_hilo(
                        lambda: portal.ingresar(texto_usuario, texto_clave, _origen_web()),
                        lambda _d: (dibujar("Listo. Ya podés buscar actualizaciones.", VERDE), self._licencia_cambio()),
                        lambda exc: dibujar(f"No se pudo ingresar: {exc}", PELIGRO),
                    )

                clave.bind("<Return>", ingresar)
                boton(fila, "Ingresar", ingresar, fondo=BLANCO, frente="#111111").pack(side="left", anchor="s")
            else:
                fila = tk.Frame(marco, bg=PANEL)
                fila.pack(fill="x", pady=(2, 6))
                etiqueta(fila, f"Conectada como {datos.get('nombre') or datos.get('usuario')}", fg=TEXTO).pack(side="left")
                cambiar = etiqueta(fila, "Cambiar usuario", fg=TENUE, tam=8, cursor="hand2")
                cambiar.pack(side="left", padx=10)
                cambiar.bind("<Button-1>", lambda _e: (portal.olvidar(), dibujar()))

                def mostrar(resultado: dict) -> None:
                    self._licencia_cambio()
                    if resultado.get("hay_nueva"):
                        nueva = resultado["ultima"]
                        dibujar(f"Hay una versión nueva: {nueva['version']} ({_bytes(nueva['tamano'])}).", AVISO, nueva)
                    else:
                        dibujar(f"Tenés la última versión ({papa_field.__version__}).", VERDE)

                def buscar():
                    dibujar("Buscando…")

                    def trabajo():
                        if self.config.get("enviar_errores", True):
                            try:
                                portal.enviar_todo()
                            except portal.ErrorPortal:
                                pass  # sin conexión quedan para la próxima; buscar_actualizacion lo dirá
                        return portal.buscar_actualizacion(_origen_web())

                    self._en_hilo(trabajo, mostrar, lambda exc: dibujar(str(exc), PELIGRO))

                botones = tk.Frame(marco, bg=PANEL)
                botones.pack(fill="x")
                boton(botones, "Buscar actualización", buscar).pack(side="left")
                if ultima:
                    progreso = etiqueta(marco, "", fg=AVISO, tam=8)
                    boton(
                        botones, f"Descargar e instalar {ultima['version']}", lambda: self._actualizar(ultima, progreso, dibujar),
                        fondo=BLANCO, frente="#111111",
                    ).pack(side="left", padx=8)
            if mensaje:
                etiqueta(marco, mensaje, fg=color, tam=8, wraplength=440, justify="left").pack(fill="x", pady=(6, 0))
            if ultima and ultima.get("notas"):
                etiqueta(marco, ultima["notas"], fg=SUAVE, tam=8, wraplength=440, justify="left").pack(fill="x", pady=(2, 0))
            if progreso is not None:
                progreso.pack(fill="x", pady=(4, 0))

        dibujar()

    def _actualizar(self, ultima: dict, progreso: tk.Label, dibujar) -> None:
        def avance(recibido: int, total: int) -> None:
            texto = f"Bajando {_bytes(recibido)}" + (f" de {_bytes(total)}" if total else "") + "…"
            self.en_ventana(lambda: progreso.winfo_exists() and progreso.configure(text=texto))

        def bajado(archivo: Path) -> None:
            if not portal.puede_instalar():
                dibujar(f"Versión {ultima['version']} bajada en {archivo}. Esta copia de desarrollo se actualiza con git.", VERDE)
                return
            seguir = messagebox.askyesno(
                "Papa Field",
                f"Papa Field se cierra para instalar la versión {ultima['version']} y se vuelve a abrir sola.\n\n"
                "Tus proyectos no se tocan. Un cosido en curso sigue y se carga al volver a abrir. ¿Instalar ahora?",
                parent=self.root,
            )
            if not seguir:
                dibujar(f"La versión {ultima['version']} quedó bajada. Instalala cuando quieras.", TENUE, ultima)
                return
            dibujar(f"Preparando la versión {ultima['version']}…", AVISO)

            def instalada(_resultado) -> None:
                logging.info("Instalando la versión %s", ultima["version"])
                self.root.destroy()

            # En otro hilo: lanzar la instalación espera hasta 15 s a que arranque, y con la
            # ventana trabada macOS la daba por colgada.
            self._en_hilo(lambda: portal.instalar(archivo), instalada, lambda exc: dibujar(str(exc), PELIGRO))

        progreso.configure(text="Bajando…")
        self._en_hilo(lambda: portal.bajar(ultima, avance), bajado, lambda exc: dibujar(str(exc), PELIGRO, ultima))

    # --- ventana ----------------------------------------------------------------------------

    def _ubicar(self) -> None:
        self.root.update_idletasks()
        ancho_pantalla = self.root.winfo_screenwidth()
        alto_pantalla = self.root.winfo_screenheight()
        # Las medidas crecen con la escala de Windows, sin pasarse de la pantalla.
        minimo_ancho = min(px(self.root, 1100), ancho_pantalla - 40)
        minimo_alto = min(px(self.root, 660), alto_pantalla - 80)
        ancho = min(px(self.root, 1500), max(minimo_ancho, ancho_pantalla - 80))
        alto = min(px(self.root, 920), max(minimo_alto, alto_pantalla - 140))  # deja la barra de tareas
        self.root.minsize(minimo_ancho, minimo_alto)
        self.root.geometry(f"{ancho}x{alto}+{max(0, (ancho_pantalla - ancho) // 2)}+{max(0, (alto_pantalla - alto) // 8)}")
        _barra_oscura(self.root)
        logging.info("Papa Field %s ventana %sx%s", papa_field.__version__, ancho, alto)

    def _cerrar(self) -> None:
        corriendo, se_corta = [], False
        for project in api.proyectos():
            estado = cosido.estado(project.id)
            if estado.get("status") == "running" and "exit_code" not in estado:
                corriendo.append(project.name)
                # Surco sigue si pudo salir del "job" de Windows de la app; si no, se corta.
                se_corta |= estado.get("motor") == cosido.SURCO and not estado.get("aparte")
        if corriendo:
            if se_corta:
                aviso = "Si cerrás la app, el cosido se corta y hay que volver a procesar el vuelo. ¿Cerrar igual?"
            else:
                aviso = "El motor sigue trabajando aunque cierres la app, y el resultado se carga la próxima vez que la abras. ¿Cerrar?"
            seguir = messagebox.askyesno(
                "Papa Field",
                "Se está armando el mapa de " + ", ".join(corriendo) + ".\n\n" + aviso,
                parent=self.root,
            )
            if not seguir:
                return
        self.root.destroy()


def _estado_de_proceso(vuelo: dict, hecho: dict | None) -> tuple[str, str] | None:
    """Qué dice el Depósito de una carpeta: si ya se procesó y se puede borrar para liberar lugar."""
    nombres = {"rgb": "RGB", "ms": "multiespectral"}
    con_fotos = [clave for clave, cantidad in (("rgb", vuelo["rgb"]), ("ms", vuelo["ms"])) if cantidad]
    if not con_fotos:
        return None
    hechos = hecho["sensores"] if hecho else []
    faltan = [nombres[s] for s in con_fotos if s not in hechos]
    if not hecho:
        return "Todavía no se procesó. Abrí un proyecto → Procesar vuelo (fotos).", TENUE
    proyectos = ", ".join(hecho["proyectos"])
    if faltan:
        return f"Procesada ({', '.join(nombres[s] for s in hechos if s in nombres)}) en {proyectos}. Falta procesar: {', '.join(faltan)}.", AVISO
    return (
        f"Ya se procesó ({' y '.join(nombres[s] for s in con_fotos)}) en {proyectos}. Si no vas a volver a coser este vuelo, "
        f"podés eliminar la carpeta y liberar {_bytes(vuelo['bytes'])}: los proyectos y tus fotos originales no se tocan.",
        VERDE,
    )


def _bytes(valor: int) -> str:
    if valor >= 1_073_741_824:
        return f"{valor / 1_073_741_824:.1f} GB"
    if valor >= 1_048_576:
        return f"{valor / 1_048_576:.0f} MB"
    return f"{max(0, round(valor / 1024))} KB"


def _texto_version() -> str:
    """"Papa Field 0.9.5 · web 1.0.0 (eac5f0b)": la versión de la web sale de web/backend/app/version.py."""
    try:
        from app.version import __version__ as web
    except ImportError:  # web anterior a la 1.0.0, sin version.py
        web = "sin versión"
    return f"Papa Field {papa_field.__version__} · web {web} ({_origen_web()})"


def _origen_web() -> str:
    """El commit de la web que usa la desktop: el submódulo web/ (o el que quedó grabado al armar)."""
    from papa_field.rutas import raiz_instalada

    instalada = raiz_instalada()
    if getattr(sys, "frozen", False) or instalada:
        carpeta = instalada or Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        ruta = carpeta / "web_commit.txt"
        try:
            return ruta.read_text(encoding="utf-8").strip()[:7]
        except OSError:
            return "desconocido"
    import subprocess

    try:
        resultado = subprocess.run(
            ["git", "-C", str(backend.ruta_web().parent), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return "desconocido"
    return resultado.stdout.strip() or "desconocido"


def _barra_oscura(root: tk.Tk) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        valor = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(valor), 4)
    except (AttributeError, OSError):
        pass


def _configurar_registro() -> None:
    try:
        carpeta = carpeta_datos()
    except Exception:  # noqa: BLE001
        return
    logging.basicConfig(
        filename=carpeta / "papa-field.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
        force=True,
    )
    logging.info("Papa Field %s", papa_field.__version__)


def _preparar_windows() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # DPI del sistema (-2), como IDLE: Tk no sabe redibujarse cuando una ventana pasa a un
        # monitor con otra escala. Con "por monitor" (-4) Windows achicaba los diálogos al
        # arrastrarlos de 150 % a 100 % y el contenido quedaba cortado. Así, en los otros monitores
        # Windows escala la ventana entera.
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-2))
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PapaField.Escritorio.1")
    except (AttributeError, OSError):
        pass
