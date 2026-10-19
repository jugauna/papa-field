"""Mapa satelital: donde ESRI no tiene imagen a un zoom, se usa la del zoom anterior agrandada."""

from PIL import Image, ImageDraw

from papa_field import teselas


def _cartel() -> Image.Image:
    imagen = Image.new("RGB", (256, 256), (204, 204, 204))
    ImageDraw.Draw(imagen).text((60, 120), "Map data not yet available", fill=(230, 230, 230))
    return imagen


def test_reconoce_el_cartel_de_esri():
    assert teselas._es_cartel(_cartel())
    campo = Image.effect_noise((256, 256), 40).convert("RGB")
    assert not teselas._es_cartel(campo)
    assert not teselas._es_cartel(Image.new("RGB", (256, 256), (60, 90, 50)))


def test_cartel_se_reemplaza_por_el_zoom_anterior(monkeypatch):
    madre = Image.new("RGB", (256, 256), (10, 120, 30))
    madre.paste((200, 40, 40), (128, 128, 256, 256))  # el cuarto de abajo a la derecha, rojo
    crudas = {(18, 11, 21): _cartel(), (17, 5, 10): madre}
    monkeypatch.setattr(teselas, "_tesela_cruda", lambda z, x, y, bajar: crudas.get((z, x, y)))
    hija = teselas.tesela(18, 11, 21, bajar=False)  # x e y impares: cuarto de abajo a la derecha
    assert hija.size == (256, 256) and hija.getpixel((128, 128)) == (200, 40, 40)


def test_vista_grande_baja_de_zoom_en_vez_de_quedar_vacia(monkeypatch):
    """Pantalla de mucha resolución alejada (como la Yoga): antes pasaba el tope y no había fondo."""
    pedidas = []

    def falsa(z, x, y, bajar):
        pedidas.append(z)
        return Image.new("RGB", (256, 256), (10, 120, 30))

    monkeypatch.setattr(teselas, "tesela", falsa)
    cx, cy, res = -6416856.0, -4549279.0, 4.6
    caja = (cx - 980 * res, cy - 675 * res, cx + 980 * res, cy + 675 * res)
    imagen, faltan = teselas.componer(caja, 1960, 1350, bajar=False)
    assert not faltan and pedidas and len(pedidas) <= teselas.MAX_TESELAS
    assert set(pedidas) == {15} and imagen.getpixel((980, 675)) == (10, 120, 30)


def test_vista_que_se_sale_del_borde_del_mundo_no_falla(monkeypatch):
    """"box offset can't be negative" (0.10.1): alejada hasta pasar el borde, la caja del recorte
    salía del lienzo y Pillow la rechazaba, matando el hilo que dibuja el mapa."""
    monkeypatch.setattr(teselas, "_tesela_cruda", lambda z, x, y, bajar: Image.new("RGB", (256, 256), (10, 120, 30)))
    mundo = teselas.ORIGEN
    for caja in (
        (-2 * mundo, -mundo / 2, 2 * mundo, mundo / 2),  # más ancha que el mundo
        (-1.2 * mundo, -mundo, -0.5 * mundo, mundo),  # pasada del borde izquierdo
        (0.5 * mundo, 0.4 * mundo, 1.6 * mundo, 1.4 * mundo),  # pasada del derecho y del norte
        (5 * mundo, 5 * mundo, 6 * mundo, 6 * mundo),  # totalmente afuera
    ):
        recorte, _faltan = teselas.componer(caja, 640, 480, bajar=False)
        assert recorte.size == (640, 480)
    # Lo de afuera del mundo queda del color del fondo y lo de adentro tiene mapa.
    recorte, _ = teselas.componer((-2 * mundo, -mundo / 2, 2 * mundo, mundo / 2), 640, 480, bajar=False)
    assert recorte.getpixel((5, 240)) == (16, 22, 18) and recorte.getpixel((320, 240)) == (10, 120, 30)
