"""usecases/uc16_voice_gestures/deploy/gestos_llm.py

Gemini decide los gestos cuando no hay orden exacta.

uc15 detecta en local las ordenes exactas ("siéntate", "para"...). Lo que no
encaja ("¿te puedes echar?", "ponte cómodo", "quiero que te sientes") va a
Gemini, que ahora tiene, ademas de la busqueda de uc14, una herramienta:

    hacer_gesto(gestos=[sentarse | levantarse | tumbarse | saludar | pararse])

y la usa solo si la peticion va dirigida a el. El gesto se lanza EN CUANTO
llega la llamada (sin esperar al resto del stream); el resultado ("Vale, me
siento", "Ya estoy sentado", "Espera, que estoy en ello"...) vuelve a Gemini,
que lo confirma con sus palabras y contesta lo demas ("y cuéntame un chiste").

Si en la frase ya hay una orden exacta (la ha hecho uc15 en local), la
herramienta sigue declarada pero no mueve nada: contesta "tu cuerpo ya lo
esta haciendo". (Sin declararla, Gemini escribia la llamada como TEXTO,
«<tool_call>hacer_gesto(...)», y piper la habria leido; bateria 2026-12-02.)
Por si acaso, la respuesta pasa por un filtro que quita esos restos.

Hereda la Conversacion de uc14 sin modificarla; solo cambia _gemini (varias
herramientas y hasta 3 vueltas) y _conf_gemini (que herramientas declarar).
Solo Gemini: con Claude (proveedor anthropic) no hay gestos por LLM, solo
los exactos de uc15.

Cuota (nivel gratuito: 15 peticiones/min y 500/dia en 3.5 Flash Lite):
- freno propio: como mucho `limite.peticiones_minuto` llamadas a Gemini por
  minuto; si toca esperar, dice «Dame un momento.»
- 429 por minuto, y 503/500/502/504 (Gemini saturado, "high demand"): NO
  reintenta enseguida (uc14 lo hace 2 veces y cada intento gasta otra
  peticion): dice «Dame un momento.», espera (lo que pida Google, o
  `espera_saturado_s` en los 5xx, con tope) y reintenta. 429 de cuota diaria:
  lo dice y no reintenta.
- un reintento no repite el gesto si el cuerpo ya se movio en ese turno.

Tras la prueba en el robot (2026-12-02):
- Historial con los gestos DE VERDAD: cada turno guarda las llamadas a las
  herramientas y sus resultados, no solo el texto. Con solo texto («Ya estoy
  sentado...»), Gemini acababa «haciendo» gestos de palabra, sin la
  herramienta («¿te puedes echar?» -> «claro, me pongo cómodo», sin moverse).
- proponer_gesto: para frases cortas que parecen una orden mal transcrita
  («¡Tumba Tengo!»). No mueve: el robot pregunta «¿Quieres que me tumbe?»
  (sin segunda vuelta a Gemini) y la respuesta se resuelve en local
  (ordenes16.CONFIRMACION): «sí» la hace, «no» no.
- Solo el nombre («Mupi») -> «¿Sí? Dime.» en local, sin Gemini.
"""
from __future__ import annotations

import asyncio
import collections
import re
import time
from typing import AsyncIterator, Awaitable, Callable

import llm as uc14_llm                        # uc14, sin modificar
from ordenes16 import (CONFIRMACION, NO_HAGO, interpretar,  # uc15 + vocativo + confirmacion
                       solo_nombre)

GESTO_A_ORDEN = {"sentarse": "sentar", "levantarse": "levantar", "tumbarse": "tumbar",
                 "saludar": "saludar", "pararse": "parar"}

FUNCION_GESTO = {
    "name": "hacer_gesto",
    "description": (
        "Mueve tu cuerpo de perro robot (tú eres Mupi). Úsala SOLO cuando la persona te pide "
        "A TI, de cualquier forma, que adoptes una postura o hagas un gesto: sentarte; "
        "levantarte o ponerte de pie; tumbarte, echarte o acostarte (también «descansa», "
        "«ponte cómodo»); saludar con la pata (también saludar a alguien, decirle hola a "
        "alguien con un gesto); o pararte. Vale aunque sea una pregunta educada («¿te puedes "
        "sentar?») o un deseo («quiero que te tumbes»). NO la uses si solo se habla de esas "
        "acciones: lo que hace o hizo la persona u otros («ayer me tumbé»), preguntas sobre si "
        "sabes hacerlo o cómo se dice, hipótesis («si te digo que te sientes...»), ni si la "
        "petición es para otra persona. No puedes andar, girar ni desplazarte: para eso no la uses."),
    "parameters_json_schema": {
        "type": "object",
        "properties": {"gestos": {
            "type": "array",
            "items": {"type": "string", "enum": list(GESTO_A_ORDEN)},
            "description": "Gestos pedidos, en el orden en que hay que hacerlos (normalmente uno)."}},
        "required": ["gestos"],
    },
}

FUNCION_PROPONER = {
    "name": "proponer_gesto",
    "description": (
        "No mueve el cuerpo: pregunta a la persona si quiere que hagas un gesto, y solo se hará "
        "si contesta que sí. Úsala EN LUGAR de hacer_gesto cuando la frase es corta y parece una "
        "orden de gesto mal transcrita por el reconocedor de voz, pero no está claro (por ejemplo "
        "«tumba tengo» o «tú maldita» pueden ser «túmbate»; «sienta te», «siéntate»). No la uses si "
        "la petición está clara (entonces hacer_gesto) ni si la frase no tiene que ver con un gesto."),
    "parameters_json_schema": {
        "type": "object",
        "properties": {"gesto": {"type": "string", "enum": ["sentarse", "levantarse", "tumbarse", "saludar"],
                                 "description": "El gesto que crees que te han pedido."}},
        "required": ["gesto"],
    },
}
RESPUESTA_NOMBRE = "¿Sí? Dime."

NOTA_GESTO = ("Esto es lo que ha hecho tu cuerpo. Confírmalo con muy pocas palabras, sin repetir "
              "literalmente la frase, y contesta a lo demás que te hayan pedido. Si no se ha podido, "
              "explícalo con sencillez.")
NOTA_YA_HECHO = ("Tu cuerpo ya está haciendo la orden de esta frase. No la repitas ni la "
                 "confirmes otra vez: contesta solo a lo demás. Si no hay nada más, di algo muy breve.")
MAX_VUELTAS = 3
# Restos de llamadas escritas como texto: no deben leerse en voz alta.
RESTOS_LLAMADA = re.compile(r"<tool_call>.*?(</tool_call>|$)|\*?\b(hacer_gesto|buscar_en_internet)\s*\([^)]*\)?\*?",
                            re.S)


def limpiar_restos(texto: str) -> str:
    return RESTOS_LLAMADA.sub("", texto)


# Se avisa («Dame un momento») y se espera: cuota por minuto y Gemini saturado.
ESPERAR = {429, 500, 502, 503, 504}


def codigo_error(e: Exception):
    return getattr(e, "code", None) or getattr(e, "status_code", None)


def es_cuota_diaria(e: Exception) -> bool:
    return bool(re.search(r"per\s*day|PerDay", str(e), re.I))


def espera_pedida(e: Exception) -> float | None:
    """Segundos que pide Google en el 429 («retry in 12.3s» / retryDelay '12s')."""
    m = re.search(r"retry in ([0-9.]+)\s*s|retryDelay['\"]?\s*[:=]\s*['\"]?([0-9.]+)s", str(e), re.I)
    if not m:
        return None
    return float(m.group(1) or m.group(2))


class ConversacionGestos(uc14_llm.Conversacion):
    """Conversacion de uc14 + herramienta hacer_gesto.

    `al_gesto(ordenes) -> str` lo pone quien llama (el chat): mueve el cuerpo
    y devuelve la frase de resultado. Sin al_gesto, la herramienta no se
    declara (Gemini no puede mover nada)."""

    def __init__(self, cfg: dict) -> None:
        super().__init__(cfg)
        self.al_gesto: Callable[[list[str]], Awaitable[str]] | None = None
        self.gestos_turno: list[str] = []        # lo que pidio Gemini en el ultimo turno
        self._gestos_ahora = False
        self._ya_hecho = False
        self._hechos: set = set()                 # herramientas usadas en el turno (entre reintentos)
        # Historial para Gemini con las llamadas a herramientas: un turno =
        # lista de Content (usuario, modelo con function_call, respuestas, modelo).
        self.historial_gemini: list[list] = []
        self._turno: list = []
        self._pregunta: str | None = None
        lim = dict(cfg.get("limite") or {})
        self.rpm = int(lim.get("peticiones_minuto", 12))
        self.ventana_s = 60.0
        self.espera_max_s = float(lim.get("espera_max_s", 20))
        self.espera_defecto_s = float(lim.get("espera_defecto_s", 10))
        self.espera_saturado_s = float(lim.get("espera_saturado_s", 5))
        self.reintentos_429 = int(lim.get("reintentos_429", 2))
        self.aviso_espera = str(lim.get("aviso", "Dame un momento."))
        self.aviso_diario = str(lim.get("aviso_diario", "Hoy ya he hablado demasiado con internet."))
        self._llamadas: collections.deque = collections.deque()
        self._avisado = False
        self.peticiones_total = 0                 # llamadas a Gemini de este proceso
        # Tope de la sesion (None = sin tope). Al llegar, no se llama mas: se
        # dice aviso_tope y siguen funcionando las ordenes exactas (locales).
        tope = lim.get("max_peticiones_sesion")
        self.max_peticiones = None if tope is None else int(tope)
        self.aviso_tope = str(lim.get("aviso_tope", self.aviso_diario))

    def nombre(self) -> str:
        return super().nombre() + (", gestos por function calling" if self.proveedor == "gemini" else "")

    async def responder(self, texto: str) -> AsyncIterator[str]:
        """Como el de uc14 (historial, reintentos de 503), con la cuota bien
        llevada: ante un 429 avisa y espera en vez de fallar el turno."""
        # Con orden exacta en la frase (ya hecha en local), la herramienta no mueve nada.
        self.gestos_turno = []
        self._gestos_ahora = self.al_gesto is not None
        self._ya_hecho = bool(interpretar(texto).ordenes)
        self._hechos = set()
        self._avisado = False
        respuesta: list[str] = []                 # sin los avisos: es lo que va al historial
        # Sin Gemini: solo el nombre, o «no» a un gesto propuesto.
        if solo_nombre(texto):
            yield RESPUESTA_NOMBRE
            return
        if CONFIRMACION.resolver(texto) == "no":
            print("       [gesto propuesto: NO]", flush=True)
            yield NO_HAGO
            return
        if self.max_peticiones is not None and self.peticiones_total >= self.max_peticiones:
            print(f"       (LLM: tope de la sesion, {self.max_peticiones} peticiones: no llamo)", flush=True)
            yield self.aviso_tope
            return
        rapidos = int(self.cfg.get("reintentos", 2))
        lentos = 0
        while True:
            self.ultima_busqueda = None
            gen = self._gemini(texto) if self.proveedor == "gemini" else self._anthropic(texto)
            try:
                async for t in gen:
                    t = limpiar_restos(t)
                    if not t:
                        continue
                    if t != self._aviso_texto():
                        respuesta.append(t)
                    yield t
                break
            except Exception as e:
                cod = codigo_error(e)
                if respuesta:                     # ya ha dicho algo: no se repite
                    raise
                if cod == 429 and es_cuota_diaria(e):
                    print("       (LLM: cuota DIARIA agotada)", flush=True)
                    yield self.aviso_diario
                    respuesta.append(self.aviso_diario)
                    break
                if cod in ESPERAR and lentos < self.reintentos_429:
                    lentos += 1
                    defecto = self.espera_defecto_s if cod == 429 else self.espera_saturado_s
                    espera = min(espera_pedida(e) or defecto, self.espera_max_s)
                    print(f"       (LLM: {cod}, espero {espera:.0f} s y reintento {lentos})", flush=True)
                    if not self._avisado:
                        self._avisado = True
                        yield self._aviso_texto()
                    await asyncio.sleep(espera)
                    continue
                if cod not in ESPERAR and rapidos > 0 and uc14_llm._reintentable(e):
                    rapidos -= 1
                    print(f"       (LLM: {type(e).__name__} {cod or ''}, reintento)", flush=True)
                    await asyncio.sleep(0.6)
                    continue
                raise
        self.historial.append((texto, "".join(respuesta)))
        self.historial = self.historial[-self.max_turnos:]
        if self._turno:
            self.historial_gemini.append(self._turno)
            self.historial_gemini = self.historial_gemini[-self.max_turnos:]

    def _aviso_texto(self) -> str:
        return self.aviso_espera + " "

    async def _turno_de_llamar(self) -> AsyncIterator[str]:
        """Freno propio: no pasar de self.rpm llamadas por ventana. Si hay que
        esperar mas de un momento, dice el aviso (una vez por turno)."""
        ahora = time.monotonic()
        while self._llamadas and ahora - self._llamadas[0] > self.ventana_s:
            self._llamadas.popleft()
        if len(self._llamadas) >= self.rpm:
            espera = self.ventana_s - (ahora - self._llamadas[0]) + 0.2
            print(f"       (LLM: {self.rpm} peticiones en {self.ventana_s:.0f} s, espero {espera:.0f} s)",
                  flush=True)
            if espera > 1.5 and not self._avisado:
                self._avisado = True
                yield self._aviso_texto()
            await asyncio.sleep(espera)
        self._llamadas.append(time.monotonic())
        self.peticiones_total += 1

    def _conf_gemini(self, con_herramienta: bool, prohibir: bool = False):
        from google.genai import types
        conf = super()._conf_gemini(False)               # pensar, sistema, max_tokens
        decl = []
        if self.busqueda:
            decl.append(types.FunctionDeclaration(**uc14_llm.FUNCION_BUSCAR))
        if self._gestos_ahora:
            decl.append(types.FunctionDeclaration(**FUNCION_GESTO))
            decl.append(types.FunctionDeclaration(**FUNCION_PROPONER))
        if decl and con_herramienta:
            conf.tools = [types.Tool(function_declarations=decl)]
            conf.automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)
            if prohibir:
                conf.tool_config = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.NONE))
        return conf

    async def _ejecutar(self, llamada, texto: str, hechos: set) -> dict:
        args = dict(llamada.args or {})
        if llamada.name == "hacer_gesto":
            if "hacer_gesto" in hechos:
                return {"resultado": "Ya has movido el cuerpo en este turno; no hagas nada más."}
            hechos.add("hacer_gesto")
            gestos = [g for g in (args.get("gestos") or []) if g in GESTO_A_ORDEN]
            ordenes = [GESTO_A_ORDEN[g] for g in gestos]
            if self._ya_hecho:
                return {"resultado": "Ya lo está haciendo tu cuerpo.", "nota": NOTA_YA_HECHO}
            if not ordenes or self.al_gesto is None or not self._gestos_ahora:
                return {"resultado": "No se ha hecho ningún gesto."}
            self.gestos_turno = ordenes
            print(f"       [gesto pedido por el LLM: {'+'.join(ordenes)}]", flush=True)
            frase = await self.al_gesto(ordenes)
            return {"resultado": frase or "Hecho.", "nota": NOTA_GESTO}
        if llamada.name == "proponer_gesto":
            orden = GESTO_A_ORDEN.get(str(args.get("gesto")))
            if self._ya_hecho or "hacer_gesto" in hechos or orden in (None, "parar") or "proponer" in hechos:
                return {"resultado": "No hace falta preguntar nada."}
            hechos.add("proponer")
            self._pregunta = CONFIRMACION.proponer(orden)
            print(f"       [gesto propuesto por el LLM: {orden}? -> pregunto]", flush=True)
            return {"resultado": f"Has preguntado: «{self._pregunta}». Se hará solo si contesta que sí."}
        if llamada.name == "buscar_en_internet":
            if "buscar" in hechos:
                return {"resultados": "Ya has buscado en este turno. Contesta con lo que tengas."}
            hechos.add("buscar")
            consulta = str(args.get("consulta") or texto)
            self.ultima_busqueda = consulta
            if self.al_buscar is not None:
                r = self.al_buscar(consulta)
                if asyncio.iscoroutine(r):
                    await r
            t1 = time.monotonic()
            res = await asyncio.get_running_loop().run_in_executor(
                None, uc14_llm.buscar_ddg, consulta, self.cfg_busqueda)
            self.tiempos["buscar_s"] = time.monotonic() - t1
            return {"resultados": res, "nota": "Resultados de internet de hoy. Úsalos para "
                                               "responder; si no bastan, dilo."}
        return {"resultado": f"No existe la herramienta {llamada.name}."}

    def _apuntar_confirmaciones(self) -> None:
        """Las respuestas «sí»/«no» a un gesto propuesto se resolvieron en
        local: al historial, para que Gemini sepa como acabo."""
        from google.genai import types
        for texto, decision, orden in CONFIRMACION.sacar_resueltos():
            r = NO_HAGO if decision == "no" else f"Vale. (Hecho con hacer_gesto: {orden}.)"
            self.historial_gemini.append([types.Content(role="user", parts=[types.Part(text=texto)]),
                                          types.Content(role="model", parts=[types.Part(text=r)])])

    async def _gemini(self, texto: str) -> AsyncIterator[str]:
        """Como el de uc14, pero con varias herramientas, hasta MAX_VUELTAS
        vueltas (gesto y busqueda en el mismo turno; la ultima sin
        herramientas) y el historial con las llamadas de verdad."""
        from google.genai import types
        self._apuntar_confirmaciones()
        previos = [c for turno in self.historial_gemini for c in turno]
        turno = [types.Content(role="user", parts=[types.Part(text=texto)])]
        self._turno = []                          # se guarda solo si el turno acaba bien
        self._pregunta = None
        hay_herramientas = self.busqueda or self._gestos_ahora
        hechos = self._hechos                     # del turno: un reintento no repite el gesto
        self.tiempos = {}
        t0 = time.monotonic()
        algo = False
        for vuelta in range(MAX_VUELTAS):
            ultima = vuelta == MAX_VUELTAS - 1
            conf = self._conf_gemini(hay_herramientas, prohibir=ultima)
            async for aviso in self._turno_de_llamar():
                yield aviso
            stream = await self._cliente.aio.models.generate_content_stream(
                model=self.modelo, contents=previos + turno, config=conf)
            partes_modelo, respuestas = [], []
            async for r in stream:
                cand = r.candidates[0] if r.candidates else None
                for p in (cand.content.parts if cand and cand.content and cand.content.parts else []):
                    partes_modelo.append(p)        # con su thought_signature: se devuelven tal cual
                    if p.function_call:
                        # el gesto se lanza ya, sin esperar al resto del stream
                        self.tiempos.setdefault("llamada_s", time.monotonic() - t0)
                        respuestas.append((p.function_call.name,
                                           await self._ejecutar(p.function_call, texto, hechos)))
                    elif p.text and not p.thought:
                        if not algo:
                            self.tiempos["texto_s"] = time.monotonic() - t0
                        algo = True
                        yield p.text
            if partes_modelo:
                turno.append(types.Content(role="model", parts=partes_modelo))
            if not respuestas:
                break
            turno.append(types.Content(role="user", parts=[
                types.Part.from_function_response(name=n, response=resp) for n, resp in respuestas]))
            if self._pregunta:
                # gesto dudoso: se pregunta en local, sin otra vuelta a Gemini
                turno.append(types.Content(role="model", parts=[types.Part(text=self._pregunta)]))
                algo = True
                yield self._pregunta
                break
        if not algo:
            fin = "Hecho." if self.gestos_turno else "No he podido encontrarlo, lo siento."
            turno.append(types.Content(role="model", parts=[types.Part(text=fin)]))
            yield fin
        self._turno = turno
