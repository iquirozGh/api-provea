"""Estado del término de giro (sistgiInternet, GWT v7): declaración leída por posición, texto oficial del estado,
funcionario, empresa sin término de giro y métodos de escritura prohibidos. Datos ficticios."""
import pytest

from services.sii import termino_giro
from services.sii.sesion import SIINoDisponible, SinAutorizacion


class _Sesion:
    rut = "76111222"

    class client:
        class cookies:
            class jar(list):
                pass
            jar = [type("C", (), {"name": "TOKEN", "value": "tok"})()]


def _declar(estado="E09"):
    c = [None] * 24
    c[2], c[4], c[5], c[6], c[7], c[9], c[12], c[19] = ("K", "2026-12-01 07:11:56.0", "2026-10-31 00:00:00.0",
                                                        "2026-01-01 00:00:00.0", "2026-12-01 00:00:00.0", 900000001,
                                                        76111222, estado)
    return {"_clase": "TgiDeclarTo", "_campos": c}


def _linea(n, texto, cod):
    return {"_clase": "TgiLmensTo", "_campos": [None, None, None, n, texto, cod]}


def _falso(respuestas):
    def llamar(s, servicio, metodo, args):
        assert (servicio, metodo) in termino_giro.LECTURA
        return respuestas[metodo]
    return llamar


def test_estado_con_declaracion(monkeypatch):
    monkeypatch.setattr(termino_giro, "_llamar", _falso({
        "getDeclaracionByRut": [_declar()],
        "getMensajeSituacion": [_linea("002", "a su domicilio.", "MTG1202"), _linea("001", "Su trámite se encuentra asignado "
                                "a la Unidad correspondiente ", "MTG1202"), _linea("003", ".", "MTG1202")],
        "obtieneFuncionarioAsignado": {"_clase": "FuncionarioAsignadoTo", "_campos": ["SERVICIO DE IMPUESTOS INTERNOS",
                                                                                      "SERVICIO DE IMPUESTOS INTERNOS", "60000"]},
        "getObservacionesPostValidacion": {"_clase": "Response", "_campos": [None, None, []]},
    }))
    r = termino_giro.estado(_Sesion(), "76111222", "K")
    d = r["declaracion"]
    assert (d["id"], d["estado"], d["etapa"], d["fecha_termino"], d["fecha_presentacion"]) == (900000001, "E09", "asignada",
                                                                                              "2026-10-31", "2026-12-01")
    assert d["creada"] == "2026-12-01T07:11:56"
    assert d["mensaje"] == "Su trámite se encuentra asignado a la Unidad correspondiente a su domicilio."
    assert d["funcionario"] == {"asignado": False, "nombre": None, "unidad": "SERVICIO DE IMPUESTOS INTERNOS",
                                "codigo_unidad": "60000"}
    assert d["observaciones"] == []


def test_sin_termino_de_giro_y_forma_cambiada(monkeypatch):
    monkeypatch.setattr(termino_giro, "_llamar", _falso({"getDeclaracionByRut": None}))
    assert termino_giro.estado(_Sesion(), "76111222", "K") == {"rut": "76111222-K", "declaracion": None}
    roto = _declar()
    roto["_campos"][19] = 123
    monkeypatch.setattr(termino_giro, "_llamar", _falso({"getDeclaracionByRut": [roto]}))
    with pytest.raises(SIINoDisponible):
        termino_giro.estado(_Sesion(), "76111222", "K")


def test_solo_rut_de_login_y_solo_lectura():
    with pytest.raises(SinAutorizacion):
        termino_giro.estado(_Sesion(), "76999888", "1")
    with pytest.raises(AssertionError):
        termino_giro._llamar(_Sesion(), "declaracionTgiFacade", "finalizarTramite", [])
    assert not any(m.startswith(("guardar", "finalizar", "insert", "delete", "anular", "actualiza")) for _, m in termino_giro.LECTURA)
