"""Pérdida por caída: la cuenta que los modelos chicos hacían mal."""

from types import SimpleNamespace

import pytest

from monitor_mercado.asistente.herramientas import HERRAMIENTAS, EjecutorHerramientas
from monitor_mercado.cartera.servicio import ServicioCartera
from monitor_mercado.configuracion import Configuracion
from monitor_mercado.db import crear_motor
from monitor_mercado.riesgo.caida import calcular_caida, texto_caida


@pytest.fixture
def cartera(tmp_path, proveedor):
    # AAPL 10 x 337,76 = 3.377,60 ; GGAL 25 x 32 = 800 ; ALUA.BA 1.000 x 1.600 pesos = 1.000 USD (CCL 1.600).
    proveedor.fijar("AAPL", 337.76)
    proveedor.fijar("GGAL", 32)
    proveedor.fijar("GGAL.BA", 5120, "ARS")  # CCL = 5120 * 10 / 32 = 1.600
    proveedor.fijar("ALUA.BA", 1600, "ARS")
    ruta = tmp_path / "c.csv"
    ruta.write_text("simbolo,cantidad,precio_compra,moneda,fecha_compra,nota\n"
                    "AAPL,10,180,USD,,\nGGAL,25,,USD,,\nALUA.BA,1000,,ARS,,\n", encoding="utf-8")
    return ServicioCartera(ruta, proveedor, Configuracion(), crear_motor(":memory:"))


def test_una_posicion(cartera):
    r = calcular_caida(cartera.estado(), 10, "aapl")
    assert r.perdida == pytest.approx(337.76) and r.valor_cartera == pytest.approx(5177.6)
    assert r.efecto_en_cartera == pytest.approx(-337.76 / 5177.6)
    texto = texto_caida(r)
    assert "Si AAPL cae 10%, perdés US$ 338." in texto
    assert "pasa de US$ 5.178 a US$ 4.840" in texto


def test_toda_la_cartera_y_monedas(cartera):
    r = calcular_caida(cartera.estado(), 20, None)
    assert [p.simbolo for p in r.posiciones] == ["AAPL", "ALUA.BA", "GGAL"]  # de mayor a menor pérdida
    assert r.posiciones[1].perdida == pytest.approx(200)  # ALUA.BA: 1.000 USD al CCL
    assert r.perdida == pytest.approx(0.2 * 5177.6) and r.efecto_en_cartera == pytest.approx(-0.2)
    texto = texto_caida(r)
    assert "Si TODAS tus posiciones caen 20%" in texto and "- GGAL: vale US$ 800" in texto


@pytest.mark.parametrize("caida, simbolo, error", [(0, None, "entre 0 y 100"), (150, None, "entre 0 y 100"),
                                                    (10, "MSFT", "no está en tu cartera")])
def test_errores(cartera, caida, simbolo, error):
    with pytest.raises(ValueError, match=error):
        calcular_caida(cartera.estado(), caida, simbolo)


def test_como_herramienta_del_asistente(cartera):
    assert "perdida_por_caida" in {h["name"] for h in HERRAMIENTAS}
    ctx = SimpleNamespace(cartera=cartera, buscador=lambda: SimpleNamespace(resolver=lambda t: t))
    e = EjecutorHerramientas(ctx)
    texto, error = e.ejecutar("perdida_por_caida", {"simbolo": "AAPL", "caida_pct": 12.5})
    assert not error and "Si AAPL cae 12,5%, perdés US$ 422." in texto
    texto, error = e.ejecutar("perdida_por_caida", {"simbolo": "", "caida_pct": 10})
    assert not error and "TODAS" in texto
    texto, error = e.ejecutar("perdida_por_caida", {"simbolo": "MSFT", "caida_pct": 10})
    assert error and "no está en tu cartera" in texto
