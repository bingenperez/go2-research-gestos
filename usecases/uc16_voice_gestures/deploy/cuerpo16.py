"""usecases/uc16_voice_gestures/deploy/cuerpo16.py

El cuerpo de uc15 (postura.Cuerpo, sin modificarlo) con UNA orden en cola.

Prueba en el robot (2026-12-02): «Levántate» y, cuando ya parecia de pie,
«Hola Mupi». La secuencia de levantarse dura ~6 s (StandUp, 3 s, BalanceStand,
2 s, 1 s estable: los tiempos de uc10) aunque se ve de pie a los 2-3 s. uc15
rechaza lo que llega mientras tanto («Espera, que estoy en ello») y lo
olvida: Hello no se llego a enviar.

Ahora, mientras termina una secuencia:
- la orden que llega se guarda (solo una: la ultima sustituye a la anterior)
  y se confirma «Vale, en cuanto termine» («¡Hola! En cuanto termine, te
  saludo» si es el saludo);
- al acabar bien la secuencia, se ejecuta con la postura de ESE momento (si
  ya no hace falta, o no se puede, lo dice: «Ya estoy de pie»...);
- se descarta si la secuencia falla o se corta, con «para» y al salir.
Igual que en uc15: mientras el vigilante lo tumba no se aceptan ordenes, y
con los motores calientes no se levanta.

Cierre (Ctrl+C) a mitad de un movimiento: en uc15, si en ese instante la
altura esta entre posturas (DESCONOCIDO), no se manda nada y solo se avisa
(«compruébalo, L2+B»). Aqui, si sigue llegando el estado, se espera hasta
`al_salir.espera_postura_s` (5 s) a que el movimiento acabe y entonces se
decide como en uc15 (de pie o sentado -> se tumba).
Se espera a una postura ESTABLE (la misma durante `acciones.estable_s`), no
a la primera que se lea: al levantarse desde tumbado el cuerpo pasa por la
altura de «sentado», y tomarla por buena mandaba un RiseSit que no tocaba
(visto con el robot simulado). Por lo mismo, tambien se espera si el Ctrl+C
corta una secuencia en marcha, aunque la altura de ese instante caiga en el
rango de otra postura.
"""
from __future__ import annotations

import asyncio

from postura import DESCONOCIDO, FRASES, Cuerpo   # uc15

FRASES_COLA = {"saludar": "¡Hola! En cuanto termine, te saludo."}
FRASE_COLA = "Vale, en cuanto termine."
# Frases de ordenar() que significan «no hago nada»: si salen al ejecutar la
# orden guardada, se dicen (las de «empiezo a hacerlo» ya se dijeron al guardarla).
NO_SE_HACE = {FRASES[k] for k in ("ya_sentado", "ya_de_pie", "ya_tumbado", "ocupado",
                                  "desconocido", "caliente")}


class Cuerpo16(Cuerpo):
    def __init__(self, salida, estado, cfg: dict, *a, **kw) -> None:
        super().__init__(salida, estado, cfg, *a, **kw)
        self.cola: list[str] | None = None
        self._siguiente: asyncio.Task | None = None
        self._cerrando = False
        self.espera_postura_s = float((cfg.get("al_salir") or {}).get("espera_postura_s", 5.0))

    def _del_vigilante(self) -> bool:
        return self.que.startswith("tumbar(")        # _tumbar_solo: «tumbar(tiempo)»...

    async def ordenar(self, ordenes: list[str]) -> str | None:
        if not ordenes:
            return None
        if "parar" in ordenes:
            self._vaciar_cola()
            return await super().ordenar(ordenes)
        if self.ocupado and not self._del_vigilante() and not self._cerrando:
            self.cola = list(ordenes)
            self.t_ultima_orden = self.reloj()
            self.avisado_previo = False
            self.log(f"  [cuerpo] en cola: {'+'.join(ordenes)} (cuando acabe {self.que})")
            return FRASES_COLA.get(ordenes[0], FRASE_COLA)
        return await super().ordenar(ordenes)

    def _vaciar_cola(self) -> None:
        if self.cola:
            self.log(f"  [cuerpo] cola descartada: {'+'.join(self.cola)}")
        self.cola = None
        if self._siguiente is not None and not self._siguiente.done():
            self._siguiente.cancel()

    async def _ejecutar(self, ordenes: list[str], motivo: str) -> None:
        ok = False
        try:
            await super()._ejecutar(ordenes, motivo)
            ok = bool(self.historial) and self.historial[-1]["resultado"] == "ok"
        finally:
            cola, self.cola = self.cola, None
            if cola and ok and not self._cerrando:
                previa = asyncio.current_task()
                self._siguiente = asyncio.get_running_loop().create_task(self._hacer_cola(cola, previa))
            elif cola:
                self.log(f"  [cuerpo] cola descartada: {'+'.join(cola)} (la secuencia anterior no acabo bien)")

    async def _hacer_cola(self, cola: list[str], previa: asyncio.Task) -> None:
        await asyncio.wait({previa})                  # que la anterior haya terminado del todo
        if self._cerrando or self.ocupado:
            return
        self.log(f"  [cuerpo] hago lo de la cola: {'+'.join(cola)}")
        frase = await self.ordenar(cola)
        if frase in NO_SE_HACE:
            await self.decir(frase)

    async def cerrar(self, tumbar: bool = True) -> str:
        self._cerrando = True
        self._vaciar_cola()
        en_marcha = self.ocupado
        if en_marcha:                                 # lo mismo que hace uc15, pero antes de esperar
            self.tarea.cancel()
            try:
                await self.tarea
            except (asyncio.CancelledError, Exception):
                pass
        await self._esperar_postura(en_marcha)
        return await super().cerrar(tumbar=tumbar)

    async def _esperar_postura(self, en_marcha: bool) -> None:
        """Moviendose (secuencia cortada o a media altura) y con estado
        llegando: esperar a una postura estable."""
        if not self.estado.frescos() or (not en_marcha and self.postura() != DESCONOCIDO):
            return
        estable = float(self.c.get("estable_s", 1.0))
        self.log(f"  al salir se esta moviendo: espero hasta {self.espera_postura_s:.0f} s "
                 "a que acabe el movimiento")
        fin = self.reloj() + self.espera_postura_s
        vista, desde = None, self.reloj()
        while self.reloj() < fin:
            p = self.postura()
            if p != vista:
                vista, desde = p, self.reloj()
            elif p != DESCONOCIDO and self.reloj() - desde >= estable:
                self.log(f"  ya esta {p.lower()} (estable)")
                return
            await asyncio.sleep(0.05)
        self.log(f"  sigue sin estar quieto tras {self.espera_postura_s:.0f} s")
