"""Vigía: te avisa durante la rueda cuando algo de tu cartera merece tu atención.

Qué dispara un aviso:
1. **Movimiento fuerte:** una posición sube o cae más que ``vigia.umbral_movimiento`` en el día
   (por defecto 4%). Si el movimiento llega al doble, avisa otra vez.
2. **Noticia importante:** un titular reciente que nombra a la empresa y usa palabras que suelen
   mover precios (resultados, guidance, adquisición, cambio de recomendación...), con el mismo
   puntaje que usa el resumen de cierre.

El aviso dice qué pasó y cuánto pesa en tu cartera; no dice si comprar o vender. Cada aviso se
manda una sola vez (se guarda en la base) y hay un tope diario para no llenarte de mensajes.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import String, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from monitor_mercado.aviso_legal import pie_de_mensaje
from monitor_mercado.cartera.noticias_dia import NoticiaDestacada, noticias_importantes
from monitor_mercado.cartera.reporte import pct, usd
from monitor_mercado.cartera.servicio import EstadoPosicion, ServicioCartera
from monitor_mercado.configuracion import Configuracion
from monitor_mercado.db import Base
from monitor_mercado.mercados import esta_abierto
from monitor_mercado.notificaciones.formato import numero

log = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class AvisoEnviado(Base):
    """Avisos del vigía ya mandados (para no repetirlos)."""

    __tablename__ = "vigia_avisos"

    clave: Mapped[str] = mapped_column(String(120), primary_key=True)
    enviado_en: Mapped[datetime] = mapped_column(default=_ahora, index=True)


@dataclass(frozen=True)
class Aviso:
    """Algo que merece tu atención."""

    clave: str
    simbolo: str
    texto: str
    noticias: list[NoticiaDestacada] = field(default_factory=list)


class ServicioVigia:
    """Revisa movimientos y noticias de tu cartera y arma los avisos nuevos."""

    def __init__(self, cartera: ServicioCartera, cfg: Configuracion, motor: Engine,
                 fuentes=None, nombres=None) -> None:
        self._cartera = cartera
        self._cfg = cfg
        self._sesiones = sessionmaker(motor, expire_on_commit=False)
        self._fuentes = fuentes or []
        self._nombres = nombres

    # ------------------------------------------------------------ registro
    def _ya_enviado(self, clave: str) -> bool:
        with self._sesiones() as s:
            return s.get(AvisoEnviado, clave) is not None

    def _enviados_hoy(self, ahora: datetime) -> int:
        inicio = datetime.combine(ahora.astimezone(NY).date(), datetime.min.time(), NY).astimezone(timezone.utc)
        with self._sesiones() as s:
            return s.scalar(select(func.count()).select_from(AvisoEnviado)
                            .where(AvisoEnviado.enviado_en >= inicio.replace(tzinfo=None))) or 0

    def marcar(self, avisos: list[Aviso], ahora: datetime | None = None) -> None:
        """Registra los avisos como enviados (se llama después de mandarlos)."""
        momento = (ahora or _ahora()).astimezone(timezone.utc).replace(tzinfo=None)
        with self._sesiones.begin() as s:
            for a in avisos:
                s.merge(AvisoEnviado(clave=a.clave, enviado_en=momento))

    # ------------------------------------------------------------- revisar
    def revisar(self, ahora: datetime | None = None, forzar: bool = False) -> list[Aviso]:
        """Avisos nuevos (todavía no enviados). Sin ``forzar``, solo mira lo que está en horario de rueda.

        No los marca como enviados: llamá a :meth:`marcar` una vez que salieron.
        """
        cfg = self._cfg.vigia
        ahora = ahora or _ahora()
        disponibles = cfg.max_avisos_dia - self._enviados_hoy(ahora)
        if disponibles <= 0:
            log.info("Vigía: se llegó al tope de %d avisos de hoy.", cfg.max_avisos_dia)
            return []
        estado = self._cartera.estado()
        abiertas = [f for f in estado.posiciones if f.precio is not None
                    and (forzar or esta_abierto(f.simbolo, ahora))]
        if not abiertas:
            return []

        noticias: list[NoticiaDestacada] = []
        if cfg.noticias and self._fuentes and self._nombres:
            variaciones = {f.simbolo: f.variacion_dia for f in abiertas}
            noticias = [d for d in noticias_importantes(self._fuentes, self._nombres, variaciones,
                                                        maximo=20, por_simbolo=2, ahora=ahora)
                        if d.puntos >= cfg.puntaje_minimo_noticia
                        and ahora - d.noticia.publicada <= timedelta(hours=cfg.horas_noticia)]
        por_simbolo: dict[str, list[NoticiaDestacada]] = {}
        for d in noticias:
            por_simbolo.setdefault(d.simbolo, []).append(d)

        avisos: list[Aviso] = []
        dia = ahora.astimezone(NY).date().isoformat()
        con_movimiento = set()
        for f in sorted(abiertas, key=lambda f: -abs(f.variacion_dia or 0)):
            aviso = self._aviso_movimiento(f, dia, por_simbolo.get(f.simbolo, []))
            if aviso is not None:
                con_movimiento.add(f.simbolo)
                if not self._ya_enviado(aviso.clave):
                    avisos.append(aviso)
        for d in noticias:
            if d.simbolo in con_movimiento:
                continue  # ya va dentro del aviso de movimiento
            clave = "not:" + hashlib.sha1((d.noticia.url or d.noticia.titulo).encode()).hexdigest()[:20]
            if not self._ya_enviado(clave) and all(a.clave != clave for a in avisos):
                f = next(x for x in abiertas if x.simbolo == d.simbolo)
                avisos.append(Aviso(clave, d.simbolo, _texto_noticia(f, d), [d]))
        return avisos[:disponibles]

    def _aviso_movimiento(self, f: EstadoPosicion, dia: str, noticias: list[NoticiaDestacada]) -> Aviso | None:
        umbral = self._cfg.vigia.umbral_movimiento
        v = f.variacion_dia
        if v is None or abs(v) < umbral:
            return None
        nivel = 2 if abs(v) >= 2 * umbral else 1
        clave = f"mov:{f.simbolo}:{dia}:{'+' if v > 0 else '-'}:{nivel}"
        # Si ya avisamos el nivel 2, no tiene sentido avisar el 1 (y viceversa: el 2 sí vuelve a avisar).
        if nivel == 1 and self._ya_enviado(f"mov:{f.simbolo}:{dia}:{'+' if v > 0 else '-'}:2"):
            return None
        return Aviso(clave, f.simbolo, _texto_movimiento(f, nivel, noticias), noticias)


def _texto_movimiento(f: EstadoPosicion, nivel: int, noticias: list[NoticiaDestacada]) -> str:
    sube = (f.variacion_dia or 0) > 0
    titulo = ("🚀" if sube else "🔻") + (" Movimiento muy fuerte" if nivel == 2 else " Movimiento fuerte")
    lineas = [
        f"{titulo}: {f.simbolo} {'sube' if sube else 'cae'} {pct(f.variacion_dia)} hoy, a US$ {numero(f.precio)}.",
        f"Pesa {numero(100 * f.peso, 1)}% de tu cartera: {usd(f.resultado_dia, True)} en el día.",
    ]
    if f.resultado_pct is not None:
        lineas.append(f"Contra tu precio de compra: {pct(f.resultado_pct)} ({usd(f.resultado, True)}).")
    if noticias:
        lineas += ["", "📰 Puede tener que ver:"] + [f"• {d.noticia.titulo}" for d in noticias[:2]]
    return _cerrar(lineas, f.simbolo)


def _texto_noticia(f: EstadoPosicion, d: NoticiaDestacada) -> str:
    lineas = [f"📰 Noticia importante de {f.simbolo}: {d.noticia.titulo}",
              f"Hoy {pct(f.variacion_dia)} · pesa {numero(100 * f.peso, 1)}% de tu cartera."]
    if d.noticia.url:
        lineas.append(d.noticia.url)
    return _cerrar(lineas, f.simbolo)


def _cerrar(lineas: list[str], simbolo: str) -> str:
    lineas += ["", f"Para mirarlo con calma: /analisis {simbolo} · /noticias {simbolo} · /grafico {simbolo}.",
               "Te aviso para que lo mires vos: la decisión de comprar, vender o esperar es tuya."]
    return "\n".join(lineas) + pie_de_mensaje()
