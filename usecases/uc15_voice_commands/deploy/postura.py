"""usecases/uc15_voice_commands/deploy/postura.py

El cuerpo de Mupi: posturas por Sport Mode sobre la MISMA conexion WebRTC
del chat (sin DDS ni otra conexion).

    orden -> postura actual -> secuencia de comandos Sport Mode -> se comprueba
             con el estado (body_height) que ha llegado a donde tenia que llegar

La logica es la de uc10 (probada en el robot, 2026-11-17), pasada a asyncio:

    levantar   sentado -> RiseSit;  tumbado -> StandUp + BalanceStand
    tumbar     de pie -> StopMove + StandDown;  sentado -> RiseSit y luego eso
    sentar     de pie -> Sit;  tumbado -> primero levantar
    saludar    de pie -> Hello;  si no, primero levantar
    parar      cancela la secuencia en curso y manda StopMove

Solo esta lista blanca de comandos: StandUp, BalanceStand, StopMove,
StandDown, Hello, Sit, RiseSit. NUNCA Move (nada de andar ni girar) ni Damp.

Estado: `rt/lf/sportmodestate` por WebRTC. Nuestro Go2 da mode 0 en todas
las posturas: se clasifica por rangos de body_height (calibrados en uc10).
Temperatura: `rt/lf/lowstate`, la mas alta de los 12 motores.

Vigilante (los motores se calientan de pie; el robot se cayo una vez tras
mucho rato de pie): si lleva `max_s` levantado sin recibir ordenes de
movimiento, o algun motor pasa de `temp_tumbar_c`, avisa por voz y se tumba.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

DE_PIE, SENTADO, TUMBADO, DESCONOCIDO = "DE_PIE", "SENTADO", "TUMBADO", "DESCONOCIDO"

# api_id de Sport Mode. Los mismos en unitree_webrtc_connect 2.3.0 (SPORT_CMD y
# SPORT_CMD_MCF) y en el SDK oficial (unitree_sdk2py/go2/sport/sport_api.py).
SPORT_API = {"BalanceStand": 1002, "StopMove": 1003, "StandUp": 1004, "StandDown": 1005,
             "Sit": 1009, "RiseSit": 1010, "Hello": 1016}
PERMITIDAS = frozenset(SPORT_API)
TEMA_SPORT = "rt/api/sport/request"              # RTC_TOPIC["SPORT_MOD"]
TEMA_ESTADO = "rt/lf/sportmodestate"             # RTC_TOPIC["LF_SPORT_MOD_STATE"]
TEMA_LOWSTATE = "rt/lf/lowstate"                 # RTC_TOPIC["LOW_STATE"]


class Abortar(Exception):
    """Corta una secuencia. El mensaje es el resultado que se registra."""


def clasificar(altura: float, rangos: dict) -> str:
    for clave, postura in (("tumbado", TUMBADO), ("sentado", SENTADO), ("de_pie", DE_PIE)):
        lo, hi = rangos[clave]
        if float(lo) <= altura <= float(hi):
            return postura
    return DESCONOCIDO


# ===========================================================================
# Estado
# ===========================================================================
class EstadoRobot:
    """Ultimo body_height/mode (sportmodestate) y temperatura de motores (lowstate)."""

    def __init__(self, cfg: dict, reloj=time.monotonic) -> None:
        self.rangos = cfg["rangos_altura"]
        self.max_edad_s = float(cfg.get("max_edad_s", 1.0))
        self.reloj = reloj
        self.altura: float | None = None
        self.mode: int | None = None
        self.t = 0.0
        self.n = 0
        self.temp: float | None = None
        self.t_temp = 0.0
        self.n_low = 0

    @staticmethod
    def _datos(msg):
        return msg.get("data", msg) if isinstance(msg, dict) else None

    def al_estado(self, msg) -> None:
        d = self._datos(msg)
        if not isinstance(d, dict) or d.get("body_height") is None:
            return
        self.actualizar(float(d["body_height"]), d.get("mode"))

    def actualizar(self, altura: float, mode=None) -> None:
        self.altura = altura
        self.mode = None if mode is None else int(mode)
        self.t = self.reloj()
        self.n += 1

    def al_lowstate(self, msg) -> None:
        d = self._datos(msg)
        motores = d.get("motor_state") if isinstance(d, dict) else None
        if not isinstance(motores, list):
            return
        temps = [float(m["temperature"]) for m in motores[:12]
                 if isinstance(m, dict) and m.get("temperature") is not None]
        if temps:
            self.temp = max(temps)
            self.t_temp = self.reloj()
            self.n_low += 1

    def frescos(self) -> bool:
        return self.altura is not None and self.reloj() - self.t <= self.max_edad_s

    def postura(self) -> str:
        if not self.frescos():
            return DESCONOCIDO
        return clasificar(self.altura, self.rangos)

    def temperatura(self) -> float | None:
        """Temperatura maxima de los motores si es reciente (5 s)."""
        if self.temp is None or self.reloj() - self.t_temp > 5.0:
            return None
        return self.temp

    async def esperar_primero(self, timeout: float) -> bool:
        fin = self.reloj() + timeout
        while self.reloj() < fin:
            if self.n > 0:
                return True
            await asyncio.sleep(0.05)
        return False


def suscribir(conn, estado: EstadoRobot) -> None:
    ps = conn.datachannel.pub_sub
    ps.subscribe(TEMA_ESTADO, estado.al_estado)
    ps.subscribe(TEMA_LOWSTATE, estado.al_lowstate)


# ===========================================================================
# Salidas
# ===========================================================================
class SalidaWebRTC:
    """Comandos Sport Mode por el canal de datos de la conexion del chat."""

    nombre = "robot (Sport Mode por WebRTC)"

    def __init__(self, conn, timeout_s: float = 3.0, log=print) -> None:
        self.conn = conn
        self.timeout_s = timeout_s
        self.log = log

    async def llamar(self, nombre: str) -> int | None:
        """Codigo de respuesta (0 = aceptado) o None si no contesta a tiempo."""
        if nombre not in PERMITIDAS:
            raise ValueError(f"comando no permitido en uc15: {nombre}")
        self.log(f"  -> sport {nombre} ({SPORT_API[nombre]})")
        try:
            r = await asyncio.wait_for(self.conn.datachannel.pub_sub.publish_request_new(
                TEMA_SPORT, {"api_id": SPORT_API[nombre]}), timeout=self.timeout_s)
        except asyncio.TimeoutError:
            self.log(f"  [!] {nombre}: sin respuesta en {self.timeout_s:.0f} s (sigo mirando el estado)")
            return None
        return codigo_respuesta(r)


def codigo_respuesta(r) -> int:
    try:
        return int(r["data"]["header"]["status"]["code"])
    except (KeyError, TypeError, ValueError):
        return 0


class RobotSimulado:
    """Sin robot: hace de salida y mueve el body_height de un EstadoRobot como
    lo haria el Go2 (alturas medidas en uc10). `escala` acelera los tiempos."""

    nombre = "SIMULADO (sin robot)"
    ALTURA = {TUMBADO: 0.07, SENTADO: 0.228, DE_PIE: 0.315}

    def __init__(self, estado: EstadoRobot, inicial: str = TUMBADO, escala: float = 1.0,
                 log=print) -> None:
        self.estado = estado
        self.altura = self.ALTURA[inicial]
        self.escala = escala
        self.log = log
        self.llamadas: list[str] = []
        self.temp = 40.0
        self._mov: asyncio.Task | None = None
        self._pulso: asyncio.Task | None = None

    def arrancar(self) -> None:
        self._pulso = asyncio.get_running_loop().create_task(self._latir())

    def parar(self) -> None:
        for t in (self._pulso, self._mov):
            if t is not None:
                t.cancel()

    async def _latir(self) -> None:
        while True:
            self.estado.actualizar(self.altura, 0)
            self.estado.al_lowstate({"data": {"motor_state": [{"temperature": self.temp}] * 12}})
            await asyncio.sleep(0.02)

    async def _ir(self, destino: float, dur: float, pasando: float | None = None) -> None:
        if pasando is not None:
            await self._rampa(pasando, dur / 2)
            dur /= 2
        await self._rampa(destino, dur)

    async def _rampa(self, destino: float, dur: float) -> None:
        pasos = max(1, int(dur * self.escala / 0.02))
        ini = self.altura
        for i in range(1, pasos + 1):
            await asyncio.sleep(0.02)
            self.altura = ini + (destino - ini) * i / pasos

    def _mover(self, destino: float, dur: float, pasando: float | None = None) -> None:
        if self._mov is not None and not self._mov.done():
            self._mov.cancel()
        self._mov = asyncio.get_running_loop().create_task(self._ir(destino, dur, pasando))

    async def llamar(self, nombre: str) -> int:
        if nombre not in PERMITIDAS:
            raise ValueError(f"comando no permitido en uc15: {nombre}")
        self.llamadas.append(nombre)
        self.log(f"  -> [sim] {nombre}")
        p = clasificar(self.altura, self.estado.rangos)
        a = self.ALTURA
        if nombre == "StandUp" and p == TUMBADO:
            self._mover(0.30, 1.2)
        elif nombre == "BalanceStand" and self.altura > 0.2:
            self._mover(a[DE_PIE], 0.3)
        elif nombre == "StandDown" and p == DE_PIE:
            self._mover(a[TUMBADO], 1.5)
        elif nombre == "Sit" and p == DE_PIE:
            self._mover(a[SENTADO], 1.5)
        elif nombre == "RiseSit" and p == SENTADO:
            self._mover(a[DE_PIE], 1.5)
        elif nombre == "Hello" and p == DE_PIE:
            self._mover(a[DE_PIE], 3.0, pasando=0.25)
        elif nombre == "StopMove":
            if self._mov is not None and not self._mov.done():
                self._mov.cancel()
        return 0


# ===========================================================================
# El cuerpo
# ===========================================================================
# Frases cortas (con tildes: piper acentua mal sin ellas).
FRASES = {
    "saludar": "¡Hola!",
    "saludar_levantar": "¡Hola! Espera, que me levanto.",
    "sentar": "Vale, me siento.",
    "sentar_desde_tumbado": "Vale, me levanto y me siento.",
    "levantar": "Vale, me levanto.",
    "tumbar": "Vale, me tumbo.",
    "parar": "Quieto.",
    "ya_sentado": "Ya estoy sentado.",
    "ya_de_pie": "Ya estoy de pie.",
    "ya_tumbado": "Ya estoy tumbado.",
    "ocupado": "Espera, que estoy en ello.",
    "desconocido": "No sé bien en qué postura estoy, así que no me muevo.",
    "caliente": "Tengo los motores calientes. Déjame descansar un poco tumbado.",
    "fallo": "No he podido hacerlo. Si hace falta, usad el mando.",
    "aviso_previo": "Si no me decís nada, en {s} segundos me tumbo para no calentar los motores.",
    "aviso_tiempo": "Llevo mucho rato levantado. Me tumbo para que no se calienten los motores.",
    "aviso_temp": "Se me están calentando los motores. Me tumbo para descansar.",
}


class Cuerpo:
    """Ordenes de postura, una secuencia a la vez, con parada y vigilante.

    `decir(texto)` es asincrona y pone la frase en el altavoz (o la imprime).
    """

    def __init__(self, salida, estado: EstadoRobot, cfg: dict,
                 decir: Callable[[str], Awaitable[None]] | None = None, log=print,
                 reloj=time.monotonic) -> None:
        self.salida = salida
        self.estado = estado
        self.c = cfg["acciones"]
        self.cv = cfg["vigilante"]
        self.suelo = float(cfg["estado"]["rangos_altura"]["tumbado"][1])
        self.decir = decir or self._decir_consola
        self.log = log
        self.reloj = reloj
        self.tarea: asyncio.Task | None = None
        self.que: str = ""
        self.llamadas: list[str] = []
        self.historial: list[dict] = []
        self.t_ultima_orden = reloj()
        self.avisado_previo = False
        self._vigia: asyncio.Task | None = None

    @staticmethod
    async def _decir_consola(texto: str) -> None:
        print(f"Robot: {texto}")

    # -- consulta ----------------------------------------------------------
    def postura(self) -> str:
        return self.estado.postura()

    @property
    def ocupado(self) -> bool:
        return self.tarea is not None and not self.tarea.done()

    def caliente(self) -> bool:
        t = self.estado.temperatura()
        lim = self.cv.get("temp_tumbar_c")
        return t is not None and lim is not None and t >= float(lim)

    # -- entrada: ordenes ya interpretadas -----------------------------------
    async def ordenar(self, ordenes: list[str]) -> str | None:
        """Lanza la secuencia (sin esperar a que acabe) y devuelve la frase
        corta de confirmacion, o None si no hay orden de movimiento."""
        if not ordenes:
            return None
        self.t_ultima_orden = self.reloj()
        self.avisado_previo = False
        if "parar" in ordenes:
            await self.parar()
            return FRASES["parar"]
        if self.ocupado:
            return FRASES["ocupado"]
        p = self.postura()
        primera = ordenes[0]
        if p == DESCONOCIDO:
            self._apuntar(ordenes, p, "estado_desconocido")
            return FRASES["desconocido"]
        sube = (primera in ("levantar", "saludar") and p != DE_PIE) or \
               (primera == "sentar" and p == TUMBADO)
        if sube and self.caliente():
            self._apuntar(ordenes, p, "caliente")
            return FRASES["caliente"]
        # lo que no hace nada, se dice y ya
        if len(ordenes) == 1:
            ya = {("sentar", SENTADO): "ya_sentado", ("levantar", DE_PIE): "ya_de_pie",
                  ("tumbar", TUMBADO): "ya_tumbado"}.get((primera, p))
            if ya:
                self._apuntar(ordenes, p, ya)
                return FRASES[ya]
        frase = {
            "saludar": FRASES["saludar"] if p == DE_PIE else FRASES["saludar_levantar"],
            "sentar": FRASES["sentar_desde_tumbado"] if p == TUMBADO else FRASES["sentar"],
            "levantar": FRASES["levantar"],
            "tumbar": FRASES["tumbar"],
        }[primera]
        self._lanzar(ordenes, "orden")
        return frase

    async def parar(self) -> None:
        """Corta la secuencia en curso y manda StopMove (si no esta tumbado).
        Un cambio de postura que el robot ya ha empezado puede terminar."""
        que = self.que if self.ocupado else ""
        if self.ocupado:
            self.tarea.cancel()
            try:
                await self.tarea
            except (asyncio.CancelledError, Exception):
                pass
        # con una secuencia cortada, siempre (puede estar empezando a levantarse
        # aunque la altura aun diga tumbado)
        if que or self.postura() != TUMBADO:
            try:
                await self.salida.llamar("StopMove")
            except Exception as e:
                self.log(f"  [!] StopMove: {e}")
        self._apuntar(["parar"], self.postura(), f"parado{':' + que if que else ''}")

    # -- secuencias ----------------------------------------------------------
    def _lanzar(self, ordenes: list[str], motivo: str) -> None:
        self.que = "+".join(ordenes)
        self.tarea = asyncio.get_running_loop().create_task(self._ejecutar(ordenes, motivo))

    async def _ejecutar(self, ordenes: list[str], motivo: str) -> None:
        antes = self.postura()
        self.llamadas = []
        t0 = self.reloj()
        resultado = "ok"
        try:
            for o in ordenes:
                r = await {"levantar": self.levantar, "tumbar": self.tumbar,
                           "saludar": self.saludar, "sentar": self.sentar}[o]()
                if r != "ok" and not r.startswith("ya_"):
                    resultado = r
                    break
        except Abortar as e:
            resultado = str(e)
            # se quedo a medias al levantarse: al suelo, como en uc10
            if resultado.startswith("no_") and ordenes[0] in ("levantar", "saludar", "sentar"):
                self.log(f"  [!] {resultado}: lo tumbo por seguridad")
                try:
                    await self.tumbar(forzar=True)
                except Abortar as e2:
                    resultado += f"+tumbar:{e2}"
        except asyncio.CancelledError:
            self._apuntar(ordenes, antes, "cancelado", t0, motivo)
            raise
        except Exception as e:                       # que no se pierda en la tarea
            resultado = f"error:{type(e).__name__}:{e}"
        self._apuntar(ordenes, antes, resultado, t0, motivo)
        if resultado != "ok":
            self.log(f"  [!] {'+'.join(ordenes)}: {resultado} (queda {self.postura()})")
            await self.decir(FRASES["fallo"])
        # el tiempo de pie cuenta desde que acaba de moverse
        self.t_ultima_orden = self.reloj()

    def _apuntar(self, ordenes, antes, resultado, t0=None, motivo="orden") -> None:
        fila = {"t": round(time.time(), 3), "ordenes": "+".join(ordenes), "motivo": motivo,
                "antes": antes, "llamadas": "+".join(self.llamadas) if t0 else "",
                "resultado": resultado, "despues": self.postura(),
                "duracion_s": round(self.reloj() - t0, 2) if t0 else 0.0,
                "temp_c": self.estado.temperatura()}
        self.historial.append(fila)
        self.log(f"  [cuerpo] {fila['ordenes']}: {resultado} ({antes} -> {fila['despues']})")

    async def _llamar(self, nombre: str, requiere: set[str] | None = None) -> None:
        if requiere is not None:
            p = self.postura()
            if p not in requiere:
                raise Abortar(f"incompatible:{nombre}_con_{p}")
        codigo = await self.salida.llamar(nombre)
        self.llamadas.append(nombre)
        if codigo not in (0, None):
            raise Abortar(f"error:{nombre}_codigo_{codigo}")

    async def _dormir(self, clave: str) -> None:
        await asyncio.sleep(float(self.c[clave]))

    async def _esperar_estado(self, esperado: str, durante: float, timeout: float) -> None:
        fin = self.reloj() + timeout
        t_ok = None
        while self.reloj() < fin:
            if self.postura() == esperado:
                t_ok = t_ok or self.reloj()
                if self.reloj() - t_ok >= durante:
                    return
            else:
                t_ok = None
            await asyncio.sleep(0.05)
        raise Abortar(f"no_{esperado.lower()}")

    async def _esperar_alto(self) -> None:
        fin = self.reloj() + float(self.c["timeout_alto_s"])
        while self.reloj() < fin:
            a = self.estado.altura
            if a is not None and self.estado.frescos() and a > self.suelo:
                return
            await asyncio.sleep(0.05)
        raise Abortar("no_se_levanto")

    async def _estable(self) -> None:
        await self._esperar_estado(DE_PIE, float(self.c["estable_s"]),
                                   float(self.c["timeout_estable_s"]))

    async def levantar(self) -> str:
        p = self.postura()
        if p == DE_PIE:
            return "ya_de_pie"
        if p == SENTADO:
            await self._llamar("RiseSit", {SENTADO})
            await self._estable()
            return "ok"
        if p == TUMBADO:
            await self._llamar("StandUp", {TUMBADO})
            await self._dormir("espera_standup_s")
            await self._esperar_alto()
            await self._llamar("BalanceStand")
            await self._dormir("espera_balance_s")
            await self._estable()
            return "ok"
        return "estado_desconocido"

    async def tumbar(self, forzar: bool = False) -> str:
        """StandDown SOLO con DE_PIE confirmado (uc10: StandDown sentado no es
        seguro). Sentado (o dudoso con forzar): antes RiseSit."""
        p = self.postura()
        if p == TUMBADO:
            return "ya_tumbado"
        if p == DESCONOCIDO:
            if not forzar or not self.estado.frescos():
                return "estado_desconocido"
        if p in (SENTADO, DESCONOCIDO):
            await self._llamar("RiseSit", None if forzar else {SENTADO})
            try:
                await self._estable()
            except Abortar:
                return "no_de_pie_tras_risesit_usa_el_mando"
        await self._llamar("StopMove", {DE_PIE})
        await self._dormir("espera_stopmove_s")
        await self._llamar("StandDown", {DE_PIE})
        await self._esperar_estado(TUMBADO, 0.0, float(self.c["timeout_standdown_s"]))
        return "ok"

    async def saludar(self) -> str:
        p = self.postura()
        if p == DESCONOCIDO:
            return "estado_desconocido"
        if p != DE_PIE:
            r = await self.levantar()
            if r != "ok":
                return r
        await self._llamar("Hello", {DE_PIE})
        await self._dormir("espera_hello_s")
        # Hello baja el cuerpo: esperar a que vuelva a estar de pie
        await self._esperar_estado(DE_PIE, 0.3, float(self.c["timeout_estable_s"]))
        return "ok"

    async def sentar(self) -> str:
        p = self.postura()
        if p == SENTADO:
            return "ya_sentado"
        if p == DESCONOCIDO:
            return "estado_desconocido"
        if p == TUMBADO:
            r = await self.levantar()
            if r != "ok":
                return r
        await self._llamar("Sit", {DE_PIE})
        try:
            await self._esperar_estado(SENTADO, 0.0, float(self.c["timeout_sit_s"]))
        except Abortar:
            return "sentado_sin_confirmar"
        return "ok"

    # -- vigilante -----------------------------------------------------------
    def arrancar_vigilante(self) -> None:
        self._vigia = asyncio.get_running_loop().create_task(self._vigilar())

    async def _vigilar(self) -> None:
        posturas = set(self.cv.get("posturas", [DE_PIE, SENTADO]))
        max_s = float(self.cv["max_s"])
        previo = float(self.cv.get("aviso_previo_s", 0))
        while True:
            await asyncio.sleep(0.5)
            try:
                if self.ocupado:
                    continue
                if self.postura() not in posturas:
                    if self.postura() == TUMBADO:     # si lo levanta el mando, cuenta desde aqui
                        self.t_ultima_orden = self.reloj()
                        self.avisado_previo = False
                    continue
                quieto = self.reloj() - self.t_ultima_orden
                if self.caliente():
                    t = self.estado.temperatura()
                    self.log(f"  [vigilante] motor a {t:.0f} C (>= {self.cv['temp_tumbar_c']}): me tumbo")
                    await self._tumbar_solo("aviso_temp", "temperatura")
                elif quieto >= max_s:
                    self.log(f"  [vigilante] {quieto:.0f} s levantado sin ordenes: me tumbo")
                    await self._tumbar_solo("aviso_tiempo", "tiempo")
                elif previo > 0 and quieto >= max_s - previo and not self.avisado_previo:
                    self.avisado_previo = True
                    await self.decir(FRASES["aviso_previo"].format(s=int(round(max_s - quieto))))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log(f"  [!] vigilante: {type(e).__name__}: {e}")

    async def _tumbar_solo(self, frase: str, motivo: str) -> None:
        self.que = f"tumbar({motivo})"
        self.tarea = asyncio.get_running_loop().create_task(self._tumbar_vigilante(motivo))
        await self.decir(FRASES[frase])
        # wait (no await): si "para" cancela la tarea, no salta aqui; si se
        # cancela el vigilante (al salir), si
        await asyncio.wait({self.tarea})
        self.t_ultima_orden = self.reloj()
        self.avisado_previo = False

    async def _tumbar_vigilante(self, motivo: str) -> None:
        self.llamadas = []
        t0, antes = self.reloj(), self.postura()
        try:
            r = await self.tumbar(forzar=True)
        except Abortar as e:
            r = str(e)
        self._apuntar(["tumbar"], antes, r, t0, motivo)

    # -- cierre --------------------------------------------------------------
    async def cerrar(self, tumbar: bool = True) -> str:
        """Al salir: corta lo que haga y, si esta levantado, lo tumba (los
        motores no se quedan cargados). Devuelve la postura final."""
        if self._vigia is not None:
            self._vigia.cancel()
        if self.ocupado:
            self.tarea.cancel()
            try:
                await self.tarea
            except (asyncio.CancelledError, Exception):
                pass
        p = self.postura()
        if tumbar and p in (DE_PIE, SENTADO):
            self.log(f"  al salir esta {p.lower()}: lo tumbo")
            self.llamadas = []
            t0 = self.reloj()
            try:
                r = await asyncio.wait_for(self.tumbar(forzar=True), timeout=25)
            except (Abortar, asyncio.TimeoutError) as e:
                r = f"fallo:{e or 'timeout'}"
            self._apuntar(["tumbar"], p, r, t0, "salir")
        elif p == DESCONOCIDO:
            self.log("  [!] al salir no se sabe la postura: compruebalo (mando: L2+B)")
        return self.postura()
