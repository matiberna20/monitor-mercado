"""Servidor MCP para agentes externos (OpenJarvis): protocolo, codificación, configuración y herramientas nuevas."""

import io
import json
import subprocess
import sys
import tomllib
from types import SimpleNamespace

import pytest

from monitor_mercado.mcp_servidor import ServidorMCP, bloque_openjarvis, definiciones_mcp, servir


class EjecutorFalso:
    def __init__(self):
        self.llamadas = []

    def ejecutar(self, nombre, entrada):
        self.llamadas.append((nombre, entrada))
        return f"🟢 {nombre}: +1,5% (ñandú)", nombre == "precio" and entrada.get("simbolo") == "XXX"


def conversar(*mensajes, ejecutor=None):
    """Manda mensajes por la "tubería" y devuelve las respuestas (y la salida cruda)."""
    entrada = io.BytesIO("".join(json.dumps(m) + "\n" for m in mensajes).encode())
    salida = io.BytesIO()
    servir(ServidorMCP(lambda: ejecutor or EjecutorFalso()), entrada, salida)
    crudo = salida.getvalue()
    return [json.loads(linea) for linea in crudo.decode("ascii").splitlines()], crudo


def test_saludo_lista_y_llamada():
    ejecutor = EjecutorFalso()
    respuestas, crudo = conversar(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},  # notificación: sin respuesta
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ver_cartera", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "precio", "arguments": {"simbolo": "XXX"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "ping"},
        ejecutor=ejecutor,
    )
    assert [r["id"] for r in respuestas] == [1, 2, 3, 4, 5]
    inicio = respuestas[0]["result"]
    assert inicio["serverInfo"]["name"] == "monitor-mercado" and "tools" in inicio["capabilities"]
    assert "Nunca des recomendaciones" in inicio["instructions"]

    herramientas = {h["name"]: h for h in respuestas[1]["result"]["tools"]}
    assert {"ver_cartera", "precio", "rebalanceo", "prueba_estres", "tamano_posicion"} <= set(herramientas)
    assert herramientas["precio"]["inputSchema"]["required"] == ["simbolo"]

    llamada = respuestas[2]["result"]
    assert llamada == {"content": [{"type": "text", "text": "🟢 ver_cartera: +1,5% (ñandú)"}], "isError": False}
    assert respuestas[3]["result"]["isError"] is True
    assert respuestas[4]["result"] == {}
    crudo.decode("ascii")  # todo ASCII: sin problemas de codificación en Windows
    assert ejecutor.llamadas == [("ver_cartera", {}), ("precio", {"simbolo": "XXX"})]


def test_errores_del_protocolo():
    entrada = io.BytesIO(b"esto no es json\n\n" + json.dumps(
        {"jsonrpc": "2.0", "id": 7, "method": "resources/list"}).encode() + b"\n" + json.dumps(
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {}}).encode() + b"\n")
    salida = io.BytesIO()
    servir(ServidorMCP(EjecutorFalso), entrada, salida)
    invalido, desconocido, sin_nombre = [json.loads(x) for x in salida.getvalue().splitlines()]
    assert invalido["error"]["code"] == -32700
    assert desconocido["id"] == 7 and desconocido["error"]["code"] == -32601
    assert sin_nombre["error"]["code"] == -32602


def test_el_contexto_se_arma_recien_al_usar_una_herramienta():
    creado = []
    servidor = ServidorMCP(lambda: creado.append(1) or EjecutorFalso())
    servidor.atender({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert creado == []
    servidor.atender({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "dividendos"}})
    servidor.atender({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "dividendos"}})
    assert creado == [1]


@pytest.mark.parametrize("python", [r"C:\Users\Mati\creando software\.venv\Scripts\python.exe",
                                    "/home/mati/monitor/.venv/bin/python", r"C:\Users\D'Angelo\python.exe"])
def test_bloque_de_configuracion_para_openjarvis(python):
    bloque = bloque_openjarvis(python)
    config = tomllib.loads(bloque)
    assert config["tools"]["mcp"]["enabled"] is True
    [servidor] = json.loads(config["tools"]["mcp"]["servers"])
    assert servidor == {"name": "monitor-mercado", "command": python, "args": ["-m", "monitor_mercado.cli", "mcp"]}
    assert "tamano_posicion" in bloque and "orchestrator" in bloque


def test_proceso_real_por_stdin_stdout():
    """El comando de verdad: stdout solo tiene JSON-RPC (nada de prints ni logs)."""
    pedido = "".join(json.dumps(m) + "\n" for m in [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ])
    r = subprocess.run([sys.executable, "-m", "monitor_mercado.cli", "mcp"], input=pedido.encode(),
                       capture_output=True, timeout=120)
    lineas = r.stdout.decode("ascii").splitlines()
    assert len(lineas) == 2, r.stderr.decode(errors="replace")
    assert len(json.loads(lineas[1])["result"]["tools"]) == len(definiciones_mcp())


# ------------------------------------------------------------- herramientas nuevas
def test_herramientas_de_rebalanceo_y_tamano(tmp_path, proveedor):
    from monitor_mercado.asistente.herramientas import EjecutorHerramientas
    from monitor_mercado.cartera.servicio import ServicioCartera
    from monitor_mercado.configuracion import Configuracion
    from monitor_mercado.db import crear_motor
    from monitor_mercado.riesgo.tamano import ServicioTamano

    proveedor.fijar("AAPL", 200)
    ruta = tmp_path / "c.csv"
    ruta.write_text("simbolo,cantidad,precio_compra,moneda,fecha_compra,nota\nAAPL,50,,USD,,\n", encoding="utf-8")
    cfg = Configuracion.model_validate({"rebalanceo": {"objetivos": {"AAPL": 0.5}}})
    cartera = ServicioCartera(ruta, proveedor, cfg, crear_motor(":memory:"))
    ctx = SimpleNamespace(cartera=cartera, tamano=ServicioTamano(proveedor, cfg, cartera),
                          buscador=lambda: SimpleNamespace(resolver=lambda t: t))
    e = EjecutorHerramientas(ctx)

    texto, error = e.ejecutar("tamano_posicion", {"simbolo": "aapl", "entrada": 200, "stop": 190, "riesgo": "1%"})
    assert not error and "Acciones: 10" in texto  # 1% de 10.000 = 100 / 10 por acción
    texto, error = e.ejecutar("tamano_posicion", {"simbolo": "AAPL", "entrada": 200, "stop": 210, "riesgo": "1%"})
    assert error and "por debajo" in texto
    texto, error = e.ejecutar("rebalanceo", {})
    assert not error and "vender US$ 5.000" in texto
