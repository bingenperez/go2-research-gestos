"""usecases/uc15_voice_commands/deploy/ordenes.py

Del texto de Whisper a las ordenes de postura, en local y sin esperar al LLM.

    "Hola Mupi"            -> saludar
    "Siéntate"             -> sentar
    "Mupi, levántate"      -> levantar
    "Túmbate"              -> tumbar
    "¡Para!" / "quieto"    -> parar (siempre gana)

El nombre ("Mupi") Whisper lo escribe de muchas formas: Mupy, Lupi, Mopi,
Moopy... Se acepta una palabra de 4-5 letras parecida a "mupi" que no sea una
palabra corriente del castellano (lupa, mapa, sopa...).

Para no confundir conversacion con ordenes:
- Las palabras que tambien son corrientes ("para", "alto", "basta", "abajo",
  "arriba") solo cuentan si no se dice nada mas que ordenes, el nombre y
  relleno ("¡Para!", "Mupi, alto"; no "habla más alto").
- Los imperativos claros ("siéntate", "levántate", "túmbate", "quieto",
  "stop") cuentan en cualquier frase corta o en una que lleve el nombre.
  En una frase larga sin el nombre ("¿cómo se dice túmbate en inglés?") no.
- En los imperativos largos se acepta una letra mal ("Devántate"), pero no
  pasados ni infinitivos ("¿te levantaste?", "levantarte cuesta").
- "Hola" + nombre al principio es un saludo aunque siga una pregunta: se
  saluda y la pregunta va al LLM.

Lo que queda de la frase tras quitar ordenes, nombre y relleno es el
`resto`: si tiene contenido (>= RESTO_MIN palabras), tambien va al LLM.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field

PARAR, SALUDAR, SENTAR, LEVANTAR, TUMBAR = "parar", "saludar", "sentar", "levantar", "tumbar"

NOMBRE = "mupi"
# Formas parecidas a "mupi" que son palabras corrientes: no son el nombre.
NO_ES_NOMBRE = {"lupa", "mapa", "mopa", "sopa", "papi", "mami", "pupa", "tapa", "copa", "ropa",
                "pipi", "pupi", "muy", "mus", "mui", "lupe", "mula", "muda", "mudo", "mira",
                "misa", "mimo", "mono", "moto", "nube", "tubo", "tupa", "puma", "pipa"}

# Imperativos claros (sin tildes, minusculas).
CLARAS = {
    SENTAR: {"sientate", "sientese", "sentate", "sientat", "sientante", "sientanse"},
    LEVANTAR: {"levantate", "levantese", "levantat", "levantante", "levanta"},
    TUMBAR: {"tumbate", "tumbese", "tumbat", "echate", "echese", "acuestate", "acuestese",
             "tumbante"},
    PARAR: {"quieto", "quieta", "quietos", "stop", "estop", "detente", "detengase", "parate",
            "paralo", "frena", "kieto", "stope", "estope"},
    SALUDAR: {"saluda", "saludame", "saludanos"},
}
# Solo si la frase es corta (son palabras corrientes).
CORTAS = {
    PARAR: {"para", "alto", "basta"},
    LEVANTAR: {"arriba"},
    TUMBAR: {"abajo", "suelo"},
}
# Dos palabras: "ponte de pie", "de pie", "al suelo".
FRASES = [
    (re.compile(r"\b(ponte|ponerte|pon te) de pie\b"), LEVANTAR),
    (re.compile(r"^de pie$"), LEVANTAR),
    (re.compile(r"\bechate al suelo\b"), TUMBAR),
    (re.compile(r"\bno te muevas\b"), PARAR),
]
SALUDOS = {"hola", "holi", "buenas", "hey", "ey", "eh", "oye", "buenos", "dias", "tardes", "noches"}
RELLENO = {"venga", "vale", "ya", "ahora", "por", "favor", "porfa", "y", "e", "luego", "despues",
           "otra", "vez", "te", "tu", "a", "ver", "bien", "muy", "eso", "asi", "pues", "oye",
           "bueno", "ok", "okay", "si", "no", "que", "de", "pie"} | SALUDOS
CORTA_MAX = 3            # palabras sin contar nombre ni relleno para ser "frase corta"
RESTO_MIN = 2            # palabras de contenido para mandar tambien al LLM
MAX_ORDENES = 3
VOCABULARIO = set().union(*CLARAS.values(), *CORTAS.values(), {"ponte", "ponerte", "pon",
                                                                "echate", "al", "suelo"})


@dataclass
class Interpretacion:
    texto: str
    palabras: list[str]
    nombre: bool = False
    ordenes: list[str] = field(default_factory=list)   # en el orden en que se dicen
    resto: str = ""                                    # lo que no es orden (para el LLM)

    @property
    def parar(self) -> bool:
        return PARAR in self.ordenes

    @property
    def para_llm(self) -> bool:
        """Hay que mandarla tambien al LLM: no hay ordenes, o sobra contenido."""
        return not self.ordenes or len(self.resto.split()) >= RESTO_MIN


def normalizar(texto: str) -> str:
    """Minusculas, sin tildes y sin signos."""
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = re.sub(r"[^a-z0-9ñ ]+", " ", t.replace("ñ", "n"))
    return " ".join(t.split())


def es_nombre(palabra: str) -> bool:
    """¿Es "Mupi" mal escrito por Whisper? (mupy, lupi, mopi, moopy, muppy...)"""
    p = palabra.lower()
    if p in NO_ES_NOMBRE or not 4 <= len(p) <= 6:
        return False
    if p == NOMBRE:
        return True
    # vocales repetidas (moopy, muppi) y la "y" final valen como "i"
    q = re.sub(r"(.)\1+", r"\1", p)
    q = q[:-1] + "i" if q.endswith("y") else q
    q = q[:-1] if q.endswith("ie") else q                 # muppie
    if q == NOMBRE:
        return True
    if len(q) != 4 or not q.endswith("pi") and not q.endswith("bi"):
        return False
    return difflib.SequenceMatcher(None, q, NOMBRE).ratio() >= 0.75


# Imperativos largos: se acepta una letra mal ("devantate"), no pasados
# ("levantaste", "sentaste") ni infinitivos ("levantarte", "sentarse").
LARGAS = {w: o for o, ws in CLARAS.items() for w in ws if len(w) >= 7}


def orden_parecida(palabra: str) -> str | None:
    if len(palabra) < 7 or palabra.endswith(("ste", "stes", "arte", "erte", "irte", "arse",
                                             "erse", "irse", "es", "as")):   # -es: "no te sientes"
        return None
    for w, o in LARGAS.items():
        if abs(len(w) - len(palabra)) <= 1 and \
                difflib.SequenceMatcher(None, palabra, w).ratio() >= 0.88:
            return o
    return None


def interpretar(texto: str) -> Interpretacion:
    norm = normalizar(texto)
    palabras = norm.split()
    r = Interpretacion(texto=texto, palabras=palabras)
    usadas: set[int] = set()
    encontradas: list[tuple[int, str]] = []

    for i, p in enumerate(palabras):
        if es_nombre(p):
            r.nombre = True
            usadas.add(i)
    # frase corta: sin nombre ni relleno quedan pocas palabras
    contenido = [p for i, p in enumerate(palabras) if i not in usadas and p not in RELLENO]
    corta = len(contenido) <= CORTA_MAX
    # solo ordenes: todo lo que no es nombre ni relleno es vocabulario de ordenes
    solo_ordenes = all(p in VOCABULARIO for p in contenido)

    for patron, orden in FRASES:
        for m in patron.finditer(norm):
            ini = len(norm[:m.start()].split())
            n = len(m.group(0).split())
            if corta or r.nombre:
                encontradas.append((ini, orden))
                usadas.update(range(ini, ini + n))
    for i, p in enumerate(palabras):
        if i in usadas:
            continue
        if i >= 2 and palabras[i - 2] == "no" and palabras[i - 1] in ("te", "os", "se"):
            continue                                       # "no te tumbes"
        for orden, conjunto in CLARAS.items():
            if p in conjunto and (corta or r.nombre):
                encontradas.append((i, orden))
                usadas.add(i)
        if i not in usadas and (corta or r.nombre) and (o := orden_parecida(p)):
            encontradas.append((i, o))
            usadas.add(i)
        for orden, conjunto in CORTAS.items():
            if i not in usadas and p in conjunto and solo_ordenes:
                encontradas.append((i, orden))
                usadas.add(i)

    # saludo: "hola" (u otro saludo) + nombre
    if r.nombre:
        for i, p in enumerate(palabras):
            if p in SALUDOS and p not in {"dias", "tardes", "noches", "oye", "eh"}:
                encontradas.append((i, SALUDAR))
                usadas.add(i)
                break

    encontradas.sort()
    ordenes: list[str] = []
    for _, o in encontradas:
        if o not in ordenes:
            ordenes.append(o)
    if PARAR in ordenes:          # parar anula todo lo demas
        ordenes = [PARAR]
    r.ordenes = ordenes[:MAX_ORDENES]
    r.resto = " ".join(p for i, p in enumerate(palabras) if i not in usadas and p not in RELLENO)
    return r
