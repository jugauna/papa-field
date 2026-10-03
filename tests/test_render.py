import numpy as np

from papa_field import render


def test_lee_los_parametros_de_titiler():
    assert render.estilo_de("bidx=1&bidx=2&bidx=3") == render.Estilo((1, 2, 3), None, None)
    estilo = render.estilo_de("rescale=-0.2,0.4&colormap_name=rdylgn")
    assert estilo.bidx == (1,) and estilo.rescale == (-0.2, 0.4) and estilo.colormap == "rdylgn"
    assert render.estilo_de("bidx=4&bidx=2&bidx=1&rescale=0.01,0.08").bidx == (4, 2, 1)


def test_la_paleta_es_la_de_matplotlib_como_en_rio_tiler():
    from matplotlib import colormaps

    tabla = render.tabla_paleta("rdylgn")
    assert tabla.shape == (256, 4)
    assert np.array_equal(tabla[0], (np.array(colormaps["RdYlGn"](0.0)) * 255).round().astype(np.uint8))


def test_fuera_de_rango_transparente_o_solido():
    datos = np.array([[[-0.5, 0.0, 0.2, 0.9]]], np.float32)
    lectura = render.Lectura(datos, np.ones((1, 4), bool), (0, 0, 4, 1))
    estilo = render.estilo_de("rescale=-1,1&colormap_name=rdylgn")
    transparente = render.colorear(lectura, estilo, rango=(-0.1, 0.5), solido=False)
    assert list(transparente[0, :, 3]) == [0, 255, 255, 0]
    solido = render.colorear(lectura, estilo, rango=(-0.1, 0.5), solido=True)
    assert list(solido[0, :, 3]) == [255, 255, 255, 255]


def test_lee_el_ortomosaico_en_web_mercator(fixtures):
    caja = render.caja_mercator(str(fixtures / "rgb.tif"))
    lectura = render.leer(str(fixtures / "rgb.tif"), caja, 300, 220, (1, 2, 3))
    assert lectura.datos.shape == (3, 220, 300)
    assert 0.5 < lectura.valido.mean() < 0.95
    imagen = render.colorear(lectura, render.estilo_de("bidx=1&bidx=2&bidx=3"))
    assert imagen[..., 3][lectura.valido].min() == 255
