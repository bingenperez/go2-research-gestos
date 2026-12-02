"""usecases/uc15_voice_commands/tests/test_arranque.py

Arranque COMPLETO de `mupi.py chat` sin robot, con los modelos de verdad
(Whisper, VAD, piper) y una conexion WebRTC falsa detras de la que hay un
robot simulado:

    cmd_chat -> carga modelos -> "conecta" -> estado -> saludo -> escucha
    -> le llega por el "micro" la voz de piper diciendo «Siéntate»
    -> VAD -> Whisper -> orden -> Sit por el canal de datos -> SENTADO
    -> Ctrl+C (SIGINT de verdad) -> se tumba antes de desconectar

El LLM es falso (no gasta cuota ni necesita red). Necesita la imagen de voz:
    ./usecases/uc15_voice_commands/mupi.sh test
"""
import asyncio
import os
import signal
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent / "deploy"))

import mupi  # noqa: E402
from audio import SR_ROBOT  # noqa: E402
from postura import (DE_PIE, SENTADO, SPORT_API, TEMA_ESTADO, TEMA_LOWSTATE, TEMA_SPORT,  # noqa: E402
                     TUMBADO, EstadoRobot, RobotSimulado)

API_A_NOMBRE = {v: k for k, v in SPORT_API.items()}


class PubSubRobot:
    """Canal de datos falso: los comandos van a un RobotSimulado y su estado
    vuelve a quien se haya suscrito, con el formato de WebRTC."""

    def __init__(self, cfg):
        self.subs = {}
        self.estado_sim = EstadoRobot(cfg["estado"])
        self.sim = RobotSimulado(self.estado_sim, inicial=DE_PIE, escala=0.3, log=lambda *_: None)
        self.tarea = None

    def arrancar(self):
        self.sim.arrancar()
        self.tarea = asyncio.get_running_loop().create_task(self._emitir())

    async def _emitir(self):
        while True:
            await asyncio.sleep(0.05)                           # 20 Hz, como el robot
            if TEMA_ESTADO in self.subs:
                self.subs[TEMA_ESTADO]({"topic": TEMA_ESTADO,
                                        "data": {"mode": 0, "body_height": self.sim.altura}})
            if TEMA_LOWSTATE in self.subs:
                self.subs[TEMA_LOWSTATE]({"data": {"motor_state": [{"temperature": 35}] * 20}})

    def subscribe(self, tema, cb=None):
        self.subs[tema] = cb

    async def publish_request_new(self, tema, opciones):
        assert tema == TEMA_SPORT, tema
        await self.sim.llamar(API_A_NOMBRE[opciones["api_id"]])
        return {"data": {"header": {"status": {"code": 0}}}}


class PistaFalsa:
    def __init__(self):
        self.encolados = 0

    def enqueue_pcm(self, pcm):
        self.encolados += 1
        f = asyncio.get_running_loop().create_future()
        f.set_result(None)
        return f


class AudioFalso:
    def __init__(self):
        self.cb = None

    def add_track_callback(self, cb):
        self.cb = cb

    def switchAudioChannel(self, on):
        pass


class ConvFalsa:
    cfg_busqueda = {}

    def __init__(self, cfg):
        pass

    def nombre(self):
        return "LLM falso"

    async def calentar(self):
        pass

    async def responder(self, texto):
        yield "Respuesta de prueba."


def tramas(pcm_robot: bytes):
    """PCM 48 kHz s16 estereo -> tramas av de 20 ms, como las del micro."""
    import av
    x = np.frombuffer(pcm_robot, dtype=np.int16)
    n = 960 * 2
    for i in range(0, len(x) - n + 1, n):
        f = av.AudioFrame.from_ndarray(x[i:i + n].reshape(1, -1), format="s16", layout="stereo")
        f.sample_rate = SR_ROBOT
        yield f


def test_arranque_chat_con_orden_y_ctrl_c():
    cfg = mupi.cargar_cfg()
    cfg["robot"]["calentamiento_s"] = 0.5
    ps = PubSubRobot(cfg)
    audio = AudioFalso()
    pista = PistaFalsa()
    conn = SimpleNamespace(datachannel=SimpleNamespace(pub_sub=ps), audio=audio,
                           pc=SimpleNamespace(connectionState="connected"))

    async def disconnect():
        conn.pc.connectionState = "closed"
    conn.disconnect = disconnect

    async def conectar_falso(cfg_, con_altavoz=True):
        ps.arrancar()
        return conn, pista

    import llm
    mupi.uc14.conectar = conectar_falso
    llm.Conversacion = ConvFalsa
    exp = mupi.RAIZ / "experiments"
    exp.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="uc15_prueba_arranque_", dir=exp))   # se borra al final
    mupi.carpeta_run = lambda tag: tmp
    resultado = {}

    async def hablar_y_salir():
        while audio.cb is None or pista.encolados < 1:          # hasta el saludo
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        voz = mupi.uc14.Voz(cfg["tts"])
        frase = voz.sintetizar("Siéntate.")
        silencio = bytes(int(1.5 * SR_ROBOT) * 4)
        for f in tramas(bytes(int(0.3 * SR_ROBOT) * 4) + frase + silencio):
            await audio.cb(f)
            await asyncio.sleep(0.02)
        for _ in range(200):                                    # hasta 10 s
            if ps.sim.llamadas and ps.estado_sim.postura() == SENTADO:
                break
            await asyncio.sleep(0.05)
        resultado["tras_orden"] = (ps.estado_sim.postura(), list(ps.sim.llamadas))
        os.kill(os.getpid(), signal.SIGINT)                     # Ctrl+C de verdad

    async def todo():
        args = SimpleNamespace(si=True, saludo="Hola, soy Mupi.", max_s=None)
        tarea = asyncio.get_running_loop().create_task(hablar_y_salir())
        codigo = await mupi.cmd_chat(cfg, args)
        await tarea
        return codigo

    try:
        codigo = asyncio.run(todo())
        ps.sim.parar()
        hay_registros = (tmp / "turnos.csv").exists() and (tmp / "movimientos.csv").exists()
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    postura, llamadas = resultado["tras_orden"]
    print(f"   tras «Siéntate»: {postura}, llamadas {llamadas}")
    print(f"   al salir: {ps.estado_sim.postura()}, llamadas {ps.sim.llamadas}")
    assert codigo == 0
    assert postura == SENTADO and llamadas == ["Sit"], (postura, llamadas)
    # Ctrl+C: sentado -> RiseSit, StopMove, StandDown -> tumbado
    assert ps.sim.llamadas == ["Sit", "RiseSit", "StopMove", "StandDown"], ps.sim.llamadas
    assert ps.estado_sim.postura() == TUMBADO
    assert hay_registros


if __name__ == "__main__":
    try:
        test_arranque_chat_con_orden_y_ctrl_c()
        print("ok   test_arranque_chat_con_orden_y_ctrl_c")
        sys.exit(0)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("FALLO test_arranque_chat_con_orden_y_ctrl_c", type(e).__name__, e)
        sys.exit(1)
