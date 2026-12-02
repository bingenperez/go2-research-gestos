"""usecases/uc14_voice_chat/deploy/llm.py

Respuesta del LLM en streaming (texto a trozos), con historial corto.

Proveedores: Gemini (google-genai) o Claude (anthropic). La clave sale del
entorno (.env del repo, que git ignora): GEMINI_API_KEY o ANTHROPIC_API_KEY.
"""
from __future__ import annotations

import os
from typing import AsyncIterator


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


class Conversacion:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.proveedor = elegir_proveedor(cfg)
        self.sistema = str(cfg.get("sistema", "")).strip()
        self.max_tokens = int(cfg.get("max_tokens", 200))
        self.max_turnos = int(cfg.get("historial_turnos", 8))
        self.historial: list[tuple[str, str]] = []      # (usuario, robot)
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
        return f"{self.proveedor} ({self.modelo})"

    async def calentar(self) -> None:
        """Una llamada minima al arrancar: abre la conexion (el primer turno
        tardaba ~0.4 s mas) y descubre pronto una clave o modelo malos."""
        guardado = (list(self.historial), self.max_tokens)
        self.max_tokens = 5
        try:
            async for _ in self.responder("Di solo: hola"):
                pass
        finally:
            self.historial, self.max_tokens = guardado

    async def responder(self, texto: str) -> AsyncIterator[str]:
        """Trozos de la respuesta segun llegan. Al acabar, guarda el turno."""
        respuesta = []
        gen = self._gemini(texto) if self.proveedor == "gemini" else self._anthropic(texto)
        async for trozo in gen:
            respuesta.append(trozo)
            yield trozo
        self.historial.append((texto, "".join(respuesta)))
        self.historial = self.historial[-self.max_turnos:]

    async def _gemini(self, texto: str) -> AsyncIterator[str]:
        from google.genai import types
        contenidos = []
        for u, r in self.historial:
            contenidos.append(types.Content(role="user", parts=[types.Part(text=u)]))
            contenidos.append(types.Content(role="model", parts=[types.Part(text=r)]))
        contenidos.append(types.Content(role="user", parts=[types.Part(text=texto)]))
        extra = {}
        pensar = self.cfg.get("pensar_gemini")
        if pensar is not None:
            # Gemini 3.x: thinking_level (minimal = menos latencia hasta la
            # primera palabra). Un numero se manda como thinking_budget (2.5).
            if isinstance(pensar, (int, float)) and not isinstance(pensar, bool):
                extra["thinking_config"] = types.ThinkingConfig(thinking_budget=int(pensar))
            else:
                extra["thinking_config"] = types.ThinkingConfig(thinking_level=str(pensar).upper())
        conf = types.GenerateContentConfig(system_instruction=self.sistema or None,
                                           max_output_tokens=self.max_tokens, **extra)
        stream = await self._cliente.aio.models.generate_content_stream(
            model=self.modelo, contents=contenidos, config=conf)
        async for r in stream:
            if r.text:
                yield r.text

    async def _anthropic(self, texto: str) -> AsyncIterator[str]:
        mensajes = []
        for u, r in self.historial:
            mensajes += [{"role": "user", "content": u}, {"role": "assistant", "content": r}]
        mensajes.append({"role": "user", "content": texto})
        async with self._cliente.messages.stream(model=self.modelo, max_tokens=self.max_tokens,
                                                 system=self.sistema, messages=mensajes) as s:
            async for t in s.text_stream:
                yield t
