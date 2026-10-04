"""Colores y piezas de interfaz compartidas (tema oscuro, como la web)."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

FONDO = "#0e0e10"
PANEL = "#17171a"
TARJETA = "#1f1f23"
BORDE = "#2e2e33"
TEXTO = "#f3f3f3"
SUAVE = "#9a9aa3"
TENUE = "#6b6b74"
BLANCO = "#ffffff"
AZUL = "#0284c7"
VERDE = "#3c8f46"
PELIGRO = "#c4564e"
AVISO = "#e2c14a"
# En Mac, Helvetica Neue: Segoe UI no existe y Tk caería en una fuente de ancho fijo.
FUENTE = "Helvetica Neue" if sys.platform == "darwin" else "Segoe UI"
# Tk en Mac dibuja los puntos a 72 por pulgada (9 pt = 9 píxeles) y en Windows a 96 (9 pt = 12);
# `tk scaling` no cambia las letras en Mac. Se agrandan acá: 9 → 13, el tamaño común en Mac.
ESCALA_LETRA = 1.4 if sys.platform == "darwin" else 1.0


def tam_letra(puntos: int) -> int:
    return max(1, round(puntos * ESCALA_LETRA))


def estilo_ttk(root: tk.Tk) -> None:
    estilo = ttk.Style(root)
    try:
        estilo.theme_use("clam")
    except tk.TclError:
        return
    estilo.configure("TCombobox", fieldbackground=TARJETA, background=TARJETA, foreground=TEXTO, arrowcolor=TEXTO)
    estilo.map("TCombobox", fieldbackground=[("readonly", TARJETA)], foreground=[("readonly", TEXTO)])
    root.option_add("*TCombobox*Listbox.background", TARJETA)
    root.option_add("*TCombobox*Listbox.foreground", TEXTO)
    estilo.configure("Horizontal.TScale", background=PANEL, troughcolor="#2a2a2e")
    estilo.configure(
        "Vertical.TScrollbar",
        background="#3a3a40",
        troughcolor=FONDO,
        bordercolor=FONDO,
        lightcolor="#3a3a40",
        darkcolor="#3a3a40",
        arrowcolor=SUAVE,
        gripcount=0,
    )
    estilo.map("Vertical.TScrollbar", background=[("active", "#52525b")])


class _BotonMac(tk.Label):
    """En Mac, tk.Button ignora el color de fondo (lo dibuja el sistema) y los botones quedaban
    blancos sobre el tema oscuro. Una etiqueta que responde al clic se ve igual que en Windows."""

    def __init__(self, padre: tk.Misc, command=None, **opciones) -> None:
        self._comando = command
        super().__init__(padre, **opciones)
        self.bind("<Button-1>", lambda _e: self.invoke())
        self.bind("<Enter>", lambda _e: self._sobre(True))
        self.bind("<Leave>", lambda _e: self._sobre(False))

    def _sobre(self, dentro: bool) -> None:
        if str(super().cget("state")) != "disabled":
            super().configure(state="active" if dentro else "normal")

    def invoke(self):
        if self._comando and str(super().cget("state")) != "disabled":
            return self._comando()
        return None

    def configure(self, cnf=None, **opciones):
        if "command" in opciones:
            self._comando = opciones.pop("command")
        return super().configure(cnf, **opciones)

    config = configure

    def cget(self, clave: str):
        return self._comando if clave == "command" else super().cget(clave)

    __getitem__ = cget


Boton = _BotonMac if sys.platform == "darwin" else tk.Button


def boton(padre: tk.Misc, texto: str, comando, fondo: str = TARJETA, frente: str = TEXTO, **extra) -> tk.Button:
    return Boton(
        padre,
        text=texto,
        command=comando,
        bg=fondo,
        fg=frente,
        activebackground=fondo,
        activeforeground=frente,
        disabledforeground=TENUE,
        relief="flat",
        bd=0,
        padx=extra.pop("padx", 12),
        pady=extra.pop("pady", 6),
        cursor="hand2",
        highlightthickness=0,
        font=extra.pop("font", (FUENTE, tam_letra(9))),
        **extra,
    )


def escala(widget: tk.Misc) -> float:
    """Cuánto agranda Windows las letras (1.0 al 100 %, 1.5 al 150 %). Los anchos en píxeles
    se multiplican por esto para que los paneles crezcan junto con el texto, como en el navegador."""
    try:
        puntos = float(widget.tk.call("tk", "scaling"))  # píxeles por punto: 1.333 al 100 %
    except (tk.TclError, ValueError):
        return 1.0
    return max(1.0, puntos / (96 / 72))


def px(widget: tk.Misc, valor: float) -> int:
    return round(valor * escala(widget))


def etiqueta(padre: tk.Misc, texto: str = "", *, fg: str = SUAVE, bg: str = PANEL, tam: int = 9, negrita: bool = False, **extra) -> tk.Label:
    if isinstance(extra.get("wraplength"), (int, float)):
        extra["wraplength"] = px(padre, extra["wraplength"])
    return tk.Label(
        padre,
        text=texto,
        bg=bg,
        fg=fg,
        font=(FUENTE, tam_letra(tam), "bold" if negrita else "normal"),
        anchor=extra.pop("anchor", "w"),
        justify=extra.pop("justify", "left"),
        **extra,
    )


def titulo_seccion(padre: tk.Misc, texto: str, bg: str = PANEL) -> tk.Label:
    lbl = etiqueta(padre, texto.upper(), fg="#d4d4d8", bg=bg, tam=8, negrita=True)
    lbl.pack(fill="x", padx=12, pady=(14, 4))
    return lbl


def nota(padre: tk.Misc, texto: str, bg: str = PANEL, fg: str = TENUE, ancho: int = 300) -> tk.Label:
    lbl = etiqueta(padre, texto, fg=fg, bg=bg, tam=8, wraplength=ancho)
    lbl.pack(fill="x", padx=12, pady=(2, 4))
    return lbl


def entrada(padre: tk.Misc, valor: str = "", ancho: int = 30, bg: str = "#111114") -> tk.Entry:
    campo = tk.Entry(
        padre,
        bg=bg,
        fg=TEXTO,
        insertbackground=TEXTO,
        relief="flat",
        width=ancho,
        highlightthickness=1,
        highlightbackground=BORDE,
        highlightcolor="#52525b",
        font=(FUENTE, tam_letra(9)),
    )
    campo.insert(0, valor)
    return campo


def fila(padre: tk.Misc, izquierda: str, derecha: str, bg: str = PANEL) -> tk.Frame:
    marco = tk.Frame(padre, bg=bg)
    marco.pack(fill="x", padx=12, pady=1)
    etiqueta(marco, izquierda, bg=bg, tam=8).pack(side="left")
    etiqueta(marco, derecha, fg="#e4e4e7", bg=bg, tam=8, anchor="e", justify="right", wraplength=200).pack(side="right")
    return marco


class Desplazable:
    """Columna con scroll vertical propio (los paneles de la web hacen overflow-auto)."""

    def __init__(self, padre: tk.Misc, bg: str = PANEL) -> None:
        self.marco = tk.Frame(padre, bg=bg)
        self.marco.grid_rowconfigure(0, weight=1)
        self.marco.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self.marco, bg=bg, highlightthickness=0, bd=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        barra = ttk.Scrollbar(self.marco, orient="vertical", command=self.canvas.yview)
        barra.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=barra.set)
        self.interior = tk.Frame(self.canvas, bg=bg)
        self._ventana = self.canvas.create_window((0, 0), window=self.interior, anchor="nw")
        self.interior.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._ventana, width=e.width))
        self.canvas.bind("<Enter>", lambda _e: self._enganchar(True))
        self.canvas.bind("<Leave>", lambda _e: self._enganchar(False))

    def _enganchar(self, activo: bool) -> None:
        if activo:
            self.canvas.bind_all("<MouseWheel>", self._rueda)
        else:
            self.canvas.unbind_all("<MouseWheel>")

    def _rueda(self, evento: tk.Event) -> None:
        if self.canvas.winfo_exists():
            # Windows manda 120 por muesca; Mac, pasos chicos (1, 2, 3…) del trackpad o la rueda.
            pasos = -evento.delta if sys.platform == "darwin" else int(-evento.delta / 120)
            self.canvas.yview_scroll(pasos, "units")

    def limpiar(self) -> None:
        for hijo in self.interior.winfo_children():
            hijo.destroy()
        self.canvas.yview_moveto(0)


def dialogo(root: tk.Misc, titulo: str, ancho: int = 460) -> tk.Toplevel:
    ventana = tk.Toplevel(root)
    ventana.title(titulo)
    ventana.configure(bg=PANEL)
    ventana.transient(root.winfo_toplevel())
    ventana.resizable(False, False)
    ventana.bind("<Escape>", lambda _e: ventana.destroy())
    ventana.minsize(px(root, ancho), 10)
    return ventana


def centrar(ventana: tk.Toplevel) -> None:
    """Sobre la ventana de la app (en el monitor donde está), no en el centro de la pantalla principal."""
    ventana.update_idletasks()
    ancho = ventana.winfo_reqwidth()
    alto = ventana.winfo_reqheight()
    padre = ventana.master.winfo_toplevel() if ventana.master is not None else None
    if padre is not None and padre.winfo_viewable():
        x = padre.winfo_rootx() + (padre.winfo_width() - ancho) // 2
        y = padre.winfo_rooty() + max(0, (padre.winfo_height() - alto) // 3)
    else:
        x = max(0, (ventana.winfo_screenwidth() - ancho) // 2)
        y = max(0, (ventana.winfo_screenheight() - alto) // 3)
    ventana.geometry(f"+{x}+{y}")
    ventana.grab_set()


def pedir_texto(root: tk.Misc, titulo: str, rotulo: str, aceptar, valor: str = "", boton_ok: str = "Crear") -> None:
    """aceptar(texto) devuelve un mensaje de error o None."""
    ventana = dialogo(root, titulo)
    etiqueta(ventana, rotulo).pack(fill="x", padx=18, pady=(16, 4))
    campo = entrada(ventana, valor, 40)
    campo.pack(fill="x", padx=18, ipady=5)
    error = etiqueta(ventana, "", fg=PELIGRO)
    error.pack(fill="x", padx=18, pady=(6, 0))
    botones = tk.Frame(ventana, bg=PANEL)
    botones.pack(anchor="e", padx=18, pady=14)

    def confirmar(_e=None) -> None:
        mensaje = aceptar(campo.get())
        if mensaje:
            error.configure(text=mensaje)
            return
        ventana.destroy()

    boton(botones, "Cancelar", ventana.destroy).pack(side="right")
    boton(botones, boton_ok, confirmar, fondo=BLANCO, frente="#111111").pack(side="right", padx=(0, 8))
    campo.bind("<Return>", confirmar)
    centrar(ventana)
    campo.focus_set()


def confirmar_borrado(root: tk.Misc, titulo: str, mensaje: str, nombre: str, rotulo: str, texto_boton: str, aceptar) -> None:
    """Hay que escribir el nombre para borrar, como en la web."""
    ventana = dialogo(root, titulo)
    etiqueta(ventana, mensaje, wraplength=400).pack(fill="x", padx=18, pady=(16, 0))
    etiqueta(ventana, nombre, fg=TEXTO, wraplength=400).pack(fill="x", padx=18, pady=(4, 0))
    etiqueta(ventana, rotulo, tam=8).pack(fill="x", padx=18, pady=(14, 4))
    campo = entrada(ventana, "", 44)
    campo.pack(fill="x", padx=18, ipady=5)
    botones = tk.Frame(ventana, bg=PANEL)
    botones.pack(anchor="e", padx=18, pady=14)

    def ok(_e=None) -> None:
        if campo.get() != nombre:
            return
        ventana.destroy()
        aceptar()

    borrar = boton(botones, texto_boton, ok, fondo=PELIGRO, frente=BLANCO, state="disabled")
    borrar.pack(side="right", padx=(0, 8))
    boton(botones, "Cancelar", ventana.destroy).pack(side="right")
    campo.bind("<KeyRelease>", lambda _e: borrar.configure(state="normal" if campo.get() == nombre else "disabled"))
    campo.bind("<Return>", ok)
    centrar(ventana)
    campo.focus_set()
