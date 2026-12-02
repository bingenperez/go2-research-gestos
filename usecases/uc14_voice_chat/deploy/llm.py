"""usecases/uc14_voice_chat/deploy/llm.py

Respuesta del LLM en streaming (texto a trozos), con historial corto.

Proveedores: Gemini (google-genai) o Claude (anthropic). La clave sale del
entorno (.env del repo, que git ignora): GEMINI_API_KEY o ANTHROPIC_API_KEY.

Busqueda en internet (solo Gemini): el grounding de Google Search NO esta en
la capa gratuita de la API (429 con nuestra clave, 2026-12-02). En su lugar,
Gemini tiene una funcion `buscar_en_internet` (function calling, gratis) y
decide el cuando la pregunta lo necesita; la busqueda la hace DuckDuckGo
(libreria ddgs, sin clave, no oficial) y los resultados vuelven al modelo.
Las preguntas que no necesitan buscar van igual que sin herramienta.
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import date
from typing import AsyncIterator, Callable

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]

FUNCION_BUSCAR = {
    "name": "buscar_en_internet",
    "description": (
        "Busca en internet información actual. Úsala SOLO si la respuesta depende de "
        "hechos recientes o que cambian (noticias, política actual, resultados deportivos, "
        "precios, el tiempo, quién ocupa hoy un cargo, eventos de los últimos dos años) o "
        "si te piden expresamente que lo busques. No la uses para saludos, conversación, "
        "opiniones ni conocimiento general que no cambia."),
    "parameters_json_schema": {
        "type": "object",
        "properties": {"consulta": {"type": "string",
                                    "description": "Consulta breve para el buscador, en español, "
                                                   "escrita para un buscador: números, fechas y años EN CIFRAS "
                                                   "(«precio bitcoin 2 diciembre 2026», nunca «dos mil veintiséis»)"}},
        "required": ["consulta"],
    },
}


def elegir_proveedor(cfg: dict) -> str:
    p = str(cfg.get("proveedor", "auto")).lower()
    if p != "auto":
        return p
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    raise RuntimeError("No hay clave de LLM: pon GEMINI_API_KEY o ANTHROPIC_API_KEY en .env "
                       "(mira usecases/uc14_voice_chat/README.md)")


def _reintentable(e: Exception) -> bool:
    """Errores pasajeros: 429/500/503/504 o de red."""
    codigo = getattr(e, "code", None) or getattr(e, "status_code", None)
    if codigo in (429, 500, 502, 503, 504, 529):
        return True
    return type(e).__name__ in ("ClientConnectorError", "ServerDisconnectedError", "TimeoutError",
                                "APIConnectionError", "APITimeoutError", "ReadTimeout")


def fecha_hoy(d: date | None = None) -> str:
    d = d or date.today()
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]} de {d.year}"


def _una_busqueda(tipo: str, motor: str, consulta: str, cfg: dict) -> list[dict]:
    from ddgs import DDGS
    ddgs = DDGS(timeout=int(cfg.get("timeout_s", 3)))
    f = ddgs.news if tipo == "news" else ddgs.text
    return f(consulta, region=str(cfg.get("region", "es-es")),
             max_results=int(cfg.get("max_resultados", 4)), backend=motor)


def buscar_ddg(consulta: str, cfg: dict) -> str:
    """Resultados como texto para el modelo (o un aviso de que no hay).

    ddgs no es oficial y cada motor falla segun la consulta (probado el
    2026-12-02: el texto de duckduckgo no devolvia nada, sus noticias si;
    yahoo y google a ratos). Se lanzan todos a la vez y se junta lo que
    llegue antes de `espera_s`."""
    from concurrent.futures import ThreadPoolExecutor, wait
    fuentes = cfg.get("fuentes") or [["news", "duckduckgo"], ["text", "yahoo"], ["text", "brave"]]
    ex = ThreadPoolExecutor(max_workers=len(fuentes))
    futuros = [ex.submit(_una_busqueda, t, m, consulta, cfg) for t, m in fuentes]
    hechos, _ = wait(futuros, timeout=float(cfg.get("espera_s", 2.5)))
    ex.shutdown(wait=False, cancel_futures=True)
    lineas, vistos = [], set()
    for fu in futuros:                       # en el orden de `fuentes`: noticias primero
        if fu not in hechos or fu.exception() is not None:
            continue
        for r in fu.result():
            titulo = str(r.get("title", "")).strip()
            if not titulo or titulo in vistos:
                continue
            vistos.add(titulo)
            fecha = str(r.get("date", ""))[:10]
            cuerpo = str(r.get("body", "")).strip()[:300]
            lineas.append(f"- {'(' + fecha + ') ' if fecha else ''}{titulo}: {cuerpo}")
    if not lineas:
        return ("La búsqueda no ha devuelto resultados. Di que no has podido comprobarlo y "
                "responde con lo que sepas, indicando hasta cuándo llega tu información.")
    return "\n".join(lineas[:int(cfg.get("max_total", 8))])


class Conversacion:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.proveedor = elegir_proveedor(cfg)
        self.sistema = str(cfg.get("sistema", "")).strip()
        self.max_tokens = int(cfg.get("max_tokens", 200))
        self.max_turnos = int(cfg.get("historial_turnos", 8))
        self.cfg_busqueda = dict(cfg.get("busqueda") or {})
        self.busqueda = bool(self.cfg_busqueda.get("activa", False)) and self.proveedor == "gemini"
        self.historial: list[tuple[str, str]] = []      # (usuario, robot)
        # Lo rellena quien llama: se avisa al empezar una busqueda (p.ej. "un momento").
        self.al_buscar: Callable[[str], object] | None = None
        self.ultima_busqueda: str | None = None
        if self.proveedor == "gemini":
            from google import genai
            self.modelo = str(cfg.get("modelo_gemini", "gemini-3.5-flash-lite"))
            self._cliente = genai.Client()
        elif self.proveedor == "anthropic":
            import anthropic
            self.modelo = str(cfg.get("modelo_anthropic", "claude-haiku-5-5"))
            self._cliente = anthropic.AsyncAnthropic()
        else:
            raise RuntimeError(f"proveedor de LLM desconocido: {self.proveedor}")

    def nombre(self) -> str:
        extra = ", busca en DuckDuckGo si hace falta" if self.busqueda else ""
        return f"{self.proveedor} ({self.modelo}{extra})"

    def _sistema(self) -> str:
        return f"{self.sistema}\n\nHoy es {fecha_hoy()}."

    async def calentar(self) -> None:
        """Una llamada minima al arrancar: abre la conexion y descubre pronto
        una clave o modelo malos. No busca ni queda en el historial."""
        guardado = (list(self.historial), self.max_tokens, self.busqueda)
        self.max_tokens, self.busqueda = 5, False
        try:
            async for _ in self.responder("Di solo: hola"):
                pass
        finally:
            self.historial, self.max_tokens, self.busqueda = guardado

    async def responder(self, texto: str) -> AsyncIterator[str]:
        """Trozos de la respuesta segun llegan. Al acabar, guarda el turno.

        Si el proveedor falla ANTES de dar nada (p.ej. 503 "high demand" de
        Gemini, visto el 2026-12-02), se reintenta `reintentos` veces."""
        respuesta = []
        intentos = int(self.cfg.get("reintentos", 2)) + 1
        for intento in range(intentos):
            self.ultima_busqueda = None
            gen = self._gemini(texto) if self.proveedor == "gemini" else self._anthropic(texto)
            try:
                async for trozo in gen:
                    respuesta.append(trozo)
                    yield trozo
                break
            except Exception as e:
                if respuesta or intento == intentos - 1 or not _reintentable(e):
                    raise
                print(f"       (LLM: {type(e).__name__} {getattr(e, 'code', '')}, reintento {intento + 1})",
                      flush=True)
                await asyncio.sleep(0.6 * (intento + 1))
        self.historial.append((texto, "".join(respuesta)))
        self.historial = self.historial[-self.max_turnos:]

    # ------------------------------------------------------------------
    def _conf_gemini(self, con_herramienta: bool, prohibir: bool = False):
        from google.genai import types
        extra = {}
        pensar = self.cfg.get("pensar_gemini")
        if pensar is not None:
            # Gemini 3.x: thinking_level (minimal = menos latencia hasta la
            # primera palabra). Un numero se manda como thinking_budget (2.5).
            if isinstance(pensar, (int, float)) and not isinstance(pensar, bool):
                extra["thinking_config"] = types.ThinkingConfig(thinking_budget=int(pensar))
            else:
                extra["thinking_config"] = types.ThinkingConfig(thinking_level=str(pensar).upper())
        if con_herramienta:
            extra["tools"] = [types.Tool(function_declarations=[types.FunctionDeclaration(**FUNCION_BUSCAR)])]
            extra["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
            if prohibir:
                # 2a vuelta: la herramienta sigue declarada (el historial tiene la
                # llamada) pero NO se puede usar. Sin esto, a veces pedia otra
                # busqueda en vez de contestar y la respuesta salia vacia.
                extra["tool_config"] = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.NONE))
        return types.GenerateContentConfig(system_instruction=self._sistema(),
                                           max_output_tokens=self.max_tokens, **extra)

    async def _gemini(self, texto: str) -> AsyncIterator[str]:
        from google.genai import types
        contenidos = []
        for u, r in self.historial:
            contenidos.append(types.Content(role="user", parts=[types.Part(text=u)]))
            contenidos.append(types.Content(role="model", parts=[types.Part(text=r)]))
        contenidos.append(types.Content(role="user", parts=[types.Part(text=texto)]))

        llamada = None
        partes_modelo = []
        t0 = time.monotonic()
        self.tiempos = {}
        stream = await self._cliente.aio.models.generate_content_stream(
            model=self.modelo, contents=contenidos, config=self._conf_gemini(self.busqueda))
        async for r in stream:
            cand = r.candidates[0] if r.candidates else None
            for p in (cand.content.parts if cand and cand.content and cand.content.parts else []):
                partes_modelo.append(p)        # con su thought_signature: hay que devolverlas tal cual
                if p.function_call and llamada is None:
                    llamada = p.function_call
                elif p.text and not p.thought and llamada is None:
                    yield p.text
        if llamada is None:
            return

        consulta = str((llamada.args or {}).get("consulta") or texto)
        self.ultima_busqueda = consulta
        self.tiempos["decidir_s"] = time.monotonic() - t0
        if self.al_buscar is not None:
            r = self.al_buscar(consulta)
            if asyncio.iscoroutine(r):
                await r
        t1 = time.monotonic()
        resultado = await asyncio.get_running_loop().run_in_executor(
            None, buscar_ddg, consulta, self.cfg_busqueda)
        self.tiempos["buscar_s"] = time.monotonic() - t1
        self.tiempos["resultados"] = 0 if resultado.startswith("La búsqueda no") else resultado.count("\n- ") + 1
        t2 = time.monotonic()
        contenidos.append(types.Content(role="model", parts=partes_modelo))
        contenidos.append(types.Content(role="user", parts=[types.Part.from_function_response(
            name=llamada.name, response={"resultados": resultado,
                                         "nota": "Resultados de internet de hoy. Úsalos para responder; "
                                                 "si no bastan, dilo."})]))
        # Segunda vuelta: una busqueda por turno como mucho.
        stream = await self._cliente.aio.models.generate_content_stream(
            model=self.modelo, contents=contenidos, config=self._conf_gemini(True, prohibir=True))
        algo = False
        async for r in stream:
            cand = r.candidates[0] if r.candidates else None
            for p in (cand.content.parts if cand and cand.content and cand.content.parts else []):
                if p.text and not p.thought:
                    if not algo:
                        self.tiempos["responder_s"] = time.monotonic() - t2
                    algo = True
                    yield p.text
        if not algo:
            yield "No he podido encontrarlo, lo siento."

    async def _anthropic(self, texto: str) -> AsyncIterator[str]:
        mensajes = []
        for u, r in self.historial:
            mensajes += [{"role": "user", "content": u}, {"role": "assistant", "content": r}]
        mensajes.append({"role": "user", "content": texto})
        async with self._cliente.messages.stream(model=self.modelo, max_tokens=self.max_tokens,
                                                 system=self._sistema(), messages=mensajes) as s:
            async for t in s.text_stream:
                yield t
