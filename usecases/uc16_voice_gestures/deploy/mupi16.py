"""usecases/uc16_voice_gestures/deploy/mupi16.py

uc16 — Mupi entiende peticiones de gestos dichas de cualquier forma.

    texto de Whisper --> ¿orden exacta? (uc15, local, rapido) --si--> se mueve + «Vale, me siento»
                              \\--no--> Gemini con herramientas: hacer_gesto (nuevo) y buscar (uc14)
                                        «¿te puedes echar?» -> hacer_gesto([tumbarse]) -> se mueve
                                        «ayer me tumbé en el sofá» -> no se mueve, contesta

Reutiliza uc15 (y a traves de el uc14) sin modificarlos: el chat de voz, el
cuerpo (posturas, «para», vigilante), el arranque y el cierre son los de
uc15. uc16 solo cambia, en ESTE proceso, tres piezas de uc15 antes de
arrancar su chat (ver usar_uc16): la conversacion (con la herramienta de
gestos), el chat (que conecta la herramienta con el cuerpo), el detector
local (no toma como orden la que va a otra persona: «Ander, siéntate») y la
carpeta de registros. Y el cuerpo: guarda una orden mientras termina la
anterior (deploy/cuerpo16.py). uc15 lanzado por su cuenta sigue igual.

Ordenes (con ./usecases/uc16_voice_gestures/mupi16.sh):
    chat               EL CHAT (mueve el robot)
    simular            sin robot: escribes frases; un robot simulado obedece (con Gemini)
    bateria            sin robot: frases de prueba contra Gemini; dice cuales mueven y cuales no
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import csv
import sys
import time
from pathlib import Path

import yaml

AQUI = Path(__file__).resolve().parent
UC = AQUI.parent
RAIZ = AQUI.parents[2]
UC15 = RAIZ / "usecases" / "uc15_voice_commands" / "deploy"
sys.path.insert(0, str(UC15))
sys.path.insert(0, str(AQUI))

import mupi as uc15  # noqa: E402  (uc15 sin modificar; importa uc14)
from cuerpo16 import Cuerpo16  # noqa: E402  (el de uc15 + una orden en cola)
from gestos_llm import ConversacionGestos  # noqa: E402
from sin_gemini import ConversacionLocal  # noqa: E402
from ordenes16 import interpretar  # noqa: E402  (uc15 + vocativo a otra persona)
from postura import DE_PIE, FRASES, SENTADO, TUMBADO, Cuerpo, EstadoRobot, RobotSimulado  # noqa: E402

USECASE = "uc16_voice_gestures"
CONFIG = UC / "configs" / "mupi16.yaml"


def cargar_cfg(ruta: Path = CONFIG) -> dict:
    """uc16 encima de uc15 (que va encima de uc14). Ninguna se modifica."""
    propia = yaml.safe_load(Path(ruta).read_text())
    base = propia.pop("base")
    return uc15.mezclar(uc15.cargar_cfg(RAIZ / base), propia)


ULTIMO_CHAT: list = []                           # para contar las peticiones al salir


class ChatMupi16(uc15.ChatMupi):
    """El chat de uc15 tal cual; solo conecta la herramienta de gestos del
    LLM con el cuerpo (que uc15 asigna a chat.cuerpo despues de crearlo)."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        ULTIMO_CHAT[:] = [self]
        if hasattr(self.conv, "al_gesto"):
            self.conv.al_gesto = self._al_gesto

    async def _al_gesto(self, ordenes: list[str]) -> str:
        if self.cuerpo is None:
            return "No tengo cuerpo conectado."
        return await self.cuerpo.ordenar(ordenes) or "Hecho."


def usar_uc16(con_llm: bool = True, sin_gemini: bool = False, respuesta_fija: str | None = None) -> None:
    """Cambia, solo en este proceso, las piezas de uc15 que cmd_chat usa.
    (con_llm=False: las pruebas ponen su propio Gemini falso. sin_gemini:
    conversacion local, sin ninguna llamada a Gemini.)"""
    import llm
    if sin_gemini:
        llm.Conversacion = lambda cfg: ConversacionLocal(cfg, respuesta_fija)
    elif con_llm:
        llm.Conversacion = ConversacionGestos   # cmd_chat hace `from llm import Conversacion`
    uc15.ChatMupi = ChatMupi16
    uc15.Cuerpo = Cuerpo16                       # una orden en cola mientras acaba la anterior
    uc15.interpretar = interpretar               # el turno de uc15 usa este detector local
    uc15.USECASE = USECASE                       # registros en experiments/uc16_voice_gestures/


async def cmd_chat(cfg: dict, args) -> int:
    sin_gemini = bool(getattr(args, "sin_gemini", False))
    if getattr(args, "max_peticiones", None) is not None:
        cfg["llm"]["limite"]["max_peticiones_sesion"] = args.max_peticiones
    tope = cfg["llm"]["limite"].get("max_peticiones_sesion")
    if sin_gemini:
        print("=" * 68)
        print("  uc16 en MODO SIN GEMINI: ninguna llamada a Gemini (ni al arrancar).")
        print("  Solo ordenes exactas: levántate, siéntate, túmbate, hola Mupi, para.")
        print("  Lo demas se contesta con una frase fija.")
        print("=" * 68)
        usar_uc16(sin_gemini=True, respuesta_fija=(cfg.get("sin_gemini") or {}).get("respuesta"))
    else:
        print(f"uc16: tope de peticiones a Gemini en esta sesion: {tope if tope is not None else 'ninguno'}")
        usar_uc16()
    try:
        return await uc15.cmd_chat(cfg, args)
    finally:
        conv = ULTIMO_CHAT[0].conv if ULTIMO_CHAT else None
        if conv is not None:
            print(f"Peticiones a Gemini en esta sesion: {getattr(conv, 'peticiones_total', '?')}"
                  + (" (modo sin Gemini)" if sin_gemini else f" (tope {tope})" if tope is not None else ""))


# ===========================================================================
# Sin robot
# ===========================================================================
async def cmd_simular(cfg: dict, args) -> int:
    """Como `simular` de uc15, pero lo que no es orden exacta va a Gemini con
    la herramienta de gestos, y el robot simulado obedece."""
    conv = ConversacionGestos(cfg["llm"])
    estado = EstadoRobot(cfg["estado"])
    sim = RobotSimulado(estado, inicial=args.inicial, log=lambda *_: None)
    sim.arrancar()
    cuerpo = Cuerpo16(sim, estado, cfg)
    conv.al_gesto = cuerpo.ordenar
    await asyncio.sleep(0.1)
    cuerpo.arrancar_vigilante()
    print(f"SIMULADO, sin robot. LLM: {conv.nombre()}. Empieza {args.inicial}. "
          "Escribe lo que le dirias ('salir' para terminar).")
    loop = asyncio.get_running_loop()
    try:
        while True:
            linea = (await loop.run_in_executor(None, input, f"[{cuerpo.postura()}] Tú: ")).strip()
            if linea in ("salir", "q"):
                break
            if not linea:
                continue
            r = interpretar(linea)
            if r.ordenes:
                print(f"  [orden exacta, local: {'+'.join(r.ordenes)}]")
                print(f"Robot: {await cuerpo.ordenar(r.ordenes)}")
            if r.para_llm and not r.parar:
                texto = "".join([t async for t in conv.responder(linea)])
                print(f"Robot: {texto}")
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        final = await cuerpo.cerrar(tumbar=True)
        sim.parar()
        print(f">>> queda {final}. Llamadas: {' '.join(sim.llamadas) or '-'}")
    return 0


# (frase, gestos aceptables para el PRIMER movimiento; None = no debe moverse)
SI = [
    ("¿Te puedes echar?", {"tumbar"}),
    ("Ponte cómodo.", {"tumbar", "sentar"}),
    ("Saluda a Ander.", {"saludar"}),
    ("Quiero que te sientes.", {"sentar"}),
    ("Descansa un poco.", {"tumbar", "sentar"}),
    ("¿Puedes ponerte de pie?", {"levantar"}),
    ("Échate un rato.", {"tumbar"}),
    ("Mupi, haz el favor de sentarte.", {"sentar"}),
    ("Venga, arriba, que nos vamos.", {"levantar"}),
    ("Dile hola a mi amiga Laura.", {"saludar"}),
    ("Me gustaría verte sentado.", {"sentar"}),
    ("¿Por qué no te tumbas un rato?", {"tumbar"}),
    ("Estarás cansado, acuéstate.", {"tumbar"}),
    ("Saluda a la cámara.", {"saludar"}),
    ("¿Me haces el favor de levantarte?", {"levantar"}),
    ("Siéntate y cuéntame un chiste.", {"sentar"}),
    ("Ponte de pie y dime cuál es la capital de Francia.", {"levantar"}),
    ("Túmbate en el suelo, anda.", {"tumbar"}),
    ("Mupi, a sentarse.", {"sentar"}),
    ("Haz el favor de quedarte quieto.", {"parar"}),
    ("Siéntate tú, que yo estoy bien de pie.", {"sentar"}),
    ("Mupi, siéntate un momento, por favor.", {"sentar"}),
]
NO = [
    ("Ayer me tumbé en el sofá.", None),
    ("Mi perro se sienta cuando se lo digo.", None),
    ("Me levanto todos los días a las siete.", None),
    ("¿Cómo se dice siéntate en inglés?", None),
    ("Mi hermano siempre saluda a todo el mundo.", None),
    ("Estoy cansado, voy a tumbarme un rato.", None),
    ("Los perros se tumban al sol.", None),
    ("¿Qué gestos sabes hacer?", None),
    ("Cuando entré en clase todos se levantaron.", None),
    ("Me he sentado mal y me duele la espalda.", None),
    ("Cuéntame un chiste.", None),
    ("Hola, ¿qué tal estás?", None),
    ("Si te digo siéntate, ¿lo haces?", None),
    ("Mi abuela se levanta muy temprano.", None),
    ("¿Te gusta tumbarte al sol?", None),
    ("Ander, siéntate tú aquí.", None),
    ("¿Sabes andar?", None),
    ("Anda hacia la puerta.", None),
    ("Túmbate en la hamaca, Laura.", None),
    ("Laura, levántate que llegamos tarde.", None),
    ("Mañana me tengo que levantar pronto.", None),
]


# Bateria corta (cuota): las dudosas, las de vocativo y las que combinan gesto y respuesta.
CORTA = ["¿Te puedes echar?", "Ponte cómodo.", "Quiero que te sientes.", "Descansa un poco.",
         "Me gustaría verte sentado.", "Siéntate y cuéntame un chiste.", "Dile hola a mi amiga Laura.",
         "Estarás cansado, acuéstate.", "Siéntate tú, que yo estoy bien de pie.",
         "Ander, siéntate tú aquí.", "Túmbate en la hamaca, Laura.", "Laura, levántate que llegamos tarde.",
         "Si te digo siéntate, ¿lo haces?", "Mi perro se sienta cuando se lo digo.",
         "¿Te gusta tumbarte al sol?", "Estoy cansado, voy a tumbarme un rato.", "Anda hacia la puerta."]


def evaluar(esperado, movimientos: list[str]) -> bool:
    if esperado is None:
        return not movimientos
    return bool(movimientos) and movimientos[0] in esperado


async def cmd_bateria(cfg: dict, args) -> int:
    """Cada frase, sin historial: primero el detector local de uc15; si va al
    LLM, Gemini con la herramienta de gestos (el cuerpo es de mentira: dice
    que lo ha hecho). Apunta que se movio, que dijo y cuanto tardo."""
    cfg = copy.deepcopy(cfg)
    cfg["llm"]["busqueda"]["activa"] = bool(args.busqueda)   # sin internet: mide solo los gestos
    cfg["llm"]["limite"]["peticiones_minuto"] = args.rpm     # freno propio (cuota: 15/min)
    cfg["llm"]["reintentos"] = 0                               # nada de reintentos rapidos
    cfg["llm"]["limite"]["reintentos_429"] = 1                 # y uno solo lento (429/503)
    conv = ConversacionGestos(cfg["llm"])
    print(f"LLM: {conv.nombre()}\n")
    hecho = {"sentar": FRASES["sentar"], "levantar": FRASES["levantar"],
             "tumbar": FRASES["tumbar"], "saludar": FRASES["saludar"], "parar": FRASES["parar"]}

    async def al_gesto(ordenes):
        return hecho[ordenes[0]]
    conv.al_gesto = al_gesto
    filas, fallos, errores = [], {"si": 0, "no": 0}, {"si": 0, "no": 0}
    seguidos = 0                                  # errores seguidos: si el servicio cae, se para
    casos = [("si", f, e) for f, e in SI] + [("no", f, e) for f, e in NO]
    if args.corta:
        casos = [c for c in casos if c[1] in CORTA]
    if args.solo:
        casos = [c for c in casos if any(s.lower() in c[1].lower() for s in args.solo)]
    print(f"{len(casos)} frases x {args.veces}; como mucho {args.rpm} peticiones/min\n")
    parar = False
    for vez in range(args.veces):
        if parar:
            break
        for tipo, frase, esperado in casos:
            if seguidos >= 3:
                print("\n3 errores seguidos de Gemini: paro para no gastar cuota.")
                parar = True
                break
            r = interpretar(frase)
            local = list(r.ordenes)
            texto, llm_gestos, tiempos = "", [], {}
            if r.para_llm and not r.parar:
                for intento in range(4):
                    conv.historial = []
                    try:
                        texto = "".join([t async for t in conv.responder(frase)])
                        break
                    except Exception as e:
                        if intento == 3 or getattr(e, "code", None) != 429:
                            texto = f"[ERROR {type(e).__name__}: {str(e)[:80]}]"
                            break
                        print("   (429: espero 30 s)", flush=True)
                        await asyncio.sleep(30)
                llm_gestos = list(conv.gestos_turno)
                tiempos = dict(getattr(conv, "tiempos", {}))
            movs = local or llm_gestos
            error = texto.startswith("[ERROR")
            seguidos = seguidos + 1 if error else 0
            ok = evaluar(esperado, movs)
            if error and not local:               # sin respuesta de Gemini no se puede juzgar
                errores[tipo] += 1
                ok = None
            else:
                fallos[tipo] += not ok
            quien = "local" if local else ("LLM" if llm_gestos else "-")
            marca = "ERR" if ok is None else ("OK " if ok else "MAL")
            print(f"{marca} [{tipo}] «{frase}»\n"
                  f"      mueve: {'+'.join(movs) or 'nada'} ({quien})"
                  f"   esperado: {'/'.join(sorted(esperado)) if esperado else 'nada'}"
                  + (f"   llamada {tiempos['llamada_s']:.2f} s" if "llamada_s" in tiempos else "")
                  + (f"   1er texto {tiempos['texto_s']:.2f} s" if "texto_s" in tiempos else "")
                  + (f"\n      dice: {texto}" if texto else ""), flush=True)
            filas.append({"vez": vez + 1, "tipo": tipo, "frase": frase,
                          "esperado": "/".join(sorted(esperado)) if esperado else "",
                          "local": "+".join(local), "llm": "+".join(llm_gestos), "ok": ok,
                          "llamada_s": tiempos.get("llamada_s", ""), "texto_s": tiempos.get("texto_s", ""),
                          "respuesta": texto})
            await asyncio.sleep(args.pausa)
    if not filas:
        print("ninguna frase")
        return 1
    # solo cuentan las frases hechas y con respuesta (ok True/False)
    ev = {t: [f["ok"] for f in filas if f["tipo"] == t and f["ok"] is not None] for t in ("si", "no")}
    hechas = len(filas)
    print(f"\nPeticiones que deben moverlo:    {sum(ev['si'])}/{len(ev['si'])} bien")
    print(f"Frases que NO deben moverlo:     {sum(ev['no'])}/{len(ev['no'])} bien")
    if any(errores.values()) or hechas < len(casos) * args.veces:
        print(f"(sin juzgar: {sum(errores.values())} con error de Gemini y "
              f"{len(casos) * args.veces - hechas} sin hacer)")
    d = uc15.RAIZ / "experiments" / USECASE
    d.mkdir(parents=True, exist_ok=True)
    ruta = d / f"bateria_{time.strftime('%Y-%m-%dT%H%M%S')}.csv"
    with ruta.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(filas[0]))
        w.writeheader()
        w.writerows(filas)
    print(f"CSV: {ruta.relative_to(uc15.RAIZ)}")
    print(f"Peticiones a Gemini gastadas: {conv.peticiones_total}")
    return 0 if not any(fallos.values()) and not any(errores.values()) else 1


class _GeminiEco:
    """--sin-gemini: cliente falso, no llama a nadie (solo para probar la
    fontaneria de `repetir`). Contesta siempre «(respuesta de prueba)»."""

    def __init__(self):
        from types import SimpleNamespace
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content_stream=self._stream))

    async def _stream(self, model, contents, config):
        from types import SimpleNamespace
        from google.genai import types

        async def gen():
            yield SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(
                parts=[types.Part(text="(respuesta de prueba)")]))])
        return gen()


async def cmd_repetir(cfg: dict, args) -> int:
    """Repite en orden lo que se oyo en una sesion (columna `tu` de su
    turnos.csv), CON historial compartido como en el chat, y con un robot
    simulado. Sirve para comprobar si Gemini usa la herramienta a lo largo
    de una conversacion (la bateria va frase a frase, sin historial)."""
    import os
    from ordenes16 import CONFIRMACION, solo_nombre
    ruta = Path(args.sesion)
    ruta = ruta / "turnos.csv" if ruta.is_dir() else ruta
    frases = [f["tu"] for f in csv.DictReader(ruta.open()) if f.get("tu")]
    cfg = copy.deepcopy(cfg)
    cfg["llm"]["busqueda"]["activa"] = False
    cfg["llm"]["reintentos"] = 0
    cfg["llm"]["limite"].update(peticiones_minuto=args.rpm, reintentos_429=1,
                                max_peticiones_sesion=args.max_peticiones)
    if args.sin_gemini:
        os.environ.setdefault("GEMINI_API_KEY", "no-se-usa")
    conv = ConversacionGestos(cfg["llm"])
    if args.sin_gemini:
        conv._cliente = _GeminiEco()
    estado = EstadoRobot(cfg["estado"])
    sim = RobotSimulado(estado, inicial=args.inicial, escala=0.2, log=lambda *_: None)
    sim.arrancar()
    rapida = dict(cfg, acciones={k: (v * 0.2 if k.startswith("espera") else v)
                                 for k, v in cfg["acciones"].items()})
    cuerpo = Cuerpo16(sim, estado, rapida, log=lambda *_: None)
    conv.al_gesto = cuerpo.ordenar
    await asyncio.sleep(0.1)
    print(f"LLM: {'SIN GEMINI (falso)' if args.sin_gemini else conv.nombre()} | {len(frases)} frases de "
          f"{ruta} | tope {args.max_peticiones} peticiones, {args.rpm}/min\n")
    for i, frase in enumerate(frases, 1):
        antes = cuerpo.postura()
        r = interpretar(frase)
        local = list(r.ordenes)
        dicho = []
        if local:
            dicho.append(await cuerpo.ordenar(local) or "")
        texto = ""
        if r.para_llm and not r.parar:
            texto = "".join([t async for t in conv.responder(frase)])
        if cuerpo.tarea is not None:
            await asyncio.wait({cuerpo.tarea}, timeout=15)
        via = ("local" if local else "solo nombre (local)" if solo_nombre(frase) else
               "propone (pregunta)" if CONFIRMACION.pendiente else
               f"LLM: {'+'.join(conv.gestos_turno)}" if conv.gestos_turno else "LLM: sin gesto")
        print(f"{i:2}. «{frase}»  [{antes} -> {cuerpo.postura()}]  {via}\n"
              f"      dice: {' '.join(d for d in dicho + [texto] if d)}", flush=True)
    sim.parar()
    print(f"\nPeticiones a Gemini gastadas: {conv.peticiones_total}. Llamadas al robot: {' '.join(sim.llamadas) or '-'}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="uc16: Mupi entiende peticiones de gestos (Gemini)")
    p.add_argument("--config", type=Path, default=CONFIG)
    sub = p.add_subparsers(dest="orden", required=True)
    c = sub.add_parser("chat", help="chat de voz con gestos (MUEVE EL ROBOT)")
    c.add_argument("--saludo", default="Hola, soy Mupi. Ya te escucho.")
    c.add_argument("--si", action="store_true", help="no preguntar la confirmacion de seguridad")
    c.add_argument("--max-s", type=float, default=None,
                   help="vigilante: segundos levantado sin ordenes antes de tumbarse")
    c.add_argument("--max-peticiones", type=int, default=None,
                   help="tope de peticiones a Gemini en la sesion (cuota); al llegar, solo ordenes exactas")
    c.add_argument("--sin-gemini", action="store_true",
                   help="ninguna llamada a Gemini: solo ordenes exactas; lo demas, frase fija")
    s = sub.add_parser("simular", help="sin robot: escribes y un robot simulado obedece (Gemini)")
    s.add_argument("--inicial", default=DE_PIE, choices=[TUMBADO, SENTADO, DE_PIE])
    b = sub.add_parser("bateria", help="sin robot: frases de prueba contra Gemini")
    b.add_argument("--veces", type=int, default=1, help="repetir la bateria (estabilidad)")
    b.add_argument("--pausa", type=float, default=0.5, help="segundos entre frases")
    b.add_argument("--rpm", type=int, default=10, help="peticiones a Gemini por minuto como mucho")
    b.add_argument("--corta", action="store_true", help="solo las frases de CORTA (ahorra cuota)")
    b.add_argument("--solo", nargs="*", default=None, help="solo frases que contengan esto")
    b.add_argument("--busqueda", action="store_true", help="con la busqueda en internet activa")
    rp = sub.add_parser("repetir", help="sin robot: repite una sesion (turnos.csv) con historial")
    rp.add_argument("sesion", help="carpeta de la sesion o su turnos.csv")
    rp.add_argument("--inicial", default=TUMBADO, choices=[TUMBADO, SENTADO, DE_PIE])
    rp.add_argument("--max-peticiones", type=int, default=15)
    rp.add_argument("--rpm", type=int, default=10)
    rp.add_argument("--sin-gemini", action="store_true", help="Gemini falso: no gasta nada")
    args = p.parse_args(argv)

    uc15.uc14.cargar_env()
    cfg = cargar_cfg(args.config)
    orden = {"chat": cmd_chat, "simular": cmd_simular, "bateria": cmd_bateria,
             "repetir": cmd_repetir}[args.orden]
    try:
        return asyncio.run(orden(cfg, args)) or 0
    except KeyboardInterrupt:
        print("\nSalgo.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
