"""Servidor MCP (Model Context Protocol) por stdin/stdout: `monitor mcp`.

Expone las mismas herramientas de solo lectura que usa el asistente de Telegram
(cartera, precios, noticias, resultados, diario, alertas y stops, dividendos,
rebalanceo, prueba de estrés y tamaño de posición) para que otro agente de IA
—por ejemplo OpenJarvis— pueda consultar el monitor.

Decisiones:
- Implementación mínima del protocolo (JSON-RPC 2.0, un mensaje por línea), sin
  dependencias nuevas: initialize, tools/list, tools/call y ping.
- La salida va en ASCII (``ensure_ascii``): en Windows el cliente puede leer la
  tubería con la codificación local (cp1252) y los emojis o acentos en UTF-8 se
  romperían. JSON escapa esos caracteres y el cliente los recupera intactos.
- stdout queda reservado para el protocolo: cualquier ``print`` (yfinance a
  veces imprime) se desvía a stderr, igual que los logs.
- Solo lectura: ninguna herramienta crea, borra ni opera nada.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import IO, Any, Callable

log = logging.getLogger(__name__)

VERSION_PROTOCOLO = "2025-03-26"

INSTRUCCIONES = (
    "Herramientas del monitor de mercado personal del usuario (datos reales de su cartera, precios con "
    "15-20 minutos de demora). Son de solo lectura. Nunca des recomendaciones de compra o venta: respondé "
    "con datos y contexto. Montos en dólares salvo que se indique otra cosa."
)


def definiciones_mcp() -> list[dict[str, Any]]:
    """Las herramientas del asistente en el formato de MCP (``inputSchema`` en vez de ``input_schema``)."""
    from monitor_mercado.asistente.herramientas import HERRAMIENTAS

    return [{"name": h["name"], "description": h["description"], "inputSchema": h["input_schema"]}
            for h in HERRAMIENTAS]


class ServidorMCP:
    """Atiende mensajes JSON-RPC; ``ejecutor`` se crea recién cuando hace falta (al primer tools/call)."""

    def __init__(self, crear_ejecutor: Callable[[], Any]) -> None:
        self._crear_ejecutor = crear_ejecutor
        self._ejecutor = None

    def _ejecutor_listo(self):
        if self._ejecutor is None:
            self._ejecutor = self._crear_ejecutor()
        return self._ejecutor

    def atender(self, mensaje: dict) -> dict | None:
        """Respuesta a un mensaje, o None si es una notificación (no lleva respuesta)."""
        metodo, id_ = mensaje.get("method"), mensaje.get("id")
        if id_ is None:  # notificación (ej. notifications/initialized)
            return None
        try:
            resultado = self._resolver(metodo, mensaje.get("params") or {})
        except _ErrorRPC as e:
            return {"jsonrpc": "2.0", "id": id_, "error": {"code": e.codigo, "message": str(e)}}
        except Exception as e:  # noqa: BLE001 - nunca cortar el servidor
            log.exception("MCP: error atendiendo %s", metodo)
            return {"jsonrpc": "2.0", "id": id_, "error": {"code": -32603, "message": f"Error interno: {e}"}}
        return {"jsonrpc": "2.0", "id": id_, "result": resultado}

    def _resolver(self, metodo: str | None, params: dict) -> dict:
        if metodo == "initialize":
            return {
                "protocolVersion": params.get("protocolVersion") or VERSION_PROTOCOLO,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "monitor-mercado", "version": "0.1.0"},
                "instructions": INSTRUCCIONES,
            }
        if metodo == "ping":
            return {}
        if metodo == "tools/list":
            return {"tools": definiciones_mcp()}
        if metodo == "tools/call":
            nombre = params.get("name")
            if not nombre:
                raise _ErrorRPC(-32602, "Falta el nombre de la herramienta")
            texto, es_error = self._ejecutor_listo().ejecutar(nombre, params.get("arguments") or {})
            return {"content": [{"type": "text", "text": texto}], "isError": es_error}
        raise _ErrorRPC(-32601, f"Método no soportado: {metodo}")


class _ErrorRPC(Exception):
    def __init__(self, codigo: int, mensaje: str) -> None:
        super().__init__(mensaje)
        self.codigo = codigo


def servir(servidor: ServidorMCP, entrada: IO[bytes], salida: IO[bytes]) -> None:
    """Lee mensajes por línea de ``entrada`` y escribe las respuestas en ``salida`` hasta que se cierre."""
    for linea in entrada:
        texto = linea.decode("utf-8", errors="replace").strip()
        if not texto:
            continue
        try:
            mensaje = json.loads(texto)
        except json.JSONDecodeError:
            respuesta = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON inválido"}}
        else:
            respuesta = servidor.atender(mensaje) if isinstance(mensaje, dict) else None
        if respuesta is not None:
            salida.write((json.dumps(respuesta, ensure_ascii=True) + "\n").encode("ascii"))
            salida.flush()


def bloque_openjarvis(python: str) -> str:
    """Configuración para pegar en el config.toml de OpenJarvis, con la ruta de Python de esta PC.

    Args:
        python: Ejecutable de Python del entorno donde está instalado el monitor (``sys.executable``).
    """
    servidores = json.dumps([{"name": "monitor-mercado", "command": python,
                              "args": ["-m", "monitor_mercado.cli", "mcp"]}])
    # En TOML, '...' es literal (las barras de Windows quedan como están). Si la ruta tuviera una
    # comilla simple, se usa un string común con el JSON escapado.
    valor = f"'{servidores}'" if "'" not in servidores else json.dumps(servidores)
    nombres = ",".join(h["name"] for h in definiciones_mcp())
    return (
        "# --- Monitor de mercado: pegar en el config.toml de OpenJarvis (jarvis config path) ---\n"
        "[tools.mcp]\n"
        "enabled = true\n"
        f"servers = {valor}\n"
        "\n"
        "# Si tu [agent] tiene una lista fija de herramientas (tools = \"...\"), sumale estas; si no tiene\n"
        "# lista, OpenJarvis carga todas las del monitor solo:\n"
        f"# tools = \"think,calculator,{nombres}\"\n"
        "#\n"
        "# Sugerido: un agente que elija herramientas solo y responda en español.\n"
        "# [agent]\n"
        "# default_agent = \"orchestrator\"\n"
        "# objective = \"Responder en español sobre mi cartera usando las herramientas del monitor de mercado. "
        "Nunca recomendar comprar o vender.\"\n"
    )


def main() -> None:
    """Punto de entrada de `monitor mcp`."""
    from monitor_mercado.aplicacion import armar_contexto
    from monitor_mercado.asistente.herramientas import EjecutorHerramientas

    protocolo = sys.stdout.buffer
    sys.stdout = sys.stderr  # cualquier print va a stderr: stdout es solo del protocolo
    servidor = ServidorMCP(lambda: EjecutorHerramientas(armar_contexto()))
    servir(servidor, sys.stdin.buffer, protocolo)
