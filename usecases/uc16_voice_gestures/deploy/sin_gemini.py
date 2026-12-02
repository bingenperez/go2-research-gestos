"""usecases/uc16_voice_gestures/deploy/sin_gemini.py

`mupi16.sh chat --sin-gemini`: el chat de uc16 sin NINGUNA llamada a Gemini.

Sustituye a la conversacion (uc14/ConversacionGestos) por esta, que tiene la
misma forma pero no crea ningun cliente de Gemini (ni hace falta clave):
- calentar(): no hace nada (en uc14 era una llamada de comprobacion).
- responder(): «Mupi» solo -> «¿Sí? Dime.»; cualquier otra cosa -> la frase
  fija de `sin_gemini.respuesta` en configs/mupi16.yaml.
Las ordenes exactas (levántate, siéntate, túmbate, hola Mupi, para) no pasan
por aqui: las resuelve antes el detector local, igual que con Gemini. Sin
Gemini no hay gestos dichos de otra forma ni confirmacion de gestos dudosos.
"""
from __future__ import annotations

from typing import AsyncIterator

from gestos_llm import RESPUESTA_NOMBRE
from ordenes16 import solo_nombre

RESPUESTA = "Ahora mismo solo entiendo órdenes: siéntate, levántate, túmbate o saluda."


class ConversacionLocal:
    """Misma forma que la Conversacion de uc14 (lo que usan el chat de uc15 y
    hablar_respuesta de uc14), sin Gemini."""

    proveedor = "ninguno"

    def __init__(self, cfg: dict, respuesta: str | None = None) -> None:
        self.cfg = cfg
        self.respuesta = respuesta or RESPUESTA
        self.historial: list = []
        self.cfg_busqueda: dict = {}             # hablar_respuesta mira aqui el aviso de busqueda
        self.al_buscar = None
        self.al_gesto = None                      # ChatMupi16 lo rellena; aqui no se usa
        self.gestos_turno: list[str] = []
        self.peticiones_total = 0                 # nunca sube: no hay llamadas

    def nombre(self) -> str:
        return "SIN GEMINI (solo órdenes exactas; lo demás, respuesta fija)"

    async def calentar(self) -> None:
        return None

    async def responder(self, texto: str) -> AsyncIterator[str]:
        yield RESPUESTA_NOMBRE if solo_nombre(texto) else self.respuesta
