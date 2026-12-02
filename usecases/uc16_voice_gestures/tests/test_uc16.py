"""usecases/uc16_voice_gestures/tests/test_uc16.py

Sin robot y SIN gastar Gemini: el cliente de Gemini es falso (devuelve
llamadas a herramientas y texto como el de verdad). La bateria contra el
Gemini real es aparte:  ./usecases/uc16_voice_gestures/mupi16.sh bateria

    ./usecases/uc16_voice_gestures/mupi16.sh test
"""
import asyncio
import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[2]
sys.path.insert(0, str(AQUI.parent / "deploy"))
os.environ.setdefault("GEMINI_API_KEY", "falsa-para-pruebas")   # el cliente se sustituye

import mupi16  # noqa: E402
from gestos_llm import ConversacionGestos  # noqa: E402
from google.genai import types  # noqa: E402

CFG = mupi16.cargar_cfg()


class Error429(Exception):
    code = 429


class Error503(Exception):
    code = 503


class GeminiFalso:
    """generate_content_stream falso. `guion(texto_usuario, contenidos, config)`
    devuelve la lista de Parts de esa vuelta. `fallos`: excepciones que se
    lanzan en las llamadas indicadas ({numero_de_llamada: excepcion})."""

    def __init__(self, guion, fallos=None):
        self.guion = guion
        self.fallos = dict(fallos or {})
        self.configs = []
        self.llamadas = 0
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content_stream=self._stream))

    async def _stream(self, model, contents, config):
        self.llamadas += 1
        self.ultimos_contenidos = list(contents)
        if self.llamadas in self.fallos:
            raise self.fallos[self.llamadas]
        self.configs.append(config)
        partes = self.guion(contents[-1], contents, config)

        async def gen():
            for p in partes:
                yield SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[p]))])
        return gen()


def herramientas(config) -> set:
    if not config.tools:
        return set()
    return {d.name for t in config.tools for d in t.function_declarations}


def llamada(nombre, **args):
    return types.Part(function_call=types.FunctionCall(name=nombre, args=args))


def guion_gestos(ultimo, contenidos, config):
    """Si el usuario pide echarse: llama a hacer_gesto; al recibir el
    resultado, contesta. Si no, solo texto."""
    p0 = ultimo.parts[0]
    if p0.function_response is not None:
        return [types.Part(text=f"Vale. ({p0.function_response.response['resultado']})")]
    texto = p0.text or ""
    if "echar" in texto and "hacer_gesto" in herramientas(config):
        return [llamada("hacer_gesto", gestos=["tumbarse"])]
    return [types.Part(text="Respuesta normal.")]


def conv_con(guion, al_gesto=True, fallos=None, **limite):
    cfg = dict(CFG["llm"], busqueda=dict(CFG["llm"]["busqueda"], activa=False),
               limite=dict(CFG["llm"]["limite"], **limite))
    conv = ConversacionGestos(cfg)
    conv._cliente = GeminiFalso(guion, fallos)
    pedidos = []

    async def gesto(ordenes):
        pedidos.append(ordenes)
        return "Vale, me tumbo."
    if al_gesto:
        conv.al_gesto = gesto
    return conv, pedidos


async def respuesta(conv, texto):
    return "".join([t async for t in conv.responder(texto)])


# ===========================================================================
def test_config_encadenada():
    assert "hacer_gesto" in CFG["llm"]["sistema"]               # uc16
    assert CFG["vigilante"]["max_s"] == 300                     # uc15
    assert CFG["whisper"]["modelo"] == "small"                  # uc14
    assert CFG["llm"]["max_tokens"] == 250 and "base" not in CFG


def test_peticion_libre_mueve_y_contesta():
    conv, pedidos = conv_con(guion_gestos)
    texto = asyncio.run(respuesta(conv, "¿Te puedes echar?"))
    assert pedidos == [["tumbar"]] and conv.gestos_turno == ["tumbar"]
    assert "me tumbo" in texto
    # 2 vueltas: la primera con la herramienta, la segunda contesta
    assert len(conv._cliente.configs) == 2
    assert "hacer_gesto" in herramientas(conv._cliente.configs[0])


def test_conversacion_no_mueve():
    conv, pedidos = conv_con(guion_gestos)
    assert asyncio.run(respuesta(conv, "Ayer me tumbé en el sofá")) == "Respuesta normal."
    assert pedidos == [] and conv.gestos_turno == []


def test_con_orden_exacta_la_herramienta_no_repite():
    """«Mupi, siéntate y ...» ya lo mueve uc15 en local. La herramienta sigue
    declarada (si no, Gemini escribia la llamada como texto), pero no mueve."""
    def guion(ultimo, contenidos, config):
        p0 = ultimo.parts[0]
        if p0.function_response is not None:
            return [types.Part(text=f"Ahí va. ({p0.function_response.response['resultado']})")]
        return [llamada("hacer_gesto", gestos=["sentarse"])]
    conv, pedidos = conv_con(guion)
    texto = asyncio.run(respuesta(conv, "Mupi, siéntate y cuéntame un chiste"))
    assert "hacer_gesto" in herramientas(conv._cliente.configs[0])
    assert pedidos == [] and conv.gestos_turno == []
    assert "Ya lo está haciendo" in texto


def test_restos_de_llamada_no_se_leen():
    from gestos_llm import limpiar_restos
    assert limpiar_restos('¡Hola! <tool_call>hacer_gesto(gesto="saludar")</tool_call>').strip() == "¡Hola!"
    assert limpiar_restos("Ahí voy. *hacer_gesto(sentarse)* Ya estoy.") == "Ahí voy.  Ya estoy."
    assert limpiar_restos("Me siento contigo.") == "Me siento contigo."

    def guion(ultimo, contenidos, config):
        return [types.Part(text="Vale. "), types.Part(text="<tool_call>hacer_gesto(gesto=\"saludar\")</tool_call>")]
    conv, pedidos = conv_con(guion)
    assert asyncio.run(respuesta(conv, "Hola")).strip() == "Vale."
    assert pedidos == []


def test_orden_a_otra_persona_no_es_exacta():
    from ordenes16 import interpretar, vocativo_ajeno
    assert interpretar("Ander, siéntate tú aquí.").ordenes == []
    assert interpretar("Túmbate en la hamaca, Laura.").ordenes == []
    assert interpretar("Ander, siéntate tú aquí.").para_llm             # decide Gemini
    for t, o in [("Siéntate, Mupi.", ["sentar"]), ("Túmbate, venga.", ["tumbar"]),
                 ("Levántate, Lupi.", ["levantar"]), ("Quieto, Ander.", ["parar"]),
                 ("Mupi, siéntate.", ["sentar"]), ("Hola, Mupi.", ["saludar"])]:
        assert interpretar(t).ordenes == o, (t, interpretar(t).ordenes)
    assert vocativo_ajeno("Siéntate, Mupi.") is None


def test_sin_cuerpo_no_hay_herramienta():
    conv, pedidos = conv_con(guion_gestos, al_gesto=False)
    asyncio.run(respuesta(conv, "¿Te puedes echar?"))
    assert "hacer_gesto" not in herramientas(conv._cliente.configs[0])


def test_gesto_desconocido_o_repetido_no_mueve():
    def guion(ultimo, contenidos, config):
        p0 = ultimo.parts[0]
        if p0.function_response is not None:
            n = sum(1 for c in contenidos if c.role == "model")
            if n == 1:                                          # insiste: otra llamada
                return [llamada("hacer_gesto", gestos=["sentarse"])]
            return [types.Part(text="Fin.")]
        return [llamada("hacer_gesto", gestos=["bailar", "andar"])]
    conv, pedidos = conv_con(guion)
    texto = asyncio.run(respuesta(conv, "¿Te echas?"))
    assert pedidos == []                                        # ni bailar/andar, ni el 2.º gesto
    assert texto == "Fin."
    # la ultima vuelta prohibe herramientas
    ult = conv._cliente.configs[-1]
    assert ult.tool_config.function_calling_config.mode == types.FunctionCallingConfigMode.NONE


def test_dos_gestos_en_orden():
    def guion(ultimo, contenidos, config):
        if ultimo.parts[0].function_response is not None:
            return [types.Part(text="Hecho.")]
        return [llamada("hacer_gesto", gestos=["levantarse", "saludar"])]
    conv, pedidos = conv_con(guion)
    asyncio.run(respuesta(conv, "Ponte en pie y dile hola a Laura"))
    assert pedidos == [["levantar", "saludar"]]


def test_texto_y_llamada_en_la_misma_vuelta():
    def guion(ultimo, contenidos, config):
        if ultimo.parts[0].function_response is not None:
            return [types.Part(text=" Ahí va el chiste.")]
        return [types.Part(text="¡Claro!"), llamada("hacer_gesto", gestos=["sentarse"])]
    conv, pedidos = conv_con(guion)
    assert asyncio.run(respuesta(conv, "Quiero que te sientes y me cuentes algo")) == "¡Claro! Ahí va el chiste."
    assert pedidos == [["sentar"]]


# ===========================================================================
# Cuota (429)
# ===========================================================================
MINUTO = Error429("429 RESOURCE_EXHAUSTED. Quota exceeded for metric: "
                  "generate_content_free_tier_requests, limit: 15. Please retry in 0.2s.")
DIA = Error429("429 RESOURCE_EXHAUSTED. Quota exceeded for metric: "
               "GenerateRequestsPerDayPerProjectPerModel-FreeTier, limit: 500")


def test_429_avisa_espera_y_reintenta():
    from gestos_llm import espera_pedida
    assert espera_pedida(MINUTO) == 0.2
    assert espera_pedida(Exception("{'retryDelay': '13s'}")) == 13.0
    conv, _ = conv_con(guion_gestos, fallos={1: MINUTO})
    trozos = asyncio.run(_trozos(conv, "Cuéntame algo"))
    assert trozos == ["Dame un momento. ", "Respuesta normal."]
    assert conv._cliente.llamadas == 2                     # 1 fallo + 1 bueno: sin reintentos rapidos
    assert conv.historial[-1][1] == "Respuesta normal."    # el aviso no va al historial


def test_429_dos_veces_un_solo_aviso_y_luego_falla():
    conv, _ = conv_con(guion_gestos, fallos={1: MINUTO, 2: MINUTO, 3: MINUTO}, reintentos_429=2)
    trozos = []
    try:
        asyncio.run(_trozos(conv, "Hola", trozos))
        assert False, "tenia que fallar tras 2 reintentos"
    except Error429:
        pass
    assert trozos == ["Dame un momento. "] and conv._cliente.llamadas == 3


def test_503_igual_que_429():
    """Gemini saturado (503 "high demand"): aviso, espera corta y reintento;
    sin los reintentos rapidos de uc14."""
    conv, _ = conv_con(guion_gestos, fallos={1: Error503("503 UNAVAILABLE high demand")},
                       espera_saturado_s=0.2)
    t0 = time.monotonic()
    trozos = asyncio.run(_trozos(conv, "Cuéntame algo"))
    assert trozos == ["Dame un momento. ", "Respuesta normal."]
    assert conv._cliente.llamadas == 2 and time.monotonic() - t0 >= 0.2


def test_error_de_red_reintento_rapido_como_uc14():
    class Red(Exception):
        pass
    Red.__name__ = "ServerDisconnectedError"
    conv, _ = conv_con(guion_gestos, fallos={1: Red("cortada")})
    assert asyncio.run(_trozos(conv, "Hola")) == ["Respuesta normal."]   # sin aviso


def test_tope_de_peticiones_de_la_sesion():
    conv, pedidos = conv_con(guion_gestos, max_peticiones_sesion=3)
    asyncio.run(respuesta(conv, "¿Te puedes echar?"))          # gesto: 2 peticiones
    asyncio.run(respuesta(conv, "Hola"))                       # 3
    assert conv.peticiones_total == 3 and conv._cliente.llamadas == 3
    texto = asyncio.run(respuesta(conv, "Cuéntame algo"))      # tope: no llama
    assert conv._cliente.llamadas == 3 and "Por hoy ya no puedo" in texto
    assert pedidos == [["tumbar"]]


def test_429_cuota_diaria_lo_dice_sin_reintentar():
    conv, _ = conv_con(guion_gestos, fallos={1: DIA})
    texto = asyncio.run(respuesta(conv, "Hola"))
    assert "Hoy ya he hablado demasiado" in texto and conv._cliente.llamadas == 1


def test_429_tras_el_gesto_no_lo_repite():
    """Gemini pide el gesto, y la 2a vuelta da 429: al reintentar, el gesto
    no se vuelve a hacer."""
    conv, pedidos = conv_con(guion_gestos, fallos={2: MINUTO})
    texto = asyncio.run(respuesta(conv, "¿Te puedes echar?"))
    assert pedidos == [["tumbar"]], pedidos
    assert texto.startswith("Dame un momento.")


def test_freno_propio_de_peticiones():
    conv, _ = conv_con(guion_gestos, peticiones_minuto=2)
    conv.ventana_s = 1.8
    t0 = time.monotonic()
    for _ in range(2):
        asyncio.run(respuesta(conv, "Hola"))
    assert time.monotonic() - t0 < 0.5
    trozos = asyncio.run(_trozos(conv, "Hola"))            # la 3a espera a que pase la ventana
    assert time.monotonic() - t0 >= 1.7
    assert trozos[0] == "Dame un momento. "


def test_aviso_suena_antes_de_esperar():
    """Por hablar_respuesta de uc14 (el troceo de frases): «Dame un momento»
    se sintetiza y se encola ANTES de la espera, no al final."""
    conv, _ = conv_con(guion_gestos, fallos={1: Error429("Please retry in 1.0s")})
    sintetizadas = []
    voz = SimpleNamespace(sintetizar=lambda t: (sintetizadas.append((t, time.monotonic())), b"x")[1])
    encolados = []

    def encolar(pcm):
        encolados.append(time.monotonic())
        f = asyncio.get_running_loop().create_future()
        f.set_result(None)
        return f

    async def p():
        t0 = time.monotonic()
        res = await mupi16.uc15.uc14.hablar_respuesta(conv, voz, "Cuéntame algo", encolar)
        await res["fin"]
        return t0
    t0 = asyncio.run(p())
    assert [t for t, _ in sintetizadas] == ["Dame un momento.", "Respuesta normal."]
    assert sintetizadas[0][1] - t0 < 0.5                   # el aviso, enseguida
    assert sintetizadas[1][1] - t0 >= 1.0                  # la respuesta, tras la espera


async def _trozos(conv, texto, out=None):
    out = [] if out is None else out
    async for t in conv.responder(texto):
        out.append(t)
    return out


def test_bateria_para_si_gemini_cae(capsys=None):
    """Lo que paso el 2026-12-02: todo 503. La bateria no da nada por bueno
    y para a los 3 errores seguidos (no gasta mas cuota)."""
    import io
    import contextlib

    class Caida(ConversacionGestos):
        def __init__(self, c):
            super().__init__(c)
            self._cliente = GeminiFalso(guion_gestos, {i: Error503("503 Service Unavailable") for i in range(1, 99)})
    original = mupi16.ConversacionGestos
    mupi16.ConversacionGestos = Caida
    exp = RAIZ / "experiments" / mupi16.USECASE
    antes = set(exp.glob("bateria_*.csv")) if exp.exists() else set()
    salida = io.StringIO()
    try:
        args = SimpleNamespace(busqueda=False, rpm=100, veces=1, corta=True, solo=None, pausa=0)
        with contextlib.redirect_stdout(salida):
            codigo = asyncio.run(mupi16.cmd_bateria(CFG, args))
    finally:
        mupi16.ConversacionGestos = original
        for f in set(exp.glob("bateria_*.csv")) - antes:
            f.unlink()
    out = salida.getvalue()
    assert codigo == 1
    assert "paro para no gastar cuota" in out
    assert out.count("ERR [") == 3 and "OK  [no]" not in out
    assert "Frases que NO deben moverlo:     0/0 bien" in out


# ===========================================================================
# Arreglos tras la prueba en el robot (2026-12-02)
# ===========================================================================
def limpiar_confirmacion():
    from ordenes16 import CONFIRMACION
    CONFIRMACION.pendiente = None
    CONFIRMACION._ultimo = None
    CONFIRMACION.sacar_resueltos()


def test_previo_600_ms():
    assert CFG["vad"]["previo_ms"] == 600 and CFG["vad"]["umbral"] == 0.5


def test_solo_el_nombre_no_gasta_gemini():
    limpiar_confirmacion()
    conv, _ = conv_con(guion_gestos)
    for t in ("Mupi", "¡Mupi! ¡Mupi! ¡Mupi!", "Mupi."):
        assert asyncio.run(respuesta(conv, t)) == "¿Sí? Dime."
    assert conv._cliente.llamadas == 0
    asyncio.run(respuesta(conv, "Hola Mupi, ¿qué tal?"))     # con algo mas, si va a Gemini
    assert conv._cliente.llamadas == 1


def test_historial_guarda_las_llamadas_de_verdad():
    """El turno con gesto queda en el historial con su function_call y su
    respuesta; antes solo quedaba el texto («Ya estoy tumbado...»)."""
    limpiar_confirmacion()
    conv, _ = conv_con(guion_gestos)
    asyncio.run(respuesta(conv, "¿Te puedes echar?"))
    asyncio.run(respuesta(conv, "¿Qué tal?"))
    # lo que se mando a Gemini en la ultima llamada
    ultimo = conv._cliente.ultimos_contenidos
    llamadas = [p.function_call.name for c in ultimo for p in c.parts if p.function_call]
    respuestas = [p.function_response.name for c in ultimo for p in c.parts if p.function_response]
    assert llamadas == ["hacer_gesto"] and respuestas == ["hacer_gesto"]
    assert ultimo[-1].parts[0].text == "¿Qué tal?"
    assert len(conv.historial_gemini) == 2


def test_historial_no_guarda_turnos_fallidos_y_recorta():
    limpiar_confirmacion()
    conv, _ = conv_con(guion_gestos, fallos={1: Exception("roto")})
    try:
        asyncio.run(respuesta(conv, "Hola"))
    except Exception:
        pass
    assert conv.historial_gemini == []
    conv.max_turnos = 3
    for i in range(5):
        asyncio.run(respuesta(conv, f"Frase {i}"))
    assert len(conv.historial_gemini) == 3


def guion_dudoso(ultimo, contenidos, config):
    p0 = ultimo.parts[0]
    if p0.function_response is not None:
        return [types.Part(text="NO DEBERIA LLAMARSE")]
    if "tengo" in (p0.text or "").lower():         # «¡Tumba Tengo!» (Whisper: «Tu ma tengo»...)
        return [llamada("proponer_gesto", gesto="tumbarse")]
    return [types.Part(text="Respuesta normal.")]


def test_gesto_dudoso_pregunta_y_no_se_mueve():
    limpiar_confirmacion()
    conv, pedidos = conv_con(guion_dudoso)
    texto = asyncio.run(respuesta(conv, "¡Tumba Tengo!"))
    assert texto == "¿Quieres que me tumbe?"
    assert pedidos == [] and conv._cliente.llamadas == 1        # sin 2a vuelta
    assert "proponer_gesto" in herramientas(conv._cliente.configs[0])


def test_gesto_dudoso_si_lo_hace_en_local():
    from ordenes16 import interpretar
    limpiar_confirmacion()
    conv, _ = conv_con(guion_dudoso)
    asyncio.run(respuesta(conv, "¡Tumba Tengo!"))
    r = interpretar("Sí, por favor")
    assert r.ordenes == ["tumbar"] and not r.para_llm            # lo hace uc15, sin Gemini
    # el siguiente turno con Gemini sabe como acabo
    asyncio.run(respuesta(conv, "¿Qué tal?"))
    textos = [p.text for c in conv._cliente.ultimos_contenidos for p in c.parts if p.text]
    assert "Sí, por favor" in textos and any("Hecho con hacer_gesto: tumbar" in t for t in textos)


def test_gesto_dudoso_no_no_lo_hace():
    from ordenes16 import NO_HAGO, interpretar
    limpiar_confirmacion()
    conv, pedidos = conv_con(guion_dudoso)
    asyncio.run(respuesta(conv, "¡Tumba Tengo!"))
    llamadas = conv._cliente.llamadas
    r = interpretar("No, déjalo")
    assert r.ordenes == [] and r.para_llm
    assert asyncio.run(respuesta(conv, "No, déjalo")) == NO_HAGO
    assert conv._cliente.llamadas == llamadas and pedidos == []  # sin Gemini, sin moverse


def test_gesto_dudoso_otra_cosa_lo_olvida_y_caduca():
    from ordenes16 import Confirmacion, interpretar
    limpiar_confirmacion()
    conv, _ = conv_con(guion_dudoso)
    asyncio.run(respuesta(conv, "¡Tumba Tengo!"))
    assert interpretar("¿Qué hora es?").ordenes == []
    assert interpretar("Sí").ordenes == []                       # ya no habia nada pendiente
    reloj = [0.0]
    c = Confirmacion(caduca_s=20, reloj=lambda: reloj[0])
    c.proponer("sentar")
    reloj[0] = 21.0
    assert c.resolver("Sí") is None                              # caducada


def test_no_propone_si_ya_hay_orden_o_gesto():
    limpiar_confirmacion()

    def guion(ultimo, contenidos, config):
        if ultimo.parts[0].function_response is not None:
            return [types.Part(text="Vale.")]
        return [llamada("proponer_gesto", gesto="sentarse")]
    conv, _ = conv_con(guion)
    texto = asyncio.run(respuesta(conv, "Mupi, siéntate y dime algo"))   # orden exacta: ya hecha
    from ordenes16 import CONFIRMACION
    assert CONFIRMACION.pendiente is None and "Quieres" not in texto


# ===========================================================================
# Una orden en cola (prueba en el robot del 2026-12-02: «Hola Mupi» mientras
# acababa de levantarse se rechazaba y Hello no se enviaba)
# ===========================================================================
def con_cuerpo16(inicial, prueba, rapido=True, **vig):
    """`prueba(cuerpo, sim, dichos)` con Cuerpo16 y robot simulado. rapido=False:
    los tiempos reales de la config (como en el robot)."""
    from cuerpo16 import Cuerpo16
    from postura import EstadoRobot, RobotSimulado
    import copy

    async def correr():
        cfg = copy.deepcopy(CFG)
        if rapido:
            cfg["acciones"].update(espera_standup_s=0.3, espera_balance_s=0.3, espera_hello_s=0.3,
                                   espera_stopmove_s=0.05, estable_s=0.2)
        cfg["vigilante"].update(vig)
        e = EstadoRobot(cfg["estado"])
        sim = RobotSimulado(e, inicial=inicial, escala=0.3 if rapido else 1.0, log=lambda *_: None)
        sim.arrancar()
        dichos = []

        async def decir(t):
            dichos.append(t)
        c = Cuerpo16(sim, e, cfg, decir=decir, log=lambda *_: None)
        await asyncio.sleep(0.1)
        try:
            await prueba(c, sim, dichos)
        finally:
            await c.cerrar(tumbar=False)
            sim.parar()
    asyncio.run(correr())


async def hasta_quieto(c, max_s=20):
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_s:
        if not c.ocupado and not c.cola and (c._siguiente is None or c._siguiente.done()):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("no acaba")


def test_cola_hola_mupi_al_acabar_de_levantarse_como_en_el_robot():
    """Lo de la sesion, con los tiempos reales: «Levántate» y a los 5 s
    (ya de pie, secuencia sin acabar) «Hola Mupi» -> Hello se envia al acabar."""
    from postura import DE_PIE

    async def p(c, sim, dichos):
        assert await c.ordenar(["levantar"]) == "Vale, me levanto."
        await asyncio.sleep(5.0)
        assert c.postura() == DE_PIE and c.ocupado               # como en la sesion
        assert await c.ordenar(["saludar"]) == "¡Hola! En cuanto termine, te saludo."
        assert "Hello" not in sim.llamadas
        await hasta_quieto(c)
        assert sim.llamadas == ["StandUp", "BalanceStand", "Hello"], sim.llamadas
        assert c.postura() == DE_PIE and dichos == []
        assert [h["ordenes"] for h in c.historial] == ["levantar", "saludar"]
    con_cuerpo16("TUMBADO", p, rapido=False)


def test_cola_la_ultima_sustituye():
    async def p(c, sim, dichos):
        await c.ordenar(["levantar"])
        assert await c.ordenar(["sentar"]) == "Vale, en cuanto termine."
        assert await c.ordenar(["saludar"]) == "¡Hola! En cuanto termine, te saludo."
        await hasta_quieto(c)
        assert sim.llamadas == ["StandUp", "BalanceStand", "Hello"]
    con_cuerpo16("TUMBADO", p)


def test_cola_para_la_vacia():
    async def p(c, sim, dichos):
        await c.ordenar(["levantar"])
        await asyncio.sleep(0.1)
        await c.ordenar(["sentar"])
        assert await c.ordenar(["parar"]) == "Quieto."
        await asyncio.sleep(1.5)
        assert "Sit" not in sim.llamadas and c.cola is None
        assert sim.llamadas[-1] == "StopMove"
    con_cuerpo16("TUMBADO", p)


def test_cola_se_descarta_si_falla_la_anterior():
    async def p(c, sim, dichos):
        original = sim.llamar

        async def standup_que_no_sube(nombre):
            if nombre == "StandUp":
                sim.llamadas.append(nombre)
                return 0                                         # contesta y no se mueve
            return await original(nombre)
        sim.llamar = standup_que_no_sube
        c.c["timeout_alto_s"] = 0.5
        await c.ordenar(["levantar"])
        await c.ordenar(["saludar"])
        await hasta_quieto(c)
        assert "Hello" not in sim.llamadas
        assert FRASES_FALLO in dichos
    con_cuerpo16("TUMBADO", p)


FRASES_FALLO = "No he podido hacerlo. Si hace falta, usad el mando."


def test_cola_ya_no_hace_falta_lo_dice():
    async def p(c, sim, dichos):
        await c.ordenar(["levantar"])
        await c.ordenar(["levantar"])                            # en cola; al acabar, ya de pie
        await hasta_quieto(c)
        assert sim.llamadas == ["StandUp", "BalanceStand"] and dichos == ["Ya estoy de pie."]
    con_cuerpo16("TUMBADO", p)


def test_cola_no_durante_el_vigilante():
    from postura import FRASES

    async def p(c, sim, dichos):
        c.arrancar_vigilante()
        for _ in range(100):                                     # hasta que empieza a tumbarlo
            if c.ocupado:
                break
            await asyncio.sleep(0.05)
        assert c.ocupado and c.que.startswith("tumbar(")
        assert await c.ordenar(["levantar"]) == FRASES["ocupado"]
        assert c.cola is None
    con_cuerpo16("DE_PIE", p, max_s=0.5, aviso_previo_s=0)


def test_cola_no_se_hace_tras_cerrar():
    async def p(c, sim, dichos):
        await c.ordenar(["levantar"])
        await c.ordenar(["sentar"])
        await c.cerrar(tumbar=False)
        await asyncio.sleep(1.5)
        assert "Sit" not in sim.llamadas
    con_cuerpo16("TUMBADO", p)


def test_cola_tambien_para_los_gestos_de_gemini():
    """al_gesto (Gemini) pasa por el mismo ordenar: tambien se guarda."""
    async def p(c, sim, dichos):
        await c.ordenar(["levantar"])
        conv, _ = conv_con(guion_gestos)
        conv.al_gesto = c.ordenar
        texto = await respuesta(conv, "Mupi, ¿te puedes echar ahora?")
        assert "en cuanto termine" in texto.lower()
        await hasta_quieto(c)
        assert sim.llamadas == ["StandUp", "BalanceStand", "StopMove", "StandDown"]
    limpiar_confirmacion()
    con_cuerpo16("TUMBADO", p)


# ===========================================================================
# Cierre a media altura (Ctrl+C a mitad de un movimiento)
# ===========================================================================
def _cierre_a_media_altura(clase, espera=5.0):
    """De TUMBADO, «levántate» y Ctrl+C (cerrar) a los 0,4 s, con el cuerpo a
    ~0,15 m (DESCONOCIDO). El robot simulado acaba el StandUp por su cuenta."""
    from postura import EstadoRobot, RobotSimulado
    import copy
    out = {}

    async def correr():
        cfg = copy.deepcopy(CFG)
        cfg["al_salir"]["espera_postura_s"] = espera
        e = EstadoRobot(cfg["estado"])
        sim = RobotSimulado(e, inicial="TUMBADO", escala=1.0, log=lambda *_: None)
        sim.arrancar()
        c = clase(sim, e, cfg, log=lambda *_: None)
        await asyncio.sleep(0.1)
        await c.ordenar(["levantar"])
        await asyncio.sleep(0.4)
        out["al_pulsar"] = c.postura()
        t0 = time.monotonic()
        out["final"] = await c.cerrar(tumbar=True)
        out["dur"] = time.monotonic() - t0
        out["llamadas"] = list(sim.llamadas)
        sim.parar()
    asyncio.run(correr())
    return out


def test_cierre_a_media_altura_espera_y_tumba():
    from cuerpo16 import Cuerpo16
    r = _cierre_a_media_altura(Cuerpo16)
    assert r["al_pulsar"] == "DESCONOCIDO", r
    assert r["llamadas"] == ["StandUp", "StopMove", "StandDown"], r
    assert r["final"] == "TUMBADO" and r["dur"] < 8


def test_cierre_a_media_altura_en_uc15_solo_avisaba():
    """Lo que hace uc15 (sin cambiar): no manda nada y lo deja a medias."""
    from postura import Cuerpo
    r = _cierre_a_media_altura(Cuerpo)
    assert r["al_pulsar"] == "DESCONOCIDO" and r["llamadas"] == ["StandUp"]


def test_cierre_tras_cortar_una_secuencia_espera_aunque_parezca_sentado():
    """Ctrl+C justo cuando, al levantarse, la altura pasa por la de «sentado»:
    no hay que mandar RiseSit, sino esperar a que acabe (de pie) y tumbarlo."""
    from cuerpo16 import Cuerpo16
    from postura import EstadoRobot, RobotSimulado
    import copy

    async def p():
        cfg = copy.deepcopy(CFG)
        e = EstadoRobot(cfg["estado"])
        sim = RobotSimulado(e, inicial="TUMBADO", escala=1.0, log=lambda *_: None)
        sim.arrancar()
        c = Cuerpo16(sim, e, cfg, log=lambda *_: None)
        await asyncio.sleep(0.1)
        await c.ordenar(["levantar"])
        for _ in range(100):                                     # hasta que «parece sentado»
            if c.postura() == "SENTADO":
                break
            await asyncio.sleep(0.01)
        assert c.postura() == "SENTADO"
        assert await c.cerrar(tumbar=True) == "TUMBADO"
        assert sim.llamadas == ["StandUp", "StopMove", "StandDown"], sim.llamadas
        sim.parar()
    asyncio.run(p())


def test_cierre_sin_estado_no_espera():
    from cuerpo16 import Cuerpo16
    from postura import EstadoRobot, RobotSimulado

    async def p():
        e = EstadoRobot(CFG["estado"])                          # nunca llega estado
        c = Cuerpo16(RobotSimulado(e, log=lambda *_: None), e, CFG, log=lambda *_: None)
        t0 = time.monotonic()
        assert await c.cerrar() == "DESCONOCIDO"
        assert time.monotonic() - t0 < 0.5
    asyncio.run(p())


def test_cierre_atascado_a_media_altura_espera_lo_justo():
    from cuerpo16 import Cuerpo16
    from postura import EstadoRobot

    async def p():
        import copy
        cfg = copy.deepcopy(CFG)
        cfg["al_salir"]["espera_postura_s"] = 0.5
        e = EstadoRobot(cfg["estado"])
        llamadas = []

        class Salida:
            async def llamar(self, n):
                llamadas.append(n)
                return 0

        async def latir():
            while True:
                e.actualizar(0.16, 0)                           # siempre a media altura
                await asyncio.sleep(0.02)
        t = asyncio.get_running_loop().create_task(latir())
        await asyncio.sleep(0.05)
        c = Cuerpo16(Salida(), e, cfg, log=lambda *_: None)
        t0 = time.monotonic()
        assert await c.cerrar() == "DESCONOCIDO"
        assert 0.45 < time.monotonic() - t0 < 1.5 and llamadas == []
        t.cancel()
    asyncio.run(p())


# ===========================================================================
# --sin-gemini
# ===========================================================================
def test_sin_gemini_respuestas_locales():
    from sin_gemini import ConversacionLocal, RESPUESTA
    conv = ConversacionLocal(CFG["llm"])
    assert asyncio.run(respuesta(conv, "¿Qué hora es?")) == RESPUESTA
    assert asyncio.run(respuesta(conv, "Mupi")) == "¿Sí? Dime."
    assert asyncio.run(conv.calentar()) is None and conv.peticiones_total == 0
    assert CFG["sin_gemini"]["respuesta"] == RESPUESTA


def test_arranque_chat_sin_gemini_no_crea_cliente():
    """chat --sin-gemini de punta a punta: «Mupi, levántate» se hace (local),
    «¿Qué hora es?» -> frase fija, y NUNCA se crea un cliente de Gemini."""
    from google import genai
    from sin_gemini import RESPUESTA
    original = genai.Client

    def prohibido(*a, **k):
        raise AssertionError("¡se ha intentado crear un cliente de Gemini!")
    genai.Client = prohibido
    try:
        codigo, ps, por_frase, dichos, movs = correr_chat(
            ["Mupi, levántate.", "¿Qué hora es?"], guion_gestos,
            lambda i, ps, dichos: (i == 0 and "BalanceStand" in ps.sim.llamadas
                                   and not mupi16.ULTIMO_CHAT[0].cuerpo.ocupado) or
                                  (i == 1 and "solo entiendo órdenes" in " ".join(dichos)),
            inicial="TUMBADO", sin_gemini=True)
    finally:
        genai.Client = original
    print(f"   sin Gemini: {por_frase[0][:2]}, dice {por_frase[1][2][-1:]}")
    assert codigo == 0
    assert por_frase[0][:2] == (["StandUp", "BalanceStand"], "DE_PIE")
    # el troceo de frases de uc14 la parte por los dos puntos
    assert RESPUESTA in " ".join(por_frase[1][2])
    assert mupi16.ULTIMO_CHAT[0].conv.peticiones_total == 0
    assert ps.sim.llamadas[-2:] == ["StopMove", "StandDown"]      # Ctrl+C: se tumba


def test_bateria_bien_formada():
    assert len(mupi16.SI) >= 15 and len(mupi16.NO) >= 15
    assert all(e for _, e in mupi16.SI) and all(e is None for _, e in mupi16.NO)
    assert mupi16.evaluar({"tumbar"}, ["tumbar"]) and not mupi16.evaluar({"tumbar"}, [])
    assert mupi16.evaluar(None, []) and not mupi16.evaluar(None, ["sentar"])


# ===========================================================================
# Arranque completo del chat de uc16 (modelos de verdad, WebRTC y Gemini falsos)
# ===========================================================================
def correr_chat(frases, guion, esperar, inicial="DE_PIE", sin_gemini=False):
    """Arranca el chat de uc16 con modelos de verdad, WebRTC y Gemini falsos
    y robot simulado DE PIE. Por el «micro» llegan las `frases` (piper), una
    a una; tras cada una, `esperar(i, ps, dichos)` dice si ya se puede seguir. Al
    final, Ctrl+C. Devuelve (codigo, ps, por_frase, voz_robot, movimientos)."""
    sys.path.insert(0, str(RAIZ / "usecases" / "uc15_voice_commands" / "tests"))
    import test_arranque as t15                  # piezas de la prueba de uc15 (sin modificarla)
    import llm
    limpiar_confirmacion()
    cfg = mupi16.cargar_cfg()
    cfg["robot"]["calentamiento_s"] = 0.5
    cfg["llm"]["busqueda"]["activa"] = False
    ps = t15.PubSubRobot(cfg)
    ps.sim.altura = ps.sim.ALTURA[inicial]           # PubSubRobot de uc15 empieza de pie
    audio, pista = t15.AudioFalso(), t15.PistaFalsa()
    conn = SimpleNamespace(datachannel=SimpleNamespace(pub_sub=ps), audio=audio,
                           pc=SimpleNamespace(connectionState="connected"))

    async def disconnect():
        conn.pc.connectionState = "closed"
    conn.disconnect = disconnect

    async def conectar_falso(cfg_, con_altavoz=True):
        ps.arrancar()
        return conn, pista
    mupi16.uc15.uc14.conectar = conectar_falso

    class ConvGeminiFalso(ConversacionGestos):
        def __init__(self, c):
            super().__init__(c)
            self._cliente = GeminiFalso(guion)

        async def calentar(self):
            pass
    llm.Conversacion = ConvGeminiFalso
    exp = RAIZ / "experiments"
    exp.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="uc16_prueba_arranque_", dir=exp))
    mupi16.uc15.carpeta_run = lambda tag: tmp
    # usar_uc16 pondria llm.Conversacion = ConversacionGestos: aqui la falsa
    real = mupi16.usar_uc16
    mupi16.usar_uc16 = lambda **kw: real(**{**kw, "con_llm": False})
    por_frase = []
    dichos = []

    async def hablar_y_salir():
        while audio.cb is None or pista.encolados < 1:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        voz = mupi16.uc15.uc14.Voz(cfg["tts"])
        chat = mupi16.ULTIMO_CHAT[0]
        sintetizar = chat.voz.sintetizar
        chat.voz.sintetizar = lambda t: (dichos.append(t), sintetizar(t))[1]
        sr = t15.SR_ROBOT
        for i, f in enumerate(frases):
            while not chat.escuchando:
                await asyncio.sleep(0.05)
            pcm = voz.sintetizar(f)
            for fr in t15.tramas(bytes(int(0.3 * sr) * 4) + pcm + bytes(int(1.5 * sr) * 4)):
                await audio.cb(fr)
                await asyncio.sleep(0.02)
            for _ in range(200):
                if esperar(i, ps, dichos):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)
            por_frase.append((list(ps.sim.llamadas), ps.estado_sim.postura(), list(dichos)))
        os.kill(os.getpid(), signal.SIGINT)

    async def todo():
        args = SimpleNamespace(si=True, saludo="Hola, soy Mupi.", max_s=None, max_peticiones=None,
                               sin_gemini=sin_gemini)
        tarea = asyncio.get_running_loop().create_task(hablar_y_salir())
        codigo = await mupi16.cmd_chat(cfg, args)
        await tarea
        return codigo

    try:
        codigo = asyncio.run(todo())
        ps.sim.parar()
        movs = (tmp / "movimientos.csv").read_text() if (tmp / "movimientos.csv").exists() else ""
    finally:
        mupi16.usar_uc16 = real
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    return codigo, ps, por_frase, dichos, movs


def test_arranque_chat_uc16_peticion_libre():
    """«Mupi, ¿te puedes echar?» (piper) no es orden exacta: Gemini (falso)
    pide hacer_gesto(tumbarse) y el robot, de pie, se tumba. Ctrl+C: nada mas."""
    from postura import TUMBADO
    codigo, ps, por_frase, dichos, movs = correr_chat(
        ["Mupi, ¿te puedes echar?"], guion_gestos,
        lambda i, ps, dichos: ps.sim.llamadas and ps.estado_sim.postura() == TUMBADO)
    print(f"   «Mupi, ¿te puedes echar?» -> {por_frase[0][:2]}")
    assert codigo == 0
    assert por_frase[0][:2] == (["StopMove", "StandDown"], TUMBADO), por_frase
    assert ps.sim.llamadas == ["StopMove", "StandDown"]          # Ctrl+C tumbado: nada mas
    assert "tumbar" in movs


def test_arranque_chat_uc16_gesto_dudoso_pregunta_y_si():
    """«¡Tumba tengo!» -> Gemini (falso) propone tumbarse -> el robot pregunta
    y NO se mueve -> «Sí» -> se tumba (camino local de uc15, sin Gemini)."""
    from postura import DE_PIE, TUMBADO
    codigo, ps, por_frase, dichos, movs = correr_chat(
        ["¡Tumba tengo!", "Sí."], guion_dudoso,
        lambda i, ps, dichos: (i == 0 and "¿Quieres que me tumbe?" in dichos) or
                              (i == 1 and ps.estado_sim.postura() == TUMBADO))
    print(f"   tras «¡Tumba tengo!»: {por_frase[0][:2]}, dice {por_frase[0][2][-1:]}")
    print(f"   tras «Sí.»: {por_frase[1][:2]}")
    assert codigo == 0
    assert por_frase[0][0] == [] and por_frase[0][1] == DE_PIE          # pregunta, no se mueve
    assert "¿Quieres que me tumbe?" in por_frase[0][2]
    assert por_frase[1][:2] == (["StopMove", "StandDown"], TUMBADO)
    assert "Vale, me tumbo." in por_frase[1][2]


def test_arranque_chat_uc16_levantate_y_hola_mupi():
    """Como en el robot: «Mupi, levántate» y, sin esperar a que acabe, «Hola Mupi»
    (orden exacta, local). Se guarda y Hello se envia al acabar de levantarse."""
    codigo, ps, por_frase, dichos, movs = correr_chat(
        # «Mupi, levántate»: el «Levántate.» suelto de piper, Whisper lo oye «¡Vivéntate!»
        ["Mupi, levántate.", "Hola Mupi."], guion_gestos,
        lambda i, ps, dichos: (i == 0 and "StandUp" in ps.sim.llamadas) or
                              (i == 1 and "Hello" in ps.sim.llamadas
                               and not mupi16.ULTIMO_CHAT[0].cuerpo.ocupado), inicial="TUMBADO")
    print(f"   tras «Hola Mupi»: {por_frase[1][:2]}, dice {por_frase[1][2][-1:]}")
    assert codigo == 0
    assert "¡Hola! En cuanto termine, te saludo." in por_frase[1][2]
    assert ps.sim.llamadas[:3] == ["StandUp", "BalanceStand", "Hello"], ps.sim.llamadas
    assert "saludar" in movs


if __name__ == "__main__":
    fallos = 0
    for nombre, f in list(globals().items()):
        if nombre.startswith("test_"):
            try:
                f()
                print("ok  ", nombre)
            except Exception as e:
                import traceback
                traceback.print_exc()
                fallos += 1
                print("FALLO", nombre, type(e).__name__, e)
    sys.exit(1 if fallos else 0)
