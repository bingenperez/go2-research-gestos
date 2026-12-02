"""usecases/uc14_voice_chat/tests/test_uc14.py

Piezas sin robot ni modelos. Corre con:  ./voz.sh shell  ->  python3 -m pytest usecases/uc14_voice_chat/tests
(o python3 usecases/uc14_voice_chat/tests/test_uc14.py)
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))

from audio import (SR_ROBOT, SR_VAD, TROZO_VAD, CortadorFrases, eco_por_frase,  # noqa: E402
                   limpiar_para_voz, mono_a_robot, robot_a_mono16k, tono, trocear_frases)


def test_robot_a_mono16k_estereo():
    sr = SR_ROBOT
    t = np.arange(sr) / sr
    izq = (0.5 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
    estereo = np.stack([izq, izq], axis=1).reshape(-1)          # intercalado
    x = robot_a_mono16k(estereo, canales=2)
    assert x.dtype == np.float32
    assert abs(len(x) - SR_VAD) <= 1
    assert 0.45 < np.abs(x[100:-100]).max() < 0.55
    # sigue siendo 440 Hz
    f = np.fft.rfftfreq(len(x), 1 / SR_VAD)[np.argmax(np.abs(np.fft.rfft(x)))]
    assert abs(f - 440) < 2


def test_mono_a_robot_formato():
    x = (np.ones(22050) * 1000).astype(np.int16)
    b = mono_a_robot(x, 22050)
    y = np.frombuffer(b, dtype=np.int16).reshape(-1, 2)
    assert abs(len(y) - SR_ROBOT) <= 2                         # 1 s a 48 kHz
    assert np.array_equal(y[:, 0], y[:, 1])                     # estereo duplicado
    assert len(b) % 4 == 0


def test_mono_a_robot_satura_sin_desbordar():
    x = np.full(1000, 30000, dtype=np.int16)
    y = np.frombuffer(mono_a_robot(x, SR_ROBOT, ganancia=2.0), dtype=np.int16)
    assert y.max() == 32767 and y.min() >= -32768


def test_tono_sin_chasquidos():
    x = tono(440, 0.2)
    assert abs(int(x[0])) < 100 and abs(int(x[-1])) < 100


def _trozos(probs):
    return [(np.full(TROZO_VAD, i, np.float32), p) for i, p in enumerate(probs)]


def test_cortador_frase_completa():
    c = CortadorFrases(umbral=0.5, silencio_fin_ms=320, min_voz_ms=96, previo_ms=64)  # 10, 3, 2 trozos
    probs = [0.0] * 5 + [0.9] * 8 + [0.0] * 10
    salidas = [c.meter(t, p) for t, p in _trozos(probs)]
    frases = [s for s in salidas if s is not None]
    assert len(frases) == 1
    f = frases[0]
    assert f[0] == 3                       # empieza con 2 trozos de previo (3 y 4)
    assert len(f) % TROZO_VAD == 0
    assert not c.en_frase


def test_cortador_ignora_golpes():
    c = CortadorFrases(umbral=0.5, silencio_fin_ms=160, min_voz_ms=250)
    probs = [0.9] + [0.0] * 10             # un solo trozo de voz (32 ms)
    assert all(c.meter(t, p) is None for t, p in _trozos(probs))


def test_cortador_pausa_corta_no_corta():
    c = CortadorFrases(umbral=0.5, silencio_fin_ms=320, min_voz_ms=96)
    probs = [0.9] * 5 + [0.0] * 5 + [0.9] * 5 + [0.0] * 12
    frases = [s for s in (c.meter(t, p) for t, p in _trozos(probs)) if s is not None]
    assert len(frases) == 1


def test_cortador_maximo():
    c = CortadorFrases(umbral=0.5, silencio_fin_ms=500, min_voz_ms=32, max_frase_s=1.0)
    frases = [s for s in (c.meter(t, p) for t, p in _trozos([0.9] * 80)) if s is not None]
    assert len(frases) >= 2


def test_trocear_frases():
    frases, resto = trocear_frases("Hola, soy un perro robot. Tengo cuatro patas y")
    assert frases == ["Hola, soy un perro robot."]
    assert resto == "Tengo cuatro patas y"


def test_trocear_no_corta_frases_minimas():
    frases, resto = trocear_frases("Sí. Claro que puedo ayudarte con eso. ")
    assert frases == ["Sí. Claro que puedo ayudarte con eso."]
    assert resto == ""


def test_trocear_espera_espacio_tras_punto():
    # "3.5" o un punto al final del buffer pueden ser decimales a medias
    frases, resto = trocear_frases("Mido unos setenta centímetros.")
    assert frases == [] and resto == "Mido unos setenta centímetros."


def test_trocear_frase_larga_sin_punto():
    largo = "palabra " * 30
    frases, resto = trocear_frases(largo, max_chars=60)
    assert frases and all(len(f) <= 60 for f in frases)
    assert (" ".join(frases) + " " + resto).split() == largo.split()


def test_limpiar_para_voz():
    assert limpiar_para_voz("**Hola** 🐶 ¿qué tal?\n- uno") == "Hola ¿qué tal? uno"


def test_limpiar_quita_cjk():
    assert limpiar_para_voz("hasta enero de dos mil veint五.") == "hasta enero de dos mil veint."
    assert limpiar_para_voz("años, ñandú, pingüino") == "años, ñandú, pingüino"


def test_buscar_pitidos():
    # importa voice_chat sin modelos ni robot (solo numpy/yaml en el import)
    from voice_chat import buscar_pitidos
    rng = np.random.default_rng(0)
    x = rng.normal(0, 0.01, SR_VAD * 6).astype(np.float32)
    t = np.arange(int(0.3 * SR_VAD)) / SR_VAD
    for ini in (1.0, 4.0):
        i = int(ini * SR_VAD)
        x[i:i + len(t)] += 0.3 * np.sin(2 * np.pi * 2500 * t)
    oidos = buscar_pitidos(x, 2500)
    assert len(oidos) == 2
    assert abs(oidos[0] - 1.0) < 0.05 and abs(oidos[1] - 4.0) < 0.05


def test_eco_por_frase_distingue_oida_de_perdida():
    # 20 s de fondo; "voz" del robot (ruido fuerte) solo en la 2a frase, 0.37 s tarde
    rng = np.random.default_rng(1)
    x = rng.normal(0, 0.01, SR_VAD * 20).astype(np.float32)
    i = int((8.0 + 0.37) * SR_VAD)
    x[i:i + 3 * SR_VAD] += rng.normal(0, 0.1, 3 * SR_VAD).astype(np.float32)
    perdida, oida = eco_por_frase(x, [(2.0, 3.0), (8.0, 3.0)])
    assert perdida < 3 and oida > 15


if __name__ == "__main__":
    fallos = 0
    for nombre, f in list(globals().items()):
        if nombre.startswith("test_"):
            try:
                f()
                print("ok  ", nombre)
            except AssertionError as e:
                fallos += 1
                print("FALLO", nombre, e)
    sys.exit(1 if fallos else 0)
