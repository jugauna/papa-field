import shutil

import pytest

from papa_field import api, cosido


def test_los_flags_son_los_presets_de_la_web():
    from app.services.odm import job_options

    rapido = cosido.flags("rapido", "rgb")
    assert "--fast-orthophoto" in rapido and "--resize-to" not in rapido
    assert rapido[rapido.index("--matcher-neighbors") + 1] == "24"
    ms = cosido.flags("calidad", "ms")
    assert ms[ms.index("--radiometric-calibration") + 1] == "camera+sun"
    nombres = {o["name"] for o in job_options("notebook", "rgb")}
    assert {f[2:] for f in cosido.flags("notebook", "rgb") if f.startswith("--")} == nombres


def test_el_script_escribe_el_codigo_de_salida(tmp_path):
    carpeta = tmp_path / "proyecto con espacio" / "odm"
    carpeta.mkdir(parents=True)
    texto = cosido._escribir_script(carpeta, cosido.flags("notebook", "rgb")).read_text(encoding="utf-8")
    assert "'--fast-orthophoto'" in texto and "proyecto con espacio" in texto
    assert "echo $codigo >" in texto


def test_hacen_falta_tres_fotos():
    project = api.crear_proyecto("Sin fotos")
    api.crear_vuelo("2026-09-18-vacio")
    with pytest.raises(api.ErrorUsuario, match="3 fotos"):
        cosido.empezar(project.id, "2026-09-18-vacio", "rapido", "rgb")


def _simular_odm(project_id, fixtures, codigo: int, log: str = ""):
    """Un trabajo en odm_jobs y la carpeta como la deja ODM."""
    from app.core.db import SessionLocal
    from app.models import PhotogrammetryJob

    odm = cosido._carpeta(project_id, "rgb")
    (odm / "odm_orthophoto").mkdir(parents=True)
    shutil.copy(fixtures / "rgb.tif", odm / "odm_orthophoto" / "odm_orthophoto.tif")
    (odm / cosido.FIN).write_text(f"{codigo}\n", encoding="utf-8")
    (odm / "cosido.log").write_text(log, encoding="utf-8")
    db = SessionLocal()
    db.add(PhotogrammetryJob(project_id=project_id, odm_uuid=cosido.MOTOR, status="running", preset="rapido", sensor="rgb", images_dir=str(fixtures / "vuelo")))
    db.commit()
    db.close()


def test_al_terminar_se_carga_el_ortomosaico_y_la_fecha_de_las_fotos(fixtures):
    project = api.crear_proyecto("Cosido")
    _simular_odm(project.id, fixtures, 0)
    estado = cosido.revisar(project.id)
    assert estado["status"] == "completed" and estado["message"] == "Ortomosaico listo"
    detalle = api.proyecto(project.id)
    assert "orthomosaic" in {capa.kind for capa in detalle.layers}
    assert detalle.flight_started_at is not None  # apply_flight_meta con images_dir


def test_si_odm_se_queda_sin_memoria_se_explica(fixtures):
    project = api.crear_proyecto("Sin RAM")
    _simular_odm(project.id, fixtures, 137, "[INFO] running\nKilled\n[ERROR] Child returned 137\n")
    estado = cosido.revisar(project.id)
    assert estado["status"] == "failed" and "sin RAM" in estado["message"]
