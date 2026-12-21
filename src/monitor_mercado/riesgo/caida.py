"""Pérdida por caída: cuánto perdés si una posición (o toda la cartera) cae X%.

Es una cuenta directa sobre el valor de hoy, sin beta ni correlaciones (para eso está
la prueba de estrés). Existe para que un asistente de IA no tenga que hacer la cuenta
él mismo: los modelos chicos se equivocan con la aritmética.
"""

from __future__ import annotations

from dataclasses import dataclass

from monitor_mercado.cartera.reporte import pct, usd
from monitor_mercado.cartera.servicio import EstadoCartera
from monitor_mercado.notificaciones.formato import numero


@dataclass(frozen=True)
class PerdidaPosicion:
    """Una posición y lo que perdería."""

    simbolo: str
    valor: float  # USD hoy
    peso: float
    perdida: float  # USD (positivo = lo que se pierde)


@dataclass(frozen=True)
class ResultadoCaida:
    """Resultado de la cuenta."""

    caida: float  # fracción (0.10 = 10%)
    valor_cartera: float
    posiciones: list[PerdidaPosicion]  # las que caen
    toda_la_cartera: bool

    @property
    def perdida(self) -> float:
        return sum(p.perdida for p in self.posiciones)

    @property
    def valor_despues(self) -> float:
        return self.valor_cartera - self.perdida

    @property
    def efecto_en_cartera(self) -> float:
        """Variación de la cartera entera (fracción, negativa)."""
        return -self.perdida / self.valor_cartera if self.valor_cartera else 0.0


def calcular_caida(estado: EstadoCartera, caida_pct: float, simbolo: str | None = None) -> ResultadoCaida:
    """Pérdida si ``simbolo`` (o, sin símbolo, todas las posiciones) cae ``caida_pct`` %.

    Raises:
        ValueError: Si el porcentaje no está entre 0 y 100, o el símbolo no está en la cartera o no tiene precio.
    """
    if not 0 < caida_pct <= 100:
        raise ValueError("La caída tiene que estar entre 0 y 100% (ej. 10).")
    caida = caida_pct / 100
    con_valor = [f for f in estado.posiciones if f.valor]
    if simbolo:
        simbolo = simbolo.upper()
        elegidas = [f for f in con_valor if f.simbolo == simbolo]
        if not elegidas:
            raise ValueError(f"{simbolo} no está en tu cartera o no tiene precio ahora.")
    else:
        elegidas = con_valor
    posiciones = sorted((PerdidaPosicion(f.simbolo, f.valor, f.peso, f.valor * caida) for f in elegidas),
                        key=lambda p: -p.perdida)
    return ResultadoCaida(caida, estado.valor, posiciones, toda_la_cartera=not simbolo)


def texto_caida(r: ResultadoCaida) -> str:
    """Texto con la cuenta ya hecha (lo lee el asistente)."""
    c = numero(100 * r.caida, 1).rstrip("0").rstrip(",")
    if not r.posiciones:
        return "No hay posiciones con precio para calcular."
    if r.toda_la_cartera:
        lineas = [f"Si TODAS tus posiciones caen {c}%, perdés {usd(r.perdida)}: la cartera pasa de "
                  f"{usd(r.valor_cartera)} a {usd(r.valor_despues)} ({pct(r.efecto_en_cartera)}).",
                  "Pérdida por posición (de mayor a menor):"]
        lineas += [f"- {p.simbolo}: vale {usd(p.valor)} ({numero(100 * p.peso, 1)}% de la cartera) → perdés "
                   f"{usd(p.perdida)}" for p in r.posiciones]
    else:
        p = r.posiciones[0]
        lineas = [f"{p.simbolo} vale hoy {usd(p.valor)} ({numero(100 * p.peso, 1)}% de la cartera).",
                  f"Si {p.simbolo} cae {c}%, perdés {usd(p.perdida)}.",
                  f"La cartera pasa de {usd(r.valor_cartera)} a {usd(r.valor_despues)} "
                  f"({pct(r.efecto_en_cartera)} para toda la cartera)."]
    lineas.append("Cuenta directa sobre el valor de hoy, en dólares (lo que está en pesos, al CCL). No es una "
                  "predicción: para un escenario de mercado con beta y correlaciones, usar la prueba de estrés.")
    return "\n".join(lineas)
