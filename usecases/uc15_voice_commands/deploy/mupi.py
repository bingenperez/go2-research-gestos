"""usecases/uc15_voice_commands/deploy/mupi.py

uc15 — Mupi: el chat de voz de uc14 + ordenes de postura por voz.

    micro --WebRTC--> VAD --> Whisper --> ¿orden? --si--> Sport Mode (WebRTC) + "Vale, me siento."
                                             \\--no (o sobra pregunta)--> LLM --> piper --> altavoz

Todo por UNA conexion WebRTC (audio + comandos + estado). Las ordenes se
detectan en local en el texto (deploy/ordenes.py), sin esperar al LLM. Las
posturas y la seguridad estan en deploy/postura.py.

Reutiliza uc14 importandolo (no lo modifica): Oido, Voz, Chat, conectar,
hablar_respuesta... Lo que cambia esta aqui en subclases.

Ordenes (con ./usecases/uc15_voice_commands/mupi.sh):
    chat               EL CHAT CON ORDENES (mueve el robot)
    estado [-s 15]     solo lectura: postura, body_height, temperatura (NO mueve)
    simular [--llm]    sin robot: escribes frases y un robot simulado obedece
    autoprueba         sin robot: piper dice frases, Whisper las transcribe y se interpretan
    local --wav F      sin robot: WAV -> Whisper -> ordenes (simuladas) / LLM
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

AQUI = Path(__file__).resolve().parent
UC = AQUI.parent
RAIZ = AQUI.parents[2]
UC14 = RAIZ / "usecases" / "uc14_voice_chat" / "deploy"
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(UC14))
sys.path.insert(0, str(RAIZ / "src"))

import voice_chat as uc14  # noqa: E402  (uc14 sin modificar)
from audio import SR_ROBOT, SR_VAD, robot_a_mono16k  # noqa: E402
from ordenes import interpretar  # noqa: E402
from postura import (DE_PIE, FRASES, SENTADO, TUMBADO, Cuerpo, EstadoRobot,  # noqa: E402
                     RobotSimulado, SalidaWebRTC, suscribir)

USECASE = "uc15_voice_commands"
CONFIG = UC / "configs" / "mupi.yaml"


# ===========================================================================
# Config y registro
# ===========================================================================
def mezclar(base: dict, encima: dict) -> dict:
    out = dict(base)
    for k, v in encima.items():
        out[k] = mezclar(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def cargar_cfg(ruta: Path = CONFIG) -> dict:
    """Config de uc14 (sin tocarla) + la de uc15 encima."""
    propia = yaml.safe_load(Path(ruta).read_text())
    base = propia.pop("base", None)
    if not base:
        return propia
    return mezclar(yaml.safe_load((RAIZ / base).read_text()), propia)


def carpeta_run(tag: str) -> Path:
    from go2core.logging.run import git_sha
    d = RAIZ / "experiments" / USECASE / f"{datetime.now():%Y-%m-%dT%H%M%S}_{git_sha()}_{tag}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def escribir_manifest(d: Path, tag: str, cfg: dict, extra: dict) -> None:
    from go2core.logging.run import git_dirty, git_sha
    (d / "manifest.json").write_text(json.dumps({
        "run_id": d.name, "usecase": USECASE, "tag": tag,
        "created": datetime.now().isoformat(timespec="seconds"),
        "git": {"sha": git_sha(short=False), "dirty": git_dirty()},
        "config": cfg, **extra}, indent=2, ensure_ascii=False, default=str))


def guardar_movimientos(d: Path, historial: list[dict]) -> None:
    if not historial:
        return
    with (d / "movimientos.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(historial[0].keys()))
        w.writeheader()
        w.writerows(historial)


# ===========================================================================
# Oido con el nombre como pista para Whisper
# ===========================================================================
class OidoMupi(uc14.Oido):
    def __init__(self, cfg_vad: dict, cfg_wh: dict) -> None:
        self.pista_nombre = str(cfg_wh.get("pista_nombre") or "") or None
        super().__init__(cfg_vad, cfg_wh)

    def transcribir(self, x16k: np.ndarray) -> str:
        # = uc14.Oido.transcribir + hotwords
        segs, _ = self.whisper.transcribe(
            x16k, language=str(self.cfg_wh.get("idioma", "es")),
            beam_size=int(self.cfg_wh.get("beam", 1)), vad_filter=False,
            condition_on_previous_text=False, without_timestamps=True,
            hotwords=getattr(self, "pista_nombre", None))
        partes = [s.text for s in segs if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
        texto = " ".join(p.strip() for p in partes).strip()
        return "" if uc14.ALUCINACIONES.search(texto) else texto


class VozCache(uc14.Voz):
    """Voz de uc14 que guarda las frases ya dichas (confirmaciones al instante)."""

    def __init__(self, cfg: dict) -> None:
        # antes de super(): el __init__ de uc14 ya llama a sintetizar("hola")
        self.cache: dict[str, bytes] = {}
        super().__init__(cfg)

    def sintetizar(self, texto: str) -> bytes:
        if texto not in self.cache:
            self.cache[texto] = super().sintetizar(texto)
        return self.cache[texto]

    def precalentar(self) -> None:
        for f in FRASES.values():
            if "{" not in f:
                self.sintetizar(f)


# ===========================================================================
# Chat con ordenes
# ===========================================================================
class ChatMupi(uc14.Chat):
    """El Chat de uc14 con dos cambios:
    - turno(): antes del LLM mira si hay orden de postura; si la hay, la lanza
      y confirma con una frase corta (el LLM solo si sobra pregunta).
    - mientras el robot se mueve SIGUE ESCUCHANDO (para poder decir "para");
      solo esta sordo mientras suena algo por su altavoz (+ cola de eco)."""

    def __init__(self, cfg, oido, voz, conv, pista, log_csv, cuerpo: Cuerpo | None = None) -> None:
        super().__init__(cfg, oido, voz, conv, pista, log_csv)
        self.cuerpo = cuerpo
        self.hablando = 0                  # frases sueltas sonando (avisos del cuerpo)

    async def decir(self, texto: str) -> None:
        """Frase suelta (fuera de un turno): avisos del vigilante, fallos."""
        print(f"Robot: {texto}", flush=True)
        loop = asyncio.get_running_loop()
        pcm = await loop.run_in_executor(None, self.voz.sintetizar, texto)
        self.hablando += 1
        self.oido.reiniciar()
        try:
            await self.pista.enqueue_pcm(pcm)
            await asyncio.sleep(self.cola_s)
        finally:
            self.hablando -= 1

    async def al_recibir(self, frame) -> None:
        # = uc14.Chat.al_recibir, sordo tambien mientras suenan frases sueltas
        import av
        if self.resampler is None:
            self.resampler = av.AudioResampler(format="flt", layout="mono", rate=SR_VAD)
        x = [f.to_ndarray().reshape(-1) for f in self.resampler.resample(frame)]
        if not x:
            return
        x = np.concatenate(x).astype(np.float32)
        if self.t_mic0 is None:
            self.t_mic0 = time.monotonic()
        self.mic.append(np.clip(x * 32767, -32768, 32767).astype(np.int16))
        self.mic_n += len(x)
        if not self.escuchando or self.hablando:
            return
        for frase in self.oido.meter(x):
            self.escuchando = False
            asyncio.get_running_loop().create_task(self.turno(frase, time.monotonic()))
            break

    async def turno(self, frase: np.ndarray, t_corte: float) -> None:
        loop = asyncio.get_running_loop()
        t_fin_voz = t_corte - self.silencio_s
        try:
            texto = await loop.run_in_executor(None, self.oido.transcribir, frase)
            t_texto = time.monotonic()
            if not texto:
                print(f"  (nada claro en {len(frase) / SR_VAD:.1f} s de audio)")
                return
            r = interpretar(texto)
            frases_turno: list[dict] = []
            futuros = []

            def encolar(pcm):
                info = {"dur": len(pcm) / 4 / SR_ROBOT}
                fu = self.pista.enqueue_pcm(pcm)
                fu.add_done_callback(lambda _f: info.__setitem__("t_enviado", time.monotonic()))
                frases_turno.append(info)
                futuros.append(fu)
                return fu

            antes = self.cuerpo.postura() if self.cuerpo else ""
            confirmacion, t_orden = "", None
            if r.ordenes and self.cuerpo is not None:
                # primero el movimiento (o la parada), luego se habla
                confirmacion = await self.cuerpo.ordenar(r.ordenes) or ""
                t_orden = time.monotonic()
            print(f"Tú:    {texto}" + (f"   [orden: {'+'.join(r.ordenes)}]" if r.ordenes else ""),
                  flush=True)
            if confirmacion:
                encolar(await loop.run_in_executor(None, self.voz.sintetizar, confirmacion))
                print(f"Robot: {confirmacion}", flush=True)
            res = {"texto": "", "t_primer_trozo": None, "t_primer_audio": None, "busqueda": None}
            if r.para_llm and not r.parar:
                res = await uc14.hablar_respuesta(self.conv, self.voz, texto, encolar)
                print(f"Robot: {res['texto']}")
                await res["fin"]
            lat = {"stt_s": t_texto - t_fin_voz,
                   "orden_s": (t_orden - t_fin_voz) if t_orden else None,
                   "primer_audio_s": None}
            t_audio = res["t_primer_audio"] if not confirmacion else t_orden
            lat["primer_audio_s"] = (t_audio - t_fin_voz) if t_audio else None
            print("       [desde que callas: texto {:.2f} s".format(lat["stt_s"])
                  + (f" | orden enviada {lat['orden_s']:.2f} s" if lat["orden_s"] else "")
                  + (f" | audio {lat['primer_audio_s']:.2f} s" if lat["primer_audio_s"] else "")
                  + "]", flush=True)
            for fu in futuros:
                await fu
            self.turnos += 1
            await asyncio.sleep(self.cola_s)
            no_oidas = self.comprobar_eco(frases_turno)
            if self.log_csv is not None:
                nuevo = not self.log_csv.exists()
                with self.log_csv.open("a", newline="") as f:
                    w = csv.writer(f)
                    if nuevo:
                        w.writerow(["hora", "duracion_frase_s", "tu", "ordenes", "postura_antes",
                                    "confirmacion", "robot_llm", *lat.keys(), "busqueda",
                                    "frases", "frases_no_oidas"])
                    w.writerow([datetime.now().isoformat(timespec="seconds"),
                                f"{len(frase) / SR_VAD:.2f}", texto, "+".join(r.ordenes), antes,
                                confirmacion, res["texto"],
                                *("" if v is None else f"{v:.3f}" for v in lat.values()),
                                res.get("busqueda") or "", len(frases_turno), no_oidas])
        except Exception as e:
            print(f"  [!] error en el turno: {type(e).__name__}: {str(e)[:200]}", flush=True)
            try:
                pcm = await loop.run_in_executor(None, self.voz.sintetizar, uc14.ERROR_HABLADO)
                await self.pista.enqueue_pcm(pcm)
                await asyncio.sleep(self.cola_s)
            except Exception:
                pass
        finally:
            self.empezar_a_escuchar()


def instalar_ctrl_c() -> asyncio.Event:
    """El primer Ctrl+C pide salir; los siguientes solo avisan."""
    import signal
    salir = asyncio.Event()

    def manejador():
        if salir.is_set():
            print("\n  ya estoy saliendo (dejo el robot tumbado y desconecto)...", flush=True)
        salir.set()
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, manejador)
    return salir


def confirmar_robot() -> bool:
    print("\n  *** ESTE MODO MUEVE EL ROBOT (solo posturas: levantarse, sentarse,")
    print("      tumbarse, saludar). Antes de seguir:")
    print("   - espacio libre de ~2 m alrededor del robot")
    print("   - el mando en la mano: L2+B lo para si algo va mal")
    print("   - la app Unitree Go del movil CERRADA")
    try:
        return input("\n  Escribe 'si' para continuar: ").strip().lower() in ("si", "sí")
    except EOFError:
        return False


async def cmd_chat(cfg: dict, args) -> int:
    from llm import Conversacion
    if not args.si and not confirmar_robot():
        print("No confirmado: salgo sin conectar.")
        return 1
    if args.max_s is not None:
        cv = cfg["vigilante"]
        cv["max_s"] = args.max_s
        cv["aviso_previo_s"] = min(float(cv["aviso_previo_s"]), args.max_s / 2)
    conv = Conversacion(cfg["llm"])
    print(f"LLM: {conv.nombre()}")
    print("Cargando Whisper, VAD y voz...")
    t = time.monotonic()
    oido = OidoMupi(cfg["vad"], cfg["whisper"])
    voz = VozCache(cfg["tts"])
    print(f"  listo en {time.monotonic() - t:.1f} s ({oido.descripcion}, pista «{oido.pista_nombre}»)")

    d = carpeta_run("chat")
    escribir_manifest(d, "chat", cfg, {"llm": conv.nombre()})
    conn, pista = await uc14.conectar(cfg)
    t_con = time.monotonic()
    estado = EstadoRobot(cfg["estado"])
    suscribir(conn, estado)
    salida = SalidaWebRTC(conn, float(cfg["acciones"].get("timeout_respuesta_s", 3.0)))
    chat = ChatMupi(cfg, oido, voz, conv, pista, d / "turnos.csv")
    cuerpo = Cuerpo(salida, estado, cfg, decir=chat.decir)
    chat.cuerpo = cuerpo
    uc14.vigilar_audio_robot(conn, d / "estado_audio_robot.log", t_con, imprimir=False)
    conn.audio.add_track_callback(chat.al_recibir)
    conn.audio.switchAudioChannel(True)
    # Ctrl+C -> salida ordenada con la conexion viva (para poder tumbarlo).
    # Sin esto, asyncio.run cancela todas las tareas, tambien las de aiortc.
    salir = instalar_ctrl_c()
    try:
        espera = uc14.calentamiento_restante(pista, cfg, t_con)
        print(f"Conectado. Calentando el audio del robot {espera:.0f} s...")
        if await estado.esperar_primero(3.0):
            print(f"  estado del robot: {cuerpo.postura()} (body_height {estado.altura:.3f} m"
                  + (f", motor mas caliente {estado.temperatura():.0f} C" if estado.temperatura() else "")
                  + ")")
        else:
            print("  [!] NO llega rt/lf/sportmodestate: las ordenes de movimiento no haran nada")
        t = time.monotonic()
        await conv.calentar()
        print(f"  LLM responde ({time.monotonic() - t:.2f} s)")
        await asyncio.get_running_loop().run_in_executor(None, voz.precalentar)
        try:
            await asyncio.wait_for(salir.wait(), uc14.calentamiento_restante(pista, cfg, t_con))
            return 0
        except asyncio.TimeoutError:
            pass
        if args.saludo:
            await pista.enqueue_pcm(voz.sintetizar(args.saludo))
            await asyncio.sleep(chat.cola_s)
        cv = cfg["vigilante"]
        print(f"Habla a Mupi (Ctrl+C UNA vez para salir). Vigilante: se tumba tras "
              f"{float(cv['max_s']):.0f} s levantado sin ordenes"
              + (f" o con un motor a {cv['temp_tumbar_c']} C" if cv.get("temp_tumbar_c") else ""))
        cuerpo.arrancar_vigilante()
        chat.empezar_a_escuchar()
        while not salir.is_set():
            try:
                await asyncio.wait_for(salir.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            if conn.pc is None or conn.pc.connectionState in ("failed", "closed"):
                print("[x] Conexion WebRTC perdida. El robot se queda como este: compruebalo.")
                return 1
        print("\nCtrl+C")
        return 0
    finally:
        try:
            chat.guardar(d)
        except Exception as e:
            print(f"  [!] no he podido guardar el micro: {e}")
        chat.escuchando = False
        if conn.pc is not None and conn.pc.connectionState not in ("failed", "closed"):
            print("\nSaliendo: no pulses Ctrl+C otra vez mientras se tumba.")
            try:
                final = await cuerpo.cerrar(tumbar=bool(cfg["al_salir"].get("tumbar", True)))
                print(f">>> EL ROBOT QUEDA: {final}")
            except BaseException as e:
                print(f"  [!] cierre: {type(e).__name__}: {e}. Comprueba el robot (L2+B)")
        guardar_movimientos(d, cuerpo.historial)
        try:
            conn.audio.switchAudioChannel(False)
        except Exception:
            pass
        await conn.disconnect()
        print(f"\n{chat.turnos} turnos. Registro: {d.relative_to(RAIZ)}/ "
              "(turnos.csv, movimientos.csv, micro_16k.wav...)")


# ===========================================================================
# estado (solo lectura)
# ===========================================================================
async def cmd_estado(cfg: dict, args) -> int:
    conn, _ = await uc14.conectar(cfg, con_altavoz=False)
    estado = EstadoRobot(cfg["estado"])
    vistos = {"n": 0, "campos": None}

    def al_estado(msg):
        estado.al_estado(msg)
        if vistos["campos"] is None and isinstance(msg, dict):
            d = msg.get("data", {})
            vistos["campos"] = sorted(d.keys()) if isinstance(d, dict) else type(d).__name__
    ps = conn.datachannel.pub_sub
    ps.subscribe("rt/lf/sportmodestate", al_estado)
    ps.subscribe("rt/lf/lowstate", estado.al_lowstate)
    print(f"Solo lectura {args.segundos:.0f} s (NO mueve el robot). Ponlo en distintas posturas con el mando.")
    t0 = time.monotonic()
    n0 = 0
    try:
        while time.monotonic() - t0 < args.segundos:
            await asyncio.sleep(1.0)
            temp = estado.temperatura()
            print(f"  {time.monotonic() - t0:5.1f} s  {estado.postura():11}"
                  f" body_height {estado.altura if estado.altura is not None else float('nan'):.3f} m"
                  f"  mode {estado.mode}  {estado.n - n0:3d} msg/s"
                  f"  motor max {temp if temp is not None else float('nan'):.0f} C", flush=True)
            n0 = estado.n
    finally:
        await conn.disconnect()
    print(f"\ncampos de sportmodestate: {vistos['campos']}")
    print(f"mensajes: sportmodestate {estado.n}, lowstate {estado.n_low}")
    return 0 if estado.n else 1


# ===========================================================================
# Sin robot
# ===========================================================================
async def cmd_simular(cfg: dict, args) -> int:
    """Escribes lo que dirias; un robot simulado obedece. Con --llm, lo que
    no es orden lo contesta el LLM (texto, sin voz)."""
    if args.max_s is not None:
        cfg["vigilante"]["max_s"] = args.max_s
        cfg["vigilante"]["aviso_previo_s"] = min(float(cfg["vigilante"]["aviso_previo_s"]),
                                                 args.max_s / 2)
    conv = None
    if args.llm:
        from llm import Conversacion
        conv = Conversacion(cfg["llm"])
    estado = EstadoRobot(cfg["estado"])
    sim = RobotSimulado(estado, inicial=args.inicial)
    sim.arrancar()
    cuerpo = Cuerpo(sim, estado, cfg)
    await asyncio.sleep(0.1)                       # primer estado del simulado
    cuerpo.arrancar_vigilante()
    print(f"SIMULADO, sin robot. Empieza {args.inicial}. Vigilante {cfg['vigilante']['max_s']} s. "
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
            print(f"  ordenes {r.ordenes or '-'}  nombre {r.nombre}  resto «{r.resto}»"
                  f"  -> LLM {'si' if r.para_llm and not r.parar else 'no'}")
            frase = await cuerpo.ordenar(r.ordenes)
            if frase:
                print(f"Robot: {frase}")
            if conv is not None and r.para_llm and not r.parar:
                texto = "".join([t async for t in conv.responder(linea)])
                print(f"Robot (LLM): {texto}")
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        final = await cuerpo.cerrar(tumbar=bool(cfg["al_salir"].get("tumbar", True)))
        sim.parar()
        print(f">>> queda {final}. Llamadas: {' '.join(sim.llamadas) or '-'}")
    return 0


AUTOPRUEBA = [
    ("Hola Mupi.", ["saludar"]),
    ("Hola Mupi, ¿qué tiempo hace hoy en Bilbao?", ["saludar"]),
    ("Mupi, siéntate.", ["sentar"]),
    ("Siéntate.", ["sentar"]),
    ("Levántate.", ["levantar"]),
    ("Mupi, levántate, por favor.", ["levantar"]),
    ("Túmbate.", ["tumbar"]),
    ("Mupi, túmbate.", ["tumbar"]),
    ("¡Para!", ["parar"]),
    ("¡Quieto, Mupi!", ["parar"]),
    ("Stop.", ["parar"]),
    ("¿Qué hay para comer hoy?", []),
    ("Cuéntame un chiste.", []),
]


async def cmd_autoprueba(cfg: dict, args) -> int:
    """Sin robot. (1) Piper dice las frases de AUTOPRUEBA, Whisper las
    transcribe con cada pista y se interpretan. Voz sintetica: no sustituye a
    probar con personas. (2) Con --wav, grabaciones del micro del robot SIN
    ordenes (p. ej. los micro_16k.wav de uc14): toda orden que salga es falsa."""
    voz = uc14.Voz(cfg["tts"])
    pistas = {"sin pista": "", "nombre": "Mupi", "nombre+ordenes": PISTA_ORDENES}
    if cfg["whisper"].get("pista_nombre") not in pistas.values():
        pistas["config"] = cfg["whisper"]["pista_nombre"]
    oidos = {k: OidoMupi(cfg["vad"], dict(cfg["whisper"], pista_nombre=v)) for k, v in pistas.items()}
    print(next(iter(oidos.values())).descripcion, "| pistas:", pistas)
    fallos = {k: 0 for k in oidos}
    for frase, esperado in AUTOPRUEBA:
        pcm = np.frombuffer(voz.sintetizar(frase), dtype=np.int16)
        # 0,3 s de silencio delante, como el previo_ms del VAD en el chat
        x = np.concatenate([np.zeros(int(0.3 * SR_VAD), np.float32), robot_a_mono16k(pcm, 2, SR_ROBOT)])
        print(f"\n«{frase}»  esperado {esperado or '-'}")
        for k, o in oidos.items():
            texto = o.transcribir(x)
            got = interpretar(texto).ordenes
            fallos[k] += got != esperado
            print(f"   {k:15}: {texto!r:50} -> {got or '-'} {'OK' if got == esperado else '<<< FALLO'}")
    print(f"\nfallos (de {len(AUTOPRUEBA)}): {fallos}")
    if args.wav:
        falsas = {k: 0 for k in oidos}
        n = 0
        for w in args.wav:
            x = uc14.leer_wav_mono16k(Path(w))
            uno = next(iter(oidos.values()))
            uno.reiniciar()
            frases = uno.meter(np.concatenate([x, np.zeros(SR_VAD, np.float32)]))
            print(f"\n{w}: {len(x) / SR_VAD:.0f} s, {len(frases)} frases (VAD)")
            for fr in frases:
                n += 1
                linea = []
                for k, o in oidos.items():
                    texto = o.transcribir(fr)
                    got = interpretar(texto).ordenes
                    falsas[k] += bool(got)
                    linea.append(f"{k}: {texto!r}" + (f" -> {got} <<< FALSA" if got else ""))
                print("   " + "\n   ".join(linea))
        print(f"\nordenes FALSAS en {n} frases sin ordenes: {falsas}")
    return 0


PISTA_ORDENES = "Mupi, siéntate, levántate, túmbate, para, quieto, stop"


async def cmd_local(cfg: dict, args) -> int:
    """WAV grabado -> VAD -> Whisper -> ordenes (robot simulado) y/o LLM."""
    conv = None
    if args.llm:
        from llm import Conversacion
        conv = Conversacion(cfg["llm"])
    oido = OidoMupi(cfg["vad"], cfg["whisper"])
    estado = EstadoRobot(cfg["estado"])
    sim = RobotSimulado(estado, inicial=args.inicial, escala=0.2)
    sim.arrancar()
    cuerpo = Cuerpo(sim, estado, dict(cfg, acciones={k: (v * 0.2 if k.startswith("espera") else v)
                                                       for k, v in cfg["acciones"].items()}))
    await asyncio.sleep(0.1)
    x = uc14.leer_wav_mono16k(Path(args.wav))
    x = np.concatenate([x, np.zeros(SR_VAD, np.float32)])
    loop = asyncio.get_running_loop()
    for frase in oido.meter(x):
        texto = await loop.run_in_executor(None, oido.transcribir, frase)   # no parar el bucle
        r = interpretar(texto)
        print(f"Tú: {texto!r}  -> ordenes {r.ordenes or '-'}  (postura {cuerpo.postura()})")
        f = await cuerpo.ordenar(r.ordenes)
        if f:
            print(f"Robot: {f}")
            if cuerpo.tarea:
                await asyncio.wait({cuerpo.tarea})
        if conv is not None and r.para_llm and not r.parar:
            print("Robot (LLM): " + "".join([t async for t in conv.responder(texto)]))
    sim.parar()
    print(f"llamadas: {' '.join(sim.llamadas) or '-'}; queda {cuerpo.postura()}")
    return 0


# ===========================================================================
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="uc15: Mupi, chat de voz con ordenes de postura")
    p.add_argument("--config", type=Path, default=CONFIG)
    sub = p.add_subparsers(dest="orden", required=True)
    c = sub.add_parser("chat", help="chat de voz con ordenes (MUEVE EL ROBOT)")
    c.add_argument("--saludo", default="Hola, soy Mupi. Ya te escucho.")
    c.add_argument("--si", action="store_true", help="no preguntar la confirmacion de seguridad")
    c.add_argument("--max-s", type=float, default=None,
                   help="vigilante: segundos levantado sin ordenes antes de tumbarse (por defecto, el del yaml)")
    e = sub.add_parser("estado", help="solo lectura: postura y temperatura (no mueve)")
    e.add_argument("-s", "--segundos", type=float, default=15.0)
    s = sub.add_parser("simular", help="sin robot: escribes frases, un robot simulado obedece")
    s.add_argument("--llm", action="store_true")
    s.add_argument("--inicial", default=TUMBADO, choices=[TUMBADO, SENTADO, DE_PIE])
    s.add_argument("--max-s", type=float, default=None, help="vigilante mas corto para verlo")
    ap = sub.add_parser("autoprueba", help="sin robot: piper -> Whisper -> ordenes")
    ap.add_argument("--wav", nargs="*", default=[], help="grabaciones sin ordenes: cuenta ordenes falsas")
    lo = sub.add_parser("local", help="sin robot: WAV -> Whisper -> ordenes")
    lo.add_argument("--wav", required=True)
    lo.add_argument("--llm", action="store_true")
    lo.add_argument("--inicial", default=TUMBADO, choices=[TUMBADO, SENTADO, DE_PIE])
    args = p.parse_args(argv)

    uc14.cargar_env()
    cfg = cargar_cfg(args.config)
    orden = {"chat": cmd_chat, "estado": cmd_estado, "simular": cmd_simular,
             "autoprueba": cmd_autoprueba, "local": cmd_local}[args.orden]
    try:
        return asyncio.run(orden(cfg, args)) or 0
    except KeyboardInterrupt:
        print("\nSalgo.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
