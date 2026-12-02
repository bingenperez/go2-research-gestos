"""usecases/uc15_voice_commands/tests/test_uc15.py

Sin robot ni modelos (Whisper/piper/LLM se sustituyen). Corre con:
    ./usecases/uc15_voice_commands/mupi.sh test
(o dentro del contenedor: python3 usecases/uc15_voice_commands/tests/test_uc15.py)
"""
import asyncio
import copy
import sys
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent / "deploy"))

import mupi  # noqa: E402
from ordenes import (LEVANTAR, PARAR, SALUDAR, SENTAR, TUMBAR, es_nombre,  # noqa: E402
                     interpretar)
from postura import (DE_PIE, DESCONOCIDO, FRASES, SENTADO, TUMBADO, Cuerpo,  # noqa: E402
                     EstadoRobot, RobotSimulado, SalidaWebRTC, clasificar, codigo_respuesta)

CFG = mupi.cargar_cfg()


def cfg_rapida(max_s=300.0, previo=0.0, temp=70):
    """Esperas cortas para que las pruebas tarden poco."""
    c = copy.deepcopy(CFG)
    c["acciones"].update(espera_standup_s=0.1, espera_balance_s=0.05, espera_hello_s=0.1,
                         espera_stopmove_s=0.02, timeout_alto_s=2.0, estable_s=0.1,
                         timeout_estable_s=3.0, timeout_sit_s=3.0, timeout_standdown_s=3.0)
    c["vigilante"].update(max_s=max_s, aviso_previo_s=previo, temp_tumbar_c=temp)
    return c


def con_robot(inicial, prueba, escala=0.15, **kw):
    """Corre `prueba(cuerpo, sim, dichos)` con un robot simulado."""
    async def correr():
        cfg = cfg_rapida(**kw)
        estado = EstadoRobot(cfg["estado"])
        sim = RobotSimulado(estado, inicial=inicial, escala=escala, log=lambda *_: None)
        sim.arrancar()
        dichos = []

        async def decir(t):
            dichos.append(t)
        cuerpo = Cuerpo(sim, estado, cfg, decir=decir, log=lambda *_: None)
        await asyncio.sleep(0.05)
        try:
            await prueba(cuerpo, sim, dichos)
        finally:
            await cuerpo.cerrar(tumbar=False)
            sim.parar()
    asyncio.run(correr())


async def acabar(cuerpo):
    if cuerpo.tarea is not None:
        await asyncio.wait({cuerpo.tarea}, timeout=10)


# ===========================================================================
# ordenes.py
# ===========================================================================
def test_nombre_variantes():
    for p in ["mupi", "mupy", "lupi", "mopi", "moopy", "muppi", "mupii", "nupi", "bupi", "mupie"[:4]]:
        assert es_nombre(p), p
    for p in ["lupa", "mapa", "sopa", "papi", "muy", "pipi", "mira", "mono", "pues", "para", "hola"]:
        assert not es_nombre(p), p


def test_interpretar_ordenes():
    casos = {
        "Hola Mupi.": [SALUDAR],
        "Hola, Mupy.": [SALUDAR],
        "Buenos días, Lupi.": [SALUDAR],
        "Siéntate.": [SENTAR],
        "Mopi, siéntate, por favor.": [SENTAR],
        "Levántate.": [LEVANTAR],
        "Ponte de pie.": [LEVANTAR],
        "Arriba, Mupi.": [LEVANTAR],
        "Túmbate.": [TUMBAR],
        "Échate.": [TUMBAR],
        "¡Para!": [PARAR],
        "Para, para, para.": [PARAR],
        "Quieto.": [PARAR],
        "Stop.": [PARAR],
        "Mupi, alto.": [PARAR],
        "Mupi, levántate y saluda.": [LEVANTAR, SALUDAR],
        "Siéntate y para.": [PARAR],                      # parar gana
        "Devántate.": [LEVANTAR],                         # una letra mal
        "Kieto Mupi.": [PARAR],
        "Hola Muppie.": [SALUDAR],
        "¿Te levantaste?": [],                            # pasado: no
        "Levantarte cuesta.": [],                         # infinitivo: no
        # conversacion: nada
        "Hola.": [],
        "¿Qué hay para comer hoy?": [],
        "Habla más alto.": [],
        "¿Cómo se dice túmbate en inglés en una frase larga?": [],
        "No te sientes.": [],
        "La lupa está en la mesa.": [],
        "Mira abajo.": [],
    }
    for texto, esperado in casos.items():
        assert interpretar(texto).ordenes == esperado, (texto, interpretar(texto).ordenes)


def test_que_va_al_llm():
    assert not interpretar("Hola Mupi").para_llm
    assert not interpretar("Siéntate").para_llm
    assert interpretar("Hola Mupi, ¿qué tiempo hace mañana en Bilbao?").para_llm
    assert interpretar("Mupi, siéntate y cuéntame un chiste").para_llm
    assert interpretar("¿Qué hora es?").para_llm
    assert interpretar("Hola").para_llm


# ===========================================================================
# config
# ===========================================================================
def test_config_mezcla_uc14():
    assert "Mupi" in CFG["llm"]["sistema"]
    assert CFG["llm"]["modelo_gemini"]                        # viene de uc14
    assert CFG["vad"]["silencio_fin_ms"] == 500               # viene de uc14
    assert CFG["whisper"]["modelo"] == "small" and CFG["whisper"]["pista_nombre"] == "Mupi"
    assert "base" not in CFG


def test_clasificar_alturas_uc10():
    r = CFG["estado"]["rangos_altura"]
    assert clasificar(0.070, r) == TUMBADO
    assert clasificar(0.228, r) == SENTADO
    assert clasificar(0.315, r) == DE_PIE
    assert clasificar(0.16, r) == DESCONOCIDO                 # en transicion


# ===========================================================================
# postura.py con robot simulado
# ===========================================================================
def test_levantar_desde_tumbado_y_sentado():
    async def p(cuerpo, sim, dichos):
        assert await cuerpo.ordenar([LEVANTAR]) == FRASES["levantar"]
        await acabar(cuerpo)
        assert cuerpo.postura() == DE_PIE
        assert sim.llamadas == ["StandUp", "BalanceStand"]
    con_robot(TUMBADO, p)

    async def q(cuerpo, sim, dichos):
        await cuerpo.ordenar([LEVANTAR])
        await acabar(cuerpo)
        assert cuerpo.postura() == DE_PIE and sim.llamadas == ["RiseSit"]
    con_robot(SENTADO, q)


def test_sentar_y_tumbar():
    async def p(cuerpo, sim, dichos):
        assert await cuerpo.ordenar([SENTAR]) == FRASES["sentar"]
        await acabar(cuerpo)
        assert cuerpo.postura() == SENTADO
        # tumbarse sentado: antes RiseSit (StandDown sentado no es seguro, uc10)
        assert await cuerpo.ordenar([TUMBAR]) == FRASES["tumbar"]
        await acabar(cuerpo)
        assert cuerpo.postura() == TUMBADO
        assert sim.llamadas == ["Sit", "RiseSit", "StopMove", "StandDown"]
        assert dichos == []                                   # sin fallos
    con_robot(DE_PIE, p)


def test_sentar_desde_tumbado_se_levanta_antes():
    async def p(cuerpo, sim, dichos):
        assert await cuerpo.ordenar([SENTAR]) == FRASES["sentar_desde_tumbado"]
        await acabar(cuerpo)
        assert cuerpo.postura() == SENTADO
        assert sim.llamadas == ["StandUp", "BalanceStand", "Sit"]
    con_robot(TUMBADO, p)


def test_saludar_desde_tumbado():
    async def p(cuerpo, sim, dichos):
        assert await cuerpo.ordenar([SALUDAR]) == FRASES["saludar_levantar"]
        await acabar(cuerpo)
        assert sim.llamadas == ["StandUp", "BalanceStand", "Hello"]
        assert cuerpo.postura() == DE_PIE and dichos == []
    con_robot(TUMBADO, p)


def test_ya_esta_no_hace_nada():
    async def p(cuerpo, sim, dichos):
        assert await cuerpo.ordenar([TUMBAR]) == FRASES["ya_tumbado"]
        assert not cuerpo.ocupado and sim.llamadas == []
    con_robot(TUMBADO, p)

    async def q(cuerpo, sim, dichos):
        assert await cuerpo.ordenar([SENTAR]) == FRASES["ya_sentado"]
        assert sim.llamadas == []
    con_robot(SENTADO, q)


def test_ocupado_rechaza_otra_orden():
    async def p(cuerpo, sim, dichos):
        await cuerpo.ordenar([LEVANTAR])
        assert await cuerpo.ordenar([SENTAR]) == FRASES["ocupado"]
        await acabar(cuerpo)
        assert sim.llamadas == ["StandUp", "BalanceStand"]
    con_robot(TUMBADO, p)


def test_parar_corta_la_secuencia():
    async def p(cuerpo, sim, dichos):
        await cuerpo.ordenar([LEVANTAR, SALUDAR])
        await asyncio.sleep(0.05)                             # en pleno StandUp
        assert cuerpo.ocupado
        assert await cuerpo.ordenar([PARAR]) == FRASES["parar"]
        assert not cuerpo.ocupado
        await asyncio.sleep(0.5)
        assert "Hello" not in sim.llamadas and "BalanceStand" not in sim.llamadas
        assert sim.llamadas[-1] == "StopMove"
    con_robot(TUMBADO, p, escala=1.0)


def test_sin_estado_no_se_mueve():
    async def p():
        cfg = cfg_rapida()
        estado = EstadoRobot(cfg["estado"])                   # nunca llega nada
        sim = RobotSimulado(estado, log=lambda *_: None)      # sin arrancar
        cuerpo = Cuerpo(sim, estado, cfg, log=lambda *_: None)
        assert cuerpo.postura() == DESCONOCIDO
        assert await cuerpo.ordenar([LEVANTAR]) == FRASES["desconocido"]
        assert await cuerpo.ordenar([TUMBAR]) == FRASES["desconocido"]
        assert sim.llamadas == [] and not cuerpo.ocupado
    asyncio.run(p())


def test_solo_lista_blanca():
    async def p(cuerpo, sim, dichos):
        for malo in ("Move", "Damp", "FrontFlip"):
            try:
                await sim.llamar(malo)
                assert False, malo
            except ValueError:
                pass
    con_robot(TUMBADO, p)


def test_vigilante_tumba_tras_tiempo_de_pie():
    async def p(cuerpo, sim, dichos):
        cuerpo.arrancar_vigilante()
        await asyncio.sleep(2.0)
        assert cuerpo.postura() == TUMBADO
        assert FRASES["aviso_tiempo"] in dichos
        assert any(d.startswith("Si no me decís nada") for d in dichos)
        assert sim.llamadas == ["StopMove", "StandDown"]
        assert cuerpo.historial[-1]["motivo"] == "tiempo"
    con_robot(DE_PIE, p, max_s=1.0, previo=0.5)


def test_vigilante_cuenta_desde_la_ultima_orden():
    async def p(cuerpo, sim, dichos):
        cuerpo.arrancar_vigilante()
        await asyncio.sleep(0.9)
        await cuerpo.ordenar([LEVANTAR])                      # ya de pie: igual cuenta como orden
        await asyncio.sleep(0.9)
        assert cuerpo.postura() == DE_PIE and sim.llamadas == []
    con_robot(DE_PIE, p, max_s=1.5)


def test_vigilante_temperatura():
    async def p(cuerpo, sim, dichos):
        sim.temp = 80.0
        await asyncio.sleep(0.1)
        cuerpo.arrancar_vigilante()
        await asyncio.sleep(1.5)
        assert cuerpo.postura() == TUMBADO and FRASES["aviso_temp"] in dichos
        # caliente: no se vuelve a levantar
        assert await cuerpo.ordenar([LEVANTAR]) == FRASES["caliente"]
        assert not cuerpo.ocupado
    con_robot(DE_PIE, p, temp=70)


def test_cerrar_tumba():
    async def p():
        cfg = cfg_rapida()
        estado = EstadoRobot(cfg["estado"])
        sim = RobotSimulado(estado, inicial=SENTADO, escala=0.15, log=lambda *_: None)
        sim.arrancar()
        cuerpo = Cuerpo(sim, estado, cfg, log=lambda *_: None)
        await asyncio.sleep(0.05)
        assert await cuerpo.cerrar(tumbar=True) == TUMBADO
        assert sim.llamadas == ["RiseSit", "StopMove", "StandDown"]
        sim.parar()
    asyncio.run(p())


# ===========================================================================
# WebRTC (conexion falsa)
# ===========================================================================
class PubSubFalso:
    def __init__(self, respuesta=None, colgar=False):
        self.enviados, self.subs = [], {}
        self.respuesta, self.colgar = respuesta, colgar

    async def publish_request_new(self, tema, opciones):
        self.enviados.append((tema, opciones))
        if self.colgar:
            await asyncio.sleep(10)
        return self.respuesta

    def subscribe(self, tema, cb):
        self.subs[tema] = cb


def conn_falsa(ps):
    class C:
        pass
    c = C()
    c.datachannel = C()
    c.datachannel.pub_sub = ps
    return c


def test_salida_webrtc():
    async def p():
        ps = PubSubFalso({"data": {"header": {"status": {"code": 0}}}})
        s = SalidaWebRTC(conn_falsa(ps), log=lambda *_: None)
        assert await s.llamar("Sit") == 0
        assert ps.enviados == [("rt/api/sport/request", {"api_id": 1009})]
        assert await s.llamar("Hello") == 0 and ps.enviados[-1][1] == {"api_id": 1016}
        try:
            await s.llamar("Move")
            assert False
        except ValueError:
            pass
        lenta = SalidaWebRTC(conn_falsa(PubSubFalso(colgar=True)), timeout_s=0.1, log=lambda *_: None)
        assert await lenta.llamar("StopMove") is None
    asyncio.run(p())
    assert codigo_respuesta({"data": {"header": {"status": {"code": 3104}}}}) == 3104
    assert codigo_respuesta(None) == 0


def test_estado_desde_mensajes():
    e = EstadoRobot(CFG["estado"])
    assert e.postura() == DESCONOCIDO
    e.al_estado({"topic": "rt/lf/sportmodestate", "data": {"mode": 0, "body_height": 0.228}})
    assert e.postura() == SENTADO and e.mode == 0
    e.al_lowstate({"data": {"motor_state": [{"temperature": t} for t in [30, 45, 38] + [33] * 17]}})
    assert e.temperatura() == 45.0                            # solo los 12 primeros
    e.al_estado({"data": "basura"})
    assert e.postura() == SENTADO
    ps = PubSubFalso()
    from postura import suscribir
    suscribir(conn_falsa(ps), e)
    assert set(ps.subs) == {"rt/lf/sportmodestate", "rt/lf/lowstate"}


# ===========================================================================
# Turno del chat (Whisper, piper, LLM y altavoz falsos)
# ===========================================================================
class Falso:
    pass


def chat_falso(texto, cuerpo):
    ch = mupi.ChatMupi.__new__(mupi.ChatMupi)
    ch.cola_s, ch.silencio_s, ch.escuchando, ch.hablando = 0.0, 0.5, False, 0
    ch.log_csv, ch.turnos, ch.cuerpo = None, 0, cuerpo
    ch.mic, ch.mic_n, ch.t_mic0, ch.frases, ch.umbral_eco_db = [], 0, None, [], 6.0
    ch.oido = Falso()
    ch.oido.transcribir = lambda x: texto
    ch.oido.reiniciar = lambda: None
    ch.voz = Falso()
    ch.dichos = []
    ch.voz.sintetizar = lambda t: (ch.dichos.append(t), b"\0" * 400)[1]
    ch.pista = Falso()

    def enq(pcm):
        f = asyncio.get_running_loop().create_future()
        f.set_result(None)
        return f
    ch.pista.enqueue_pcm = enq
    ch.conv = Falso()
    ch.preguntas = []

    async def responder(t):
        ch.preguntas.append(t)
        yield "Hace sol en Bilbao."
    ch.conv.responder = responder
    ch.empezar_a_escuchar = lambda: setattr(ch, "escuchando", True)
    return ch


def turno(texto, inicial=DE_PIE):
    out = {}

    async def p(cuerpo, sim, dichos):
        ch = chat_falso(texto, cuerpo)
        await ch.turno(np.zeros(1600, np.float32), 0.0)
        await acabar(cuerpo)
        out.update(dichos=ch.dichos, preguntas=ch.preguntas, llamadas=list(sim.llamadas),
                   escuchando=ch.escuchando, postura=cuerpo.postura())
    con_robot(inicial, p)
    return out


def test_turno_orden_sin_llm():
    r = turno("Siéntate.")
    assert r["dichos"][0] == FRASES["sentar"] and r["preguntas"] == []
    assert r["llamadas"] == ["Sit"] and r["postura"] == SENTADO and r["escuchando"]


def test_turno_saludo_con_pregunta():
    r = turno("Hola Mupi, ¿qué tiempo hace hoy en Bilbao?")
    assert r["dichos"][0] == FRASES["saludar"]
    assert r["preguntas"] == ["Hola Mupi, ¿qué tiempo hace hoy en Bilbao?"]
    assert "Hello" in r["llamadas"]


def test_turno_conversacion_va_al_llm():
    r = turno("¿Qué hay para comer hoy?")
    assert r["llamadas"] == [] and len(r["preguntas"]) == 1


def test_turno_parar():
    r = turno("¡Quieto!")
    assert r["dichos"] == [FRASES["parar"]] and r["preguntas"] == []
    assert r["llamadas"] == ["StopMove"]


if __name__ == "__main__":
    fallos = 0
    for nombre, f in list(globals().items()):
        if nombre.startswith("test_"):
            try:
                f()
                print("ok  ", nombre)
            except Exception as e:
                fallos += 1
                print("FALLO", nombre, type(e).__name__, e)
    sys.exit(1 if fallos else 0)
