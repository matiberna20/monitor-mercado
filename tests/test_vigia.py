"""Vigía: avisos de movimientos fuertes y noticias importantes durante la rueda."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from monitor_mercado.cartera.servicio import ServicioCartera
from monitor_mercado.cartera.vigia import ServicioVigia
from monitor_mercado.configuracion import Configuracion
from monitor_mercado.db import crear_motor
from monitor_mercado.noticias.modelos import Noticia
from monitor_mercado.noticias.nombres import ResolutorNombres

ABIERTO = datetime(2026, 12, 21, 16, 0, tzinfo=timezone.utc)  # lunes 11:00 de Nueva York
CERRADO = datetime(2026, 12, 20, 16, 0, tzinfo=timezone.utc)  # domingo


class FuenteFalsa:
    nombre = "F"

    def __init__(self, titulares):
        self.titulares = titulares  # {simbolo: [(titulo, horas_atras)]}

    def aplica(self, s):
        return True

    def buscar(self, s, empresa, dias):
        return [Noticia(s, t, "f", f"https://ej.com/{s}/{i}", ABIERTO - timedelta(hours=h))
                for i, (t, h) in enumerate(self.titulares.get(s, []))]


def armar(tmp_path, proveedor, titulares=None, **vigia):
    proveedor.fijar("NVDA", 92, cierre=100)  # -8%
    proveedor.fijar("AAPL", 101, cierre=100)  # +1%
    proveedor.fijar("JPM", 100, cierre=100)
    ruta = tmp_path / "c.csv"
    ruta.write_text("simbolo,cantidad,precio_compra,moneda,fecha_compra,nota\n"
                    "NVDA,100,80,USD,,\nAAPL,50,,USD,,\nJPM,10,90,USD,,\n", encoding="utf-8")
    cfg = Configuracion.model_validate({"vigia": {"umbral_movimiento": 0.05, **vigia}})
    motor = crear_motor(":memory:")
    nombres = ResolutorNombres(tmp_path / "n.json", {"NVDA": "Nvidia", "AAPL": "Apple", "JPM": "JPMorgan"})
    return ServicioVigia(ServicioCartera(ruta, proveedor, cfg, motor), cfg, motor,
                         [FuenteFalsa(titulares or {})], nombres)


def test_movimiento_fuerte_con_noticia_relacionada(tmp_path, proveedor):
    v = armar(tmp_path, proveedor, {"NVDA": [("Nvidia shares plunge after export ban", 1)]})
    [aviso] = v.revisar(ABIERTO)
    assert aviso.simbolo == "NVDA" and aviso.clave.startswith("mov:NVDA:2026-12-21:-:1")
    for parte in ("NVDA cae -8,0% hoy", "Pesa", "-US$ 800 en el día", "+15,0%", "Nvidia shares plunge",
                  "la decisión de comprar, vender o esperar es tuya", "no es una recomendación"):
        assert parte in aviso.texto
    # Sin marcar, vuelve a aparecer; marcado, no se repite.
    assert len(v.revisar(ABIERTO)) == 1
    v.marcar([aviso], ABIERTO)
    assert v.revisar(ABIERTO + timedelta(minutes=15)) == []


def test_si_se_duplica_el_movimiento_avisa_otra_vez(tmp_path, proveedor):
    v = armar(tmp_path, proveedor)
    v.marcar(v.revisar(ABIERTO), ABIERTO)
    proveedor.fijar("NVDA", 88, cierre=100)  # -12%: más del doble del umbral
    [aviso] = v.revisar(ABIERTO + timedelta(minutes=30))
    assert aviso.clave.endswith(":2") and "Movimiento muy fuerte" in aviso.texto


def test_noticia_importante_sin_movimiento(tmp_path, proveedor):
    v = armar(tmp_path, proveedor, {"JPM": [("JPMorgan earnings beat, raises guidance", 1),
                                            ("JPMorgan opens a branch", 1),
                                            ("JPMorgan acquisition talks", 30)]})  # vieja: no
    avisos = v.revisar(ABIERTO)
    noticias = [a for a in avisos if a.simbolo == "JPM"]
    assert len(noticias) == 1 and "earnings beat" in noticias[0].texto and "https://ej.com/JPM/0" in noticias[0].texto
    assert {a.simbolo for a in avisos} == {"NVDA", "JPM"}


def test_horario_tope_y_desactivar_noticias(tmp_path, proveedor):
    v = armar(tmp_path, proveedor, {"JPM": [("JPMorgan earnings beat", 1)]})
    assert v.revisar(CERRADO) == []  # domingo: nada
    assert len(v.revisar(CERRADO, forzar=True)) == 2
    con_tope = armar(tmp_path, proveedor, {"JPM": [("JPMorgan earnings beat", 1)]}, max_avisos_dia=1)
    con_tope.marcar(con_tope.revisar(ABIERTO), ABIERTO)
    assert con_tope.revisar(ABIERTO) == []  # llegó al tope de hoy
    sin_noticias = armar(tmp_path, proveedor, {"JPM": [("JPMorgan earnings beat", 1)]}, noticias=False)
    assert [a.simbolo for a in sin_noticias.revisar(ABIERTO)] == ["NVDA"]


def test_comando_telegram(tmp_path, proveedor, servicio):
    from tests.test_bot import _llamar
    from monitor_mercado.notificaciones import telegram_bot as bot

    v = armar(tmp_path, proveedor)
    respuestas, enviados = _llamar(bot.cmd_vigia, servicio, [], ctx=SimpleNamespace(vigia=v))
    assert len(enviados) == 1 and "NVDA cae" in enviados[0][1]
    respuestas, enviados = _llamar(bot.cmd_vigia, servicio, [], ctx=SimpleNamespace(vigia=v))
    assert enviados == [] and "Nada nuevo" in respuestas[-1]  # ya se avisó: no se repite
