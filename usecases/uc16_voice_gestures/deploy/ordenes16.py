"""usecases/uc16_voice_gestures/deploy/ordenes16.py

El detector local de uc15 (sin modificarlo) con un cambio: si la orden va
dirigida a OTRA persona por su nombre ("Ander, siéntate tú aquí", "Túmbate
en la hamaca, Laura"), no se toma como orden exacta y la frase va a Gemini,
que decide con el contexto. Si se equivoca (toma por nombre algo que no lo
es), no pasa nada grave: la frase va a Gemini, que tambien la entiende.

Batería del 2026-12-02: «Ander, siéntate tú aquí» sentaba al robot en uc15.

Ademas (prueba en el robot del 2026-12-02):
- Solo el nombre («Mupi», o «¡Mupi! ¡Mupi!»: Whisper lo escribe cuando el
  audio no se entiende, por la pista) -> se contesta en local «¿Sí? Dime.»,
  sin gastar Gemini (lo hace ConversacionGestos con `solo_nombre`).
- Confirmacion de gestos dudosos: si Gemini cree que una frase corta es una
  orden mal transcrita («¡Tumba Tengo!» ≈ «¡Túmbate!»), pide confirmacion
  (herramienta proponer_gesto) y la respuesta se resuelve AQUI, en local:
  «sí» -> se hace la orden; «no» -> no se hace; otra cosa -> se olvida.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from ordenes import es_nombre, normalizar, interpretar as interpretar_uc15  # uc15

# Palabras con mayuscula al principio o al final que NO son el nombre de otra persona.
NO_PERSONA = {"venga", "vale", "oye", "hola", "bueno", "mira", "porfa", "perro", "perrito", "chico",
              "guapo", "bonito", "amigo", "colega", "anda", "ya", "eh", "ey", "hey", "va", "ahora",
              "si", "sí", "no", "por", "favor", "gracias", "robot", "porfavor", "vamos", "tú", "tu",
              "ahi", "ahí", "aqui", "aquí"}
_PALABRA = r"([A-ZÁÉÍÓÚÑ][a-záéíóúñü]+)"
VOCATIVO_INICIO = re.compile(r"^\W*" + _PALABRA + r"\s*[,:]")
VOCATIVO_FINAL = re.compile(r",\s*" + _PALABRA + r"\W*$")


def vocativo_ajeno(texto: str) -> str | None:
    """Nombre de otra persona a la que se habla ("Ander, ..." / "..., Laura"), o None."""
    for patron in (VOCATIVO_INICIO, VOCATIVO_FINAL):
        m = patron.search(texto.strip())
        if m:
            nombre = m.group(1)
            if nombre.lower() in NO_PERSONA or es_nombre(nombre):
                continue
            if interpretar_uc15(nombre).ordenes or normalizar(nombre) in ("saluda", "levanta"):
                continue                         # "Siéntate, Mupi": es la orden, no un nombre
            return nombre
    return None


AFIRMA = {"si", "vale", "venga", "claro", "dale", "ok", "okay", "hazlo", "adelante", "eso", "exacto",
          "porfa", "por", "favor", "va", "bueno", "perfecto", "sip", "vamos"}
NIEGA = {"no", "nada", "dejalo", "deja", "tranquilo", "olvidalo", "mejor"}
RELLENO_CONF = {"que", "si", "por", "favor", "mupi", "ya", "anda", "pues", "hombre", "eh"}
PREGUNTAS = {"sentar": "¿Quieres que me siente?", "tumbar": "¿Quieres que me tumbe?",
             "levantar": "¿Quieres que me levante?", "saludar": "¿Quieres que salude?"}
NO_HAGO = "Vale, me quedo como estoy."


@dataclass
class Pendiente:
    orden: str
    hasta: float


class Confirmacion:
    """Un gesto propuesto que espera «sí» o «no». Uno a la vez, caduca."""

    def __init__(self, caduca_s: float = 20.0, reloj=time.monotonic) -> None:
        self.caduca_s = caduca_s
        self.reloj = reloj
        self.pendiente: Pendiente | None = None
        self._ultimo: tuple[str, str | None] | None = None   # (texto, decision) ya resuelto
        self.orden_resuelta: str | None = None
        self._resueltos: list[tuple[str, str, str]] = []     # (texto, si/no, orden) para el historial

    def proponer(self, orden: str) -> str:
        self.pendiente = Pendiente(orden, self.reloj() + self.caduca_s)
        self._ultimo = None
        return PREGUNTAS[orden]

    def resolver(self, texto: str) -> str | None:
        """'si' / 'no' / None (no hay pendiente o la frase es otra cosa).
        Idempotente por texto: el turno de uc15 y la conversacion la llaman
        con la misma frase y deben ver lo mismo."""
        if self._ultimo is not None and self._ultimo[0] == texto:
            return self._ultimo[1]
        p, self.pendiente = self.pendiente, None             # se consume siempre
        decision = None
        if p is not None and self.reloj() <= p.hasta:
            palabras = [w for w in normalizar(texto).split() if not es_nombre(w)]
            utiles = [w for w in palabras if w not in RELLENO_CONF]
            if palabras and any(w in NIEGA for w in palabras):
                decision = "no"
            elif palabras and all(w in AFIRMA or w in RELLENO_CONF for w in palabras) and \
                    (any(w in AFIRMA for w in palabras) or not utiles and "si" in palabras):
                decision = "si"
        self.orden_resuelta = p.orden if p else None
        self._ultimo = (texto, decision)
        if decision is not None:
            self._resueltos.append((texto, decision, p.orden))
        return decision

    def sacar_resueltos(self) -> list[tuple[str, str, str]]:
        r, self._resueltos = self._resueltos, []
        return r


CONFIRMACION = Confirmacion()


def solo_nombre(texto: str) -> bool:
    """«Mupi», «¡Mupi! ¡Mupi!», «Mupi.»: solo el nombre (y saludos no)."""
    palabras = normalizar(texto).split()
    return bool(palabras) and all(es_nombre(w) for w in palabras)


def interpretar(texto: str):
    r = interpretar_uc15(texto)
    decision = CONFIRMACION.resolver(texto)
    if decision == "si" and not r.ordenes:
        r.ordenes = [CONFIRMACION.orden_resuelta]
        r.resto = ""                              # sin LLM: confirma uc15 («Vale, me tumbo.»)
        return r
    if r.ordenes and not r.parar and vocativo_ajeno(texto):
        r.ordenes = []
        r.resto = " ".join(r.palabras)          # toda la frase, para el LLM
    return r


__all__ = ["interpretar", "vocativo_ajeno", "solo_nombre", "CONFIRMACION", "Confirmacion", "NO_HAGO"]
