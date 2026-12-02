"""usecases/uc14_voice_chat/deploy/voice_chat.py

Chat de voz con el Go2: le hablas, te entiende y te contesta por su altavoz.

    micro del robot --WebRTC--> VAD (silero) --> Whisper (es) --> LLM (streaming)
        --> frases --> TTS (piper) --WebRTC--> altavoz del robot

Una sola conexion WebRTC (legion1581/unitree_webrtc_connect) para micro y
altavoz. NO usa DDS ni mueve el robot: no hace falta soltar uc13/uc10, pero la
app Unitree Go del movil tiene que estar CERRADA (el robot solo acepta un
cliente WebRTC).

Ordenes (desde la raiz del repo, ver ./voz.sh):
    altavoz            pitido + frase de prueba por el altavoz del robot
    micro [-s 5]       graba el micro del robot a un WAV
    chat               el chat de voz
    local --wav F      sin robot: F -> VAD -> Whisper -> LLM -> TTS -> WAV
    decir [--llm]      escribes y el robot lo dice (o contesta el LLM)
    eco                mide el retardo altavoz -> micro con pitidos

Claves en .env (raiz del repo; git lo ignora): UNITREE_AES_128_KEY si el
firmware es >= 1.1.15, y GEMINI_API_KEY o ANTHROPIC_API_KEY.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[2]
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(RAIZ / "src"))

from audio import (SR_ROBOT, SR_VAD, TROZO_VAD, CortadorFrases, limpiar_para_voz,  # noqa: E402
                   mono_a_robot, robot_a_mono16k, tono, trocear_frases)

CONFIG = AQUI.parent / "configs" / "voice_chat.yaml"
ERROR_HABLADO = "Perdona, ahora mismo no puedo contestar. Prueba otra vez en un momento."
USECASE = "uc14_voice_chat"

# Lo que Whisper "oye" en el silencio o el ruido (alucinaciones tipicas en es).
ALUCINACIONES = re.compile(
    r"amara\.org|subt[ií]tulos|gracias por ver|suscr[ií]bete|"
    r"^\W*(gracias|m[uú]sica|aplausos|risas|\.+)\W*$", re.I)


# ===========================================================================
# Utilidades
# ===========================================================================
def cargar_env(ruta: Path = RAIZ / ".env") -> None:
    """KEY=VALOR de .env al entorno (sin pisar lo que ya venga de fuera)."""
    if not ruta.is_file():
        return
    for linea in ruta.read_text().splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        k, v = linea.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


def cargar_cfg(ruta: Path = CONFIG) -> dict:
    return yaml.safe_load(ruta.read_text())


def guardar_wav(ruta: Path, pcm_s16: np.ndarray, sr: int, canales: int) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(canales)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.asarray(pcm_s16, dtype=np.int16).tobytes())


def leer_wav_mono16k(ruta: Path) -> np.ndarray:
    import av
    res = av.AudioResampler(format="flt", layout="mono", rate=SR_VAD)
    trozos = []
    with av.open(str(ruta)) as c:
        for fr in c.decode(audio=0):
            trozos += [f.to_ndarray().reshape(-1) for f in res.resample(fr)]
    trozos += [f.to_ndarray().reshape(-1) for f in res.resample(None)]
    return np.concatenate(trozos).astype(np.float32)


def carpeta_run(tag: str) -> Path:
    from go2core.logging.run import git_dirty, git_sha
    sello = datetime.now().strftime("%Y-%m-%dT%H%M%S")
    d = RAIZ / "experiments" / USECASE / f"{sello}_{git_sha()}_{tag}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def escribir_manifest(d: Path, tag: str, cfg: dict, extra: dict) -> None:
    from go2core.logging.run import git_dirty, git_sha
    (d / "manifest.json").write_text(json.dumps({
        "run_id": d.name, "usecase": USECASE, "tag": tag,
        "created": datetime.now().isoformat(timespec="seconds"),
        "git": {"sha": git_sha(short=False), "dirty": git_dirty()},
        "config": cfg, **extra}, indent=2, ensure_ascii=False))


# ===========================================================================
# Modelos (cargan una vez; tardan unos segundos)
# ===========================================================================
def elegir_dispositivo(cfg_wh: dict) -> tuple[str, str]:
    """('cuda'|'cpu', compute_type). auto: cuda si ctranslate2 ve una GPU."""
    import ctranslate2
    disp = str(cfg_wh.get("dispositivo", "auto")).lower()
    if disp == "auto":
        try:
            disp = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            disp = "cpu"
    tipo = str(cfg_wh.get("tipo", "auto")).lower()
    if tipo == "auto":
        tipo = "float16" if disp == "cuda" else "int8"
    return disp, tipo


class Oido:
    """VAD + Whisper."""

    def __init__(self, cfg_vad: dict, cfg_wh: dict) -> None:
        import torch
        from faster_whisper import WhisperModel
        from silero_vad import load_silero_vad
        torch.set_num_threads(1)
        self.torch = torch
        self.vad = load_silero_vad(onnx=True)
        self.cortador = CortadorFrases(**cfg_vad)
        self.cfg_wh = cfg_wh
        self.dispositivo, tipo = elegir_dispositivo(cfg_wh)
        self.whisper = WhisperModel(str(cfg_wh.get("modelo", "small")),
                                    device=self.dispositivo, compute_type=tipo,
                                    cpu_threads=int(cfg_wh.get("hilos", 8)))
        self.descripcion = f"whisper {cfg_wh.get('modelo', 'small')} en {self.dispositivo} ({tipo})"
        self.pendiente = np.zeros(0, dtype=np.float32)
        # calentar: la primera transcripcion es mas lenta
        self.transcribir(np.zeros(SR_VAD, dtype=np.float32))

    def reiniciar(self) -> None:
        self.cortador.reiniciar()
        self.vad.reset_states()
        self.pendiente = np.zeros(0, dtype=np.float32)

    def meter(self, x16k: np.ndarray) -> list[np.ndarray]:
        """Audio mono 16 kHz -> frases completas (puede ser ninguna)."""
        self.pendiente = np.concatenate([self.pendiente, x16k])
        frases = []
        while len(self.pendiente) >= TROZO_VAD:
            trozo, self.pendiente = self.pendiente[:TROZO_VAD], self.pendiente[TROZO_VAD:]
            prob = float(self.vad(self.torch.from_numpy(trozo), SR_VAD).item())
            f = self.cortador.meter(trozo, prob)
            if f is not None:
                frases.append(f)
        return frases

    def transcribir(self, x16k: np.ndarray) -> str:
        segs, _ = self.whisper.transcribe(
            x16k, language=str(self.cfg_wh.get("idioma", "es")),
            beam_size=int(self.cfg_wh.get("beam", 1)), vad_filter=False,
            condition_on_previous_text=False, without_timestamps=True)
        partes = [s.text for s in segs if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
        texto = " ".join(p.strip() for p in partes).strip()
        return "" if ALUCINACIONES.search(texto) else texto


class Voz:
    """TTS piper -> PCM listo para el robot (48 kHz s16 estereo)."""

    def __init__(self, cfg: dict) -> None:
        from piper import PiperVoice, SynthesisConfig
        self.voz = PiperVoice.load(str(cfg["voz"]))
        self.conf = SynthesisConfig(length_scale=float(cfg.get("velocidad", 1.0)))
        self.ganancia = float(cfg.get("volumen", 1.0))
        self.sintetizar("hola")                       # calentar

    def sintetizar(self, texto: str) -> bytes:
        trozos, sr = [], 22050
        for ch in self.voz.synthesize(texto, syn_config=self.conf):
            trozos.append(ch.audio_int16_array)
            sr = ch.sample_rate
        if not trozos:
            return b""
        silencio = np.zeros(int(0.12 * sr), dtype=np.int16)   # pausa entre frases
        return mono_a_robot(np.concatenate(trozos + [silencio]), sr, self.ganancia)


# ===========================================================================
# Conexion con el robot
# ===========================================================================
async def conectar(cfg: dict, con_altavoz: bool = True):
    from pista import PistaSinSilencio
    from unitree_webrtc_connect import (AesKeyRequiredError, UnitreeWebRTCConnection,
                                        WebRTCConnectionMethod)
    ip = os.environ.get("UNITREE_ROBOT_IP") or str(cfg["robot"]["ip"])
    clave = os.environ.get("UNITREE_AES_128_KEY") or None
    print(f"Conectando por WebRTC a {ip} (clave AES: {'si' if clave else 'no'})...")
    print("  (la app Unitree Go del movil tiene que estar CERRADA)")
    conn = UnitreeWebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=ip, aes_128_key=clave)
    try:
        await asyncio.wait_for(conn.connect(), timeout=30)
    except AesKeyRequiredError:
        print("\nEl firmware pide la clave AES (>= 1.1.15). Sacala una vez con:\n"
              "  ./voz.sh clave\ny ponla en .env como UNITREE_AES_128_KEY=<32 hex>.")
        raise SystemExit(2)
    pista = None
    if con_altavoz:
        pista = PistaSinSilencio(warmup=float(cfg["robot"].get("calentamiento_s", 9.0)),
                                 ruido_dbfs=cfg["robot"].get("ruido_fondo_dbfs", -60.0))
        conn.pc.addTrack(pista)
    return conn, pista


TEMA_ESTADO_AUDIO = "rt/audiohub/player/state"     # RTC_TOPIC["AUDIO_HUB_PLAY_STATE"]


def vigilar_audio_robot(conn, ruta_log: Path | None, t0: float, imprimir: bool = True) -> None:
    """Apunta cada cambio del estado del reproductor del robot. Sirve para ver
    si algo del propio robot (asistente de voz, avisos) se queda el altavoz:
    a ratos el robot ignora nuestro audio ~30 s (2026-12-02)."""
    ultimo = [None]

    def cb(msg):
        datos = msg.get("data") if isinstance(msg, dict) else msg
        texto = json.dumps(datos, ensure_ascii=False, sort_keys=True)[:400]
        if texto == ultimo[0]:
            return
        ultimo[0] = texto
        linea = f"{time.monotonic() - t0:8.2f} s  {texto}"
        if imprimir:
            print(f"       [audio del robot] {texto[:160]}", flush=True)
        if ruta_log is not None:
            with ruta_log.open("a") as f:
                f.write(linea + "\n")
    try:
        conn.datachannel.pub_sub.subscribe(TEMA_ESTADO_AUDIO, cb)
    except Exception as e:
        print(f"  (no puedo vigilar el estado de audio del robot: {e})")


def calentamiento_restante(pista, cfg: dict, t_conexion: float) -> float:
    return max(0.0, float(cfg["robot"].get("calentamiento_s", 9.0)) - (time.monotonic() - t_conexion))


# ===========================================================================
# altavoz
# ===========================================================================
async def cmd_altavoz(cfg: dict, args) -> int:
    print("Cargando la voz...")
    voz = Voz(cfg["tts"])
    conn, pista = await conectar(cfg)
    t0 = time.monotonic()
    try:
        espera = calentamiento_restante(pista, cfg, t0)
        print(f"Conectado. Calentamiento del audio: ~{espera:.0f} s de silencio y luego suena.")
        pitido = np.concatenate([tono(880, 0.25), np.zeros(int(0.1 * SR_ROBOT), np.int16), tono(660, 0.35)])
        await pista.enqueue_pcm(mono_a_robot(pitido, SR_ROBOT))
        print("  -> pitido enviado")
        frase = args.frase or "Hola, soy el perro robot. Si me oyes, el altavoz funciona."
        await pista.enqueue_pcm(voz.sintetizar(frase))
        print(f"  -> frase enviada: «{frase}»")
        await asyncio.sleep(1.5)
    finally:
        await conn.disconnect()
    print("\n¿Has oido el pitido y la frase en el robot?")
    return 0


# ===========================================================================
# micro
# ===========================================================================
async def cmd_micro(cfg: dict, args) -> int:
    conn, _ = await conectar(cfg, con_altavoz=False)
    trozos: list[np.ndarray] = []
    info: dict = {}
    listo = asyncio.Event()
    objetivo = [None]

    t_on = [None]
    # El robot manda ~9 s de nada al abrir el micro (como el altavoz, issue #28
    # de la libreria): medido el 2026-12-02. Se descartan antes de grabar.
    descarte = float(cfg["robot"].get("calentamiento_s", 9.0))

    async def al_recibir(frame):
        if listo.is_set():
            return
        if not info:
            info.update(sr=frame.sample_rate, canales=len(frame.layout.channels),
                        formato=frame.format.name, muestras=frame.samples)
            objetivo[0] = int(args.segundos * frame.sample_rate)
            print(f"  primer trozo: {info}")
            print(f"  esperando {descarte:.0f} s a que el micro arranque (no hables aun)...")
        if time.monotonic() - t_on[0] < descarte:
            return
        if not trozos:
            print(f"  >>> ¡AHORA! Grabando {args.segundos:.0f} s: habla cerca de su cabeza <<<", flush=True)
        trozos.append(np.frombuffer(frame.to_ndarray().tobytes(), dtype=np.int16).copy())
        if sum(len(t) for t in trozos) // info["canales"] >= objetivo[0]:
            listo.set()

    conn.audio.add_track_callback(al_recibir)
    t_on[0] = time.monotonic()
    conn.audio.switchAudioChannel(True)
    try:
        await asyncio.wait_for(listo.wait(), timeout=args.segundos + descarte + 15)
    except asyncio.TimeoutError:
        print(f"[x] No llegan (suficientes) trozos de audio: {len(trozos)} recibidos.")
    finally:
        conn.audio.switchAudioChannel(False)
        await conn.disconnect()
    if not trozos:
        return 1
    pcm = np.concatenate(trozos)
    d = carpeta_run("micro")
    bruto = d / "micro_robot.wav"
    guardar_wav(bruto, pcm, info["sr"], info["canales"])
    mono = robot_a_mono16k(pcm, info["canales"], info["sr"])
    guardar_wav(d / "micro_robot_16k_mono.wav", np.clip(mono * 32767, -32768, 32767).astype(np.int16),
                SR_VAD, 1)
    pico = int(np.abs(pcm).max())
    rms = float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2)))
    escribir_manifest(d, "micro", {}, {"audio": info, "pico": pico, "rms": rms,
                                       "segundos": len(pcm) / info["canales"] / info["sr"]})
    print(f"\nGuardado: {bruto.relative_to(RAIZ)}  ({info['sr']} Hz, {info['canales']} canales)")
    print(f"          {(d / 'micro_robot_16k_mono.wav').relative_to(RAIZ)}  (lo que oye Whisper)")
    print(f"Nivel: pico {pico}/32767, rms {rms:.0f}" + ("  <- PARECE SILENCIO" if pico < 300 else ""))
    return 0


# ===========================================================================
# eco: retardo altavoz -> micro (sin persona)
# ===========================================================================
def buscar_pitidos(x16k: np.ndarray, frec: float, umbral_rel: float = 30.0) -> list[float]:
    """Instantes (s) donde empieza energia en `frec` (+-40 Hz) muy por encima del fondo."""
    n = 320                                                     # 20 ms
    trozos = len(x16k) // n
    if trozos == 0:
        return []
    f = np.fft.rfftfreq(n, 1 / SR_VAD)
    banda = (f > frec - 40) & (f < frec + 40)
    e = np.array([np.sum(np.abs(np.fft.rfft(x16k[i * n:(i + 1) * n] * np.hanning(n)))[banda] ** 2)
                  for i in range(trozos)])
    fondo = np.median(e) + 1e-12
    activo = e > umbral_rel * fondo
    inicios = [i for i in range(1, trozos) if activo[i] and not activo[i - 1]]
    res = []
    for i in inicios:                                           # juntar inicios a <0.3 s
        if not res or i * n / SR_VAD - res[-1] > 0.3:
            res.append(i * n / SR_VAD)
    return res


FREC_ECO = 2500          # lejos de los picos del ventilador (~210 y ~1080 Hz)


async def cmd_eco(cfg: dict, args) -> int:
    conn, pista = await conectar(cfg)
    t_con = time.monotonic()
    trozos: list[np.ndarray] = []
    t_primer = [None]
    import av
    res = av.AudioResampler(format="flt", layout="mono", rate=SR_VAD)

    async def al_recibir(frame):
        if t_primer[0] is None:
            t_primer[0] = time.monotonic()
        trozos.extend(f.to_ndarray().reshape(-1).copy() for f in res.resample(frame))

    conn.audio.add_track_callback(al_recibir)
    conn.audio.switchAudioChannel(True)
    envios = []
    try:
        await asyncio.sleep(calentamiento_restante(pista, cfg, t_con) + 1.0)
        print(f"relleno de silencios: {cfg['robot'].get('ruido_fondo_dbfs')} dBFS; hueco {args.hueco} s")
        for _ in range(args.pitidos):
            pcm = mono_a_robot(tono(FREC_ECO, 0.3, amplitud=0.5), SR_ROBOT)
            fut = pista.enqueue_pcm(pcm)
            # el futuro acaba al mandar la ULTIMA muestra: el inicio es 0.3 s antes
            await fut
            envios.append(time.monotonic() - 0.3)
            await asyncio.sleep(args.hueco)
        await asyncio.sleep(args.cola)
    finally:
        conn.audio.switchAudioChannel(False)
        await conn.disconnect()
    if not trozos or t_primer[0] is None:
        print("[x] no ha llegado audio del micro")
        return 1
    x = np.concatenate(trozos).astype(np.float32)
    # instante de cada muestra = t_primer + indice / 16000 (supone flujo continuo)
    oidos = [t_primer[0] + s for s in buscar_pitidos(x, FREC_ECO)]
    print(f"\nmicro: {len(x) / SR_VAD:.1f} s recibidos; "
          f"recibidos/tiempo real = {len(x) / SR_VAD / (time.monotonic() - t_primer[0]):.2f}")
    print(f"pitidos enviados (s desde el 1er trozo de micro): {[round(e - t_primer[0], 2) for e in envios]}")
    print(f"pitidos oidos en el micro:                        {[round(o - t_primer[0], 2) for o in oidos]}")
    lat = []
    for e in envios:
        cand = [o - e for o in oidos if -0.5 < o - e < 15]
        lat.append(round(min(cand), 2) if cand else None)
    print(f"retardo altavoz->micro por pitido (s): {lat}")
    d = carpeta_run("eco")
    guardar_wav(d / "micro_eco_16k.wav", np.clip(x * 32767, -32768, 32767).astype(np.int16), SR_VAD, 1)
    escribir_manifest(d, "eco", {}, {"envios_s": [e - t_primer[0] for e in envios],
                                     "oidos_s": [o - t_primer[0] for o in oidos], "retardo_s": lat})
    print(f"WAV: {(d / 'micro_eco_16k.wav').relative_to(RAIZ)}")
    return 0


# ===========================================================================
# chat
# ===========================================================================
class Chat:
    def __init__(self, cfg: dict, oido: Oido, voz: Voz, conv, pista, log_csv: Path | None) -> None:
        self.cfg, self.oido, self.voz, self.conv, self.pista = cfg, oido, voz, conv, pista
        self.cola_s = float(cfg["eco"].get("cola_s", 0.8))
        self.silencio_s = float(cfg["vad"].get("silencio_fin_ms", 500)) / 1000
        self.escuchando = False
        self.resampler = None
        self.log_csv = log_csv
        self.turnos = 0
        # Todo el micro (16 kHz s16) y cada frase enviada: para comprobar con el
        # eco que el robot la ha reproducido de verdad (a ratos no lo hace).
        self.mic: list[np.ndarray] = []
        self.mic_n = 0
        self.t_mic0: float | None = None
        self.frases: list[dict] = []
        self.umbral_eco_db = float(cfg["eco"].get("umbral_oido_db", 6.0))

    def empezar_a_escuchar(self) -> None:
        self.oido.reiniciar()
        self.escuchando = True
        print("\n[escuchando...]", flush=True)

    async def al_recibir(self, frame) -> None:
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
        # Medio duplex: mientras piensa o habla, el micro no cuenta para el VAD
        # (no se oye a si mismo), aunque se sigue guardando para el eco.
        if not self.escuchando:
            return
        for frase in self.oido.meter(x):
            self.escuchando = False
            asyncio.get_running_loop().create_task(self.turno(frase, time.monotonic()))
            break

    def comprobar_eco(self, frases_turno: list[dict]) -> int:
        """¿Ha sonado cada frase? Mira el micro del robot (que oye su altavoz).
        Avisa en pantalla de las que no y devuelve cuantas."""
        from audio import eco_por_frase
        if self.t_mic0 is None or not frases_turno:
            return 0
        ventana = 120 * SR_VAD                              # ultimos 2 min bastan
        mic = np.concatenate(self.mic)[-ventana:].astype(np.float32) / 32768
        t_ini_mic = self.t_mic0 + (self.mic_n - len(mic)) / SR_VAD
        pares = [(f["t_enviado"] - f["dur"] - t_ini_mic, f["dur"]) for f in frases_turno if "t_enviado" in f]
        dbs = eco_por_frase(mic, pares)
        malas = [i for i, d in enumerate(dbs) if not d >= self.umbral_eco_db]
        for f, d in zip(frases_turno, dbs):
            f["eco_db"] = d
            f["t_rel_s"] = f.get("t_enviado", 0) - f["dur"] - self.t_mic0
            self.frases.append(f)
        if malas:
            print(f"       [!] el robot NO ha reproducido {len(malas)} de {len(dbs)} frases "
                  f"(eco {', '.join(f'{dbs[i]:+.0f}' for i in malas)} dB; si suena, >= +{self.umbral_eco_db:.0f})",
                  flush=True)
        return len(malas)

    def guardar(self, d: Path) -> None:
        if self.mic:
            guardar_wav(d / "micro_16k.wav", np.concatenate(self.mic), SR_VAD, 1)
        (d / "frases_eco.json").write_text(json.dumps(
            [{k: (float(v) if isinstance(v, (float, np.floating)) else v) for k, v in f.items()}
             for f in self.frases], indent=1))

    async def turno(self, frase: np.ndarray, t_corte: float) -> None:
        loop = asyncio.get_running_loop()
        t_fin_voz = t_corte - self.silencio_s          # cuando dejaste de hablar (aprox.)
        try:
            texto = await loop.run_in_executor(None, self.oido.transcribir, frase)
            t_texto = time.monotonic()
            if not texto:
                print(f"  (nada claro en {len(frase) / SR_VAD:.1f} s de audio)")
                return
            print(f"Tú:    {texto}", flush=True)
            frases_turno: list[dict] = []

            def encolar(pcm):
                info = {"dur": len(pcm) / 4 / SR_ROBOT}
                fu = self.pista.enqueue_pcm(pcm)
                fu.add_done_callback(lambda _f: info.__setitem__("t_enviado", time.monotonic()))
                frases_turno.append(info)
                return fu
            res = await hablar_respuesta(self.conv, self.voz, texto, encolar)
            lat = {"stt_s": t_texto - t_fin_voz,
                   "llm_primer_trozo_s": (res["t_primer_trozo"] or t_texto) - t_fin_voz,
                   "primer_audio_s": (res["t_primer_audio"] or t_texto) - t_fin_voz}
            print(f"Robot: {res['texto']}")
            print("       [latencia desde que callas: texto {stt_s:.2f} s | LLM {llm_primer_trozo_s:.2f} s"
                  " | audio enviado {primer_audio_s:.2f} s]".format(**lat), flush=True)
            await res["fin"]
            self.turnos += 1
            await asyncio.sleep(self.cola_s)               # que llegue el eco de la ultima frase
            no_oidas = self.comprobar_eco(frases_turno)
            if self.log_csv is not None:
                nuevo = not self.log_csv.exists()
                with self.log_csv.open("a", newline="") as f:
                    w = csv.writer(f)
                    if nuevo:
                        w.writerow(["hora", "duracion_frase_s", "tu", "robot", *lat.keys(),
                                    "busqueda", "frases", "frases_no_oidas"])
                    w.writerow([datetime.now().isoformat(timespec="seconds"),
                                f"{len(frase) / SR_VAD:.2f}", texto, res["texto"],
                                *(f"{v:.3f}" for v in lat.values()),
                                res.get("busqueda") or "", len(frases_turno), no_oidas])
        except Exception as e:
            print(f"  [!] error en el turno: {type(e).__name__}: {str(e)[:200]}", flush=True)
            # que no se quede mudo: lo dice y vuelve a escuchar
            try:
                pcm = await loop.run_in_executor(None, self.voz.sintetizar, ERROR_HABLADO)
                await self.pista.enqueue_pcm(pcm)
                await asyncio.sleep(self.cola_s)
            except Exception:
                pass
        finally:
            self.empezar_a_escuchar()


async def hablar_respuesta(conv, voz: Voz, texto: str, encolar) -> dict:
    """LLM en streaming -> frases -> TTS -> encolar(pcm) segun salen.

    Devuelve los tiempos y `fin`: un awaitable que acaba cuando la ultima
    muestra se ha enviado. La primera frase suena mientras el LLM sigue."""
    loop = asyncio.get_running_loop()
    cola: asyncio.Queue = asyncio.Queue()
    res = {"t_primer_trozo": None, "t_primer_audio": None, "texto": ""}
    futuros = []

    aviso = str((getattr(conv, "cfg_busqueda", None) or {}).get("aviso", "") or "")

    async def al_buscar(consulta: str):
        res["busqueda"] = consulta
        print(f"       (buscando en internet: «{consulta}»)", flush=True)
        if aviso:
            await cola.put(aviso)

    conv.al_buscar = al_buscar
    res["busqueda"] = None

    async def productor():
        buf, todo = "", []
        try:
            async for trozo in conv.responder(texto):
                if res["t_primer_trozo"] is None:
                    res["t_primer_trozo"] = time.monotonic()
                todo.append(trozo)
                buf += trozo
                frases, buf = trocear_frases(buf)
                for f in frases:
                    await cola.put(f)
            if buf.strip():
                await cola.put(buf.strip())
        finally:
            res["texto"] = limpiar_para_voz("".join(todo))
            await cola.put(None)

    async def consumidor():
        while (f := await cola.get()) is not None:
            f = limpiar_para_voz(f)
            if not f:
                continue
            pcm = await loop.run_in_executor(None, voz.sintetizar, f)
            if pcm:
                futuros.append(encolar(pcm))
                if res["t_primer_audio"] is None:
                    res["t_primer_audio"] = time.monotonic()

    await asyncio.gather(productor(), consumidor())

    async def fin():
        for fu in futuros:
            await fu
    res["fin"] = fin()
    return res


async def cmd_chat(cfg: dict, args) -> int:
    from llm import Conversacion
    conv = Conversacion(cfg["llm"])
    print(f"LLM: {conv.nombre()}")
    print("Cargando Whisper, VAD y voz...")
    t = time.monotonic()
    oido = Oido(cfg["vad"], cfg["whisper"])
    voz = Voz(cfg["tts"])
    print(f"  listo en {time.monotonic() - t:.1f} s ({oido.descripcion})")

    d = carpeta_run("chat")
    escribir_manifest(d, "chat", cfg, {"llm": conv.nombre()})
    conn, pista = await conectar(cfg)
    t_con = time.monotonic()
    chat = Chat(cfg, oido, voz, conv, pista, d / "turnos.csv")
    vigilar_audio_robot(conn, d / "estado_audio_robot.log", t_con)
    conn.audio.add_track_callback(chat.al_recibir)
    conn.audio.switchAudioChannel(True)
    try:
        espera = calentamiento_restante(pista, cfg, t_con)
        print(f"Conectado. Calentando el audio del robot {espera:.0f} s...")
        # mientras tanto, la conexion con el LLM (falla aqui si la clave no vale)
        t = time.monotonic()
        await conv.calentar()
        print(f"  LLM responde ({time.monotonic() - t:.2f} s)")
        await asyncio.sleep(calentamiento_restante(pista, cfg, t_con))
        saludo = args.saludo
        if saludo:
            await pista.enqueue_pcm(voz.sintetizar(saludo))
            await asyncio.sleep(chat.cola_s)
        print("Habla al robot (Ctrl+C para salir).")
        chat.empezar_a_escuchar()
        while True:
            await asyncio.sleep(1)
            if conn.pc is None or conn.pc.connectionState in ("failed", "closed"):
                print("[x] Conexion WebRTC perdida.")
                return 1
    finally:
        # Guardar ANTES de desconectar: con Ctrl+C la tarea esta cancelada y el
        # await de disconnect puede no volver (se perdia el micro, 2026-12-02).
        try:
            chat.guardar(d)
        except Exception as e:
            print(f"  [!] no he podido guardar el micro: {e}")
        try:
            conn.audio.switchAudioChannel(False)
        except Exception:
            pass
        await conn.disconnect()
        print(f"\n{chat.turnos} turnos. Registro: {(d / 'turnos.csv').relative_to(RAIZ)} "
              f"(+ micro_16k.wav, frases_eco.json, estado_audio_robot.log)")


# ===========================================================================
# local (sin robot)
# ===========================================================================
async def cmd_local(cfg: dict, args) -> int:
    from llm import Conversacion
    conv = Conversacion(cfg["llm"])
    t = time.monotonic()
    oido = Oido(cfg["vad"], cfg["whisper"])
    voz = Voz(cfg["tts"])
    print(f"LLM {conv.nombre()}; {oido.descripcion}; modelos cargados en {time.monotonic() - t:.1f} s")
    x = leer_wav_mono16k(Path(args.wav))
    # se le pasa como si llegara en directo, con silencio detras para cerrar la frase
    x = np.concatenate([x, np.zeros(SR_VAD, np.float32)])
    frases = oido.meter(x)
    print(f"VAD: {len(frases)} frase(s)")
    salida = []
    for frase in frases:
        t0 = time.monotonic()
        texto = oido.transcribir(frase)
        t1 = time.monotonic()
        print(f"Tú:    {texto!r}  (whisper {t1 - t0:.2f} s para {len(frase) / SR_VAD:.1f} s de audio)")
        if not texto:
            continue
        res = await hablar_respuesta(conv, voz, texto, lambda pcm: (salida.append(pcm), asyncio.sleep(0))[1])
        await res["fin"]
        print(f"Robot: {res['texto']}")
        print(f"       LLM primer trozo {res['t_primer_trozo'] - t1:.2f} s, primer audio "
              f"{res['t_primer_audio'] - t1:.2f} s (desde el texto)")
    if salida:
        pcm = np.frombuffer(b"".join(salida), dtype=np.int16)
        guardar_wav(Path(args.salida), pcm, SR_ROBOT, 2)
        print(f"Respuesta en {args.salida}")
    return 0


# ===========================================================================
# diagnostico: ¿llega al altavoz lo que se encola? (sin persona)
# ===========================================================================
async def cmd_diagnostico(cfg: dict, args) -> int:
    """Hace preguntas ESCRITAS (con busqueda si toca), las contesta por el
    altavoz y graba el micro del robot a la vez. Por cada trozo de audio
    encolado dice si el micro lo oyo, y mide los huecos en el envio de tramas
    (recv de la pista) y los bloqueos del bucle asyncio."""
    import av
    from llm import Conversacion
    conv = Conversacion(cfg["llm"])
    voz = Voz(cfg["tts"])
    conn, pista = await conectar(cfg)
    t_con = time.monotonic()

    # tramas enviadas: instante de cada recv
    tramas: list[float] = []
    recv_original = pista.recv

    async def recv_medido():
        fr = await recv_original()
        tramas.append(time.monotonic())
        return fr
    pista.recv = recv_medido

    # bucle bloqueado: un latido cada 20 ms
    retrasos: list[tuple[float, float]] = []

    async def latido():
        while True:
            t = time.monotonic()
            await asyncio.sleep(0.02)
            r = time.monotonic() - t - 0.02
            if r > 0.1:
                retrasos.append((t, r))

    # micro
    mic: list[np.ndarray] = []
    t_mic0 = [None]
    res_mic = av.AudioResampler(format="flt", layout="mono", rate=SR_VAD)

    async def al_recibir(frame):
        if t_mic0[0] is None:
            t_mic0[0] = time.monotonic()
        mic.extend(f.to_ndarray().reshape(-1).copy() for f in res_mic.resample(frame))

    d = carpeta_run("diagnostico")
    vigilar_audio_robot(conn, d / "estado_audio_robot.log", t_con)
    conn.audio.add_track_callback(al_recibir)
    conn.audio.switchAudioChannel(True)
    tarea_latido = asyncio.get_running_loop().create_task(latido())
    trozos: list[dict] = []
    try:
        await conv.calentar()
        await asyncio.sleep(calentamiento_restante(pista, cfg, t_con) + 0.5)
        for q in args.preguntas:
            print(f"\nP: {q}", flush=True)

            def encolar(pcm, q=q):
                info = {"pregunta": q, "t_encolado": time.monotonic(),
                        "dur": len(pcm) / 4 / SR_ROBOT, "cola_previa_s": None}
                fu = pista.enqueue_pcm(pcm)
                fu.add_done_callback(lambda _f, info=info: info.__setitem__("t_enviado", time.monotonic()))
                trozos.append(info)
                return fu
            res = await hablar_respuesta(conv, voz, q, encolar)
            await res["fin"]
            print(f"R: {res['texto']}  (busqueda: {res.get('busqueda')})", flush=True)
            await asyncio.sleep(2.0)
    finally:
        tarea_latido.cancel()
        conn.audio.switchAudioChannel(False)
        await conn.disconnect()

    x = np.concatenate(mic).astype(np.float32) if mic else np.zeros(1, np.float32)
    n = 320                                                  # 20 ms
    env = np.array([np.sqrt(np.mean(x[i * n:(i + 1) * n] ** 2)) for i in range(len(x) // n)])
    fondo = float(np.percentile(env, 20)) + 1e-9          # no la mediana: puede ser casi todo voz
    print(f"\nfondo del micro rms {fondo * 32768:.0f}")
    print("trozo | encolado -> enviado | dur | micro (dB sobre fondo, percentil 75 en su ventana)")
    for k in trozos:
        if "t_enviado" not in k:
            print(f"  {k['pregunta'][:30]!r}: NO SE TERMINO DE ENVIAR")
            continue
        ini = k["t_enviado"] - k["dur"] + 0.38 - t_mic0[0]   # +0.38 s altavoz->micro (medido)
        a, b = int(ini * 50), int((ini + k["dur"]) * 50)
        seg = env[max(a, 0):max(b, 0)]
        db = 20 * np.log10(np.percentile(seg, 75) / fondo) if len(seg) else float("nan")
        k["db"] = db
        print(f"  {k['pregunta'][:30]!r:34} {k['t_encolado'] - t_mic0[0]:6.1f} -> {k['t_enviado'] - t_mic0[0]:6.1f} s"
              f" | {k['dur']:4.1f} s | {db:+5.1f} dB {'OIDO' if db > 6 else '<<< NO SE OYE'}")
    t = np.array(tramas)
    huecos = [(a - t_mic0[0], b - a) for a, b in zip(t[:-1], t[1:]) if b - a > 0.06]
    print(f"\ntramas enviadas: {len(t)}; huecos > 60 ms entre tramas: {len(huecos)}")
    for h in huecos[:15]:
        print(f"  a los {h[0]:6.1f} s: {h[1] * 1000:.0f} ms sin enviar")
    print(f"bucle asyncio bloqueado > 100 ms: {len(retrasos)} veces")
    for t0, r in retrasos[:15]:
        print(f"  a los {t0 - t_mic0[0]:6.1f} s: {r * 1000:.0f} ms")
    guardar_wav(d / "micro_16k.wav", np.clip(x * 32767, -32768, 32767).astype(np.int16), SR_VAD, 1)
    escribir_manifest(d, "diagnostico", {}, {
        "trozos": [{k2: (float(v) if isinstance(v, (float, np.floating)) else v) for k2, v in k.items()}
                   for k in trozos],
        "huecos_tramas": huecos, "bloqueos_bucle": [(t0 - t_mic0[0], r) for t0, r in retrasos]})
    print(f"WAV: {(d / 'micro_16k.wav').relative_to(RAIZ)}")
    return 0


# ===========================================================================
async def cmd_decir(cfg: dict, args) -> int:
    """Escribe y el robot lo dice (o contesta con el LLM si --llm). Util sin micro."""
    voz = Voz(cfg["tts"])
    conv = None
    if args.llm:
        from llm import Conversacion
        conv = Conversacion(cfg["llm"])
    conn, pista = await conectar(cfg)
    t_con = time.monotonic()
    try:
        await asyncio.sleep(calentamiento_restante(pista, cfg, t_con))
        loop = asyncio.get_running_loop()
        while True:
            linea = (await loop.run_in_executor(None, input, "\n> ")).strip()
            if linea in ("", "salir"):
                break
            if conv is None:
                await pista.enqueue_pcm(voz.sintetizar(linea))
            else:
                res = await hablar_respuesta(conv, voz, linea, pista.enqueue_pcm)
                print(f"Robot: {res['texto']}")
                await res["fin"]
    finally:
        await conn.disconnect()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="uc14: chat de voz con el Go2 (WebRTC)")
    p.add_argument("--config", type=Path, default=CONFIG)
    sub = p.add_subparsers(dest="orden", required=True)
    a = sub.add_parser("altavoz", help="pitido y frase de prueba por el altavoz")
    a.add_argument("--frase", default=None)
    m = sub.add_parser("micro", help="grabar el micro del robot a WAV")
    m.add_argument("-s", "--segundos", type=float, default=5.0)
    c = sub.add_parser("chat", help="chat de voz")
    c.add_argument("--saludo", default="Hola, ya te escucho.")
    lo = sub.add_parser("local", help="sin robot: WAV -> respuesta en WAV")
    lo.add_argument("--wav", required=True)
    lo.add_argument("--salida", default="respuesta.wav")
    ec = sub.add_parser("eco", help="mide el retardo altavoz->micro con pitidos (sin persona)")
    ec.add_argument("--pitidos", type=int, default=4)
    ec.add_argument("--cola", type=float, default=4.0)
    ec.add_argument("--hueco", type=float, default=3.7, help="silencio entre pitidos (s)")
    ec.add_argument("--ruido", default=None,
                    help="relleno de los silencios: dBFS (p.ej. -60) o 'ceros' (por defecto, el del yaml)")
    dg = sub.add_parser("diagnostico", help="preguntas escritas por el altavoz, grabando el micro")
    dg.add_argument("preguntas", nargs="+")
    de = sub.add_parser("decir", help="escribes y el robot lo dice")
    de.add_argument("--llm", action="store_true", help="que conteste el LLM en vez de repetir")
    args = p.parse_args(argv)

    cargar_env()
    cfg = cargar_cfg(args.config)
    if getattr(args, "ruido", None) is not None:
        cfg["robot"]["ruido_fondo_dbfs"] = None if args.ruido == "ceros" else float(args.ruido)
    orden = {"altavoz": cmd_altavoz, "micro": cmd_micro, "chat": cmd_chat,
             "local": cmd_local, "decir": cmd_decir, "eco": cmd_eco,
             "diagnostico": cmd_diagnostico}[args.orden]
    try:
        return asyncio.run(orden(cfg, args)) or 0
    except KeyboardInterrupt:
        print("\nSalgo.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
