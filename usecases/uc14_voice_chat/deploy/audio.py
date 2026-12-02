"""usecases/uc14_voice_chat/deploy/audio.py

Piezas sin robot ni modelos (las pruebas las usan tal cual):

- conversion de formatos: el robot entrega 48 kHz s16 (normalmente estereo
  intercalado) y Whisper/silero quieren mono float32 a 16 kHz; piper da mono
  s16 a 22050 Hz y el robot quiere 48 kHz s16 estereo;
- CortadorFrases: VAD por trozos de 512 muestras -> frases completas;
- trocear_frases: texto del LLM en streaming -> frases para el TTS.
"""
from __future__ import annotations

import re
from math import gcd

import numpy as np
from scipy.signal import resample_poly

SR_ROBOT = 48000
SR_VAD = 16000
TROZO_VAD = 512               # silero a 16 kHz: 512 muestras = 32 ms


def remuestrear(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return x
    g = gcd(sr_in, sr_out)
    return resample_poly(x, sr_out // g, sr_in // g)


def robot_a_mono16k(pcm: np.ndarray, canales: int, sr: int = SR_ROBOT) -> np.ndarray:
    """s16 intercalado (n*canales) -> float32 mono [-1, 1] a 16 kHz."""
    x = pcm.astype(np.float32).reshape(-1, canales).mean(axis=1) / 32768.0
    return remuestrear(x, sr, SR_VAD).astype(np.float32)


def mono_a_robot(pcm_s16: np.ndarray, sr: int, ganancia: float = 1.0) -> bytes:
    """s16 mono a `sr` -> bytes s16 estereo intercalado a 48 kHz (QueuedAudioTrack)."""
    x = remuestrear(pcm_s16.astype(np.float32) * ganancia, sr, SR_ROBOT)
    x = np.clip(np.round(x), -32768, 32767).astype(np.int16)
    return np.repeat(x, 2).tobytes()


def tono(frecuencia: float, segundos: float, sr: int = SR_ROBOT, amplitud: float = 0.3) -> np.ndarray:
    t = np.arange(int(segundos * sr)) / sr
    x = amplitud * np.sin(2 * np.pi * frecuencia * t)
    rampa = min(len(x) // 2, int(0.01 * sr))            # sin chasquidos
    if rampa:
        env = np.ones_like(x)
        env[:rampa] = np.linspace(0, 1, rampa)
        env[-rampa:] = np.linspace(1, 0, rampa)
        x *= env
    return (x * 32767).astype(np.int16)


# ===========================================================================
class CortadorFrases:
    """Junta trozos de 512 muestras (16 kHz) en frases segun la probabilidad
    de voz de cada trozo. `meter` devuelve la frase (float32) cuando acaba."""

    def __init__(self, umbral=0.5, silencio_fin_ms=500, min_voz_ms=250,
                 max_frase_s=15.0, previo_ms=300):
        ms = 1000 * TROZO_VAD / SR_VAD
        self.umbral = umbral
        self.umbral_bajo = max(0.0, umbral - 0.15)       # histeresis
        self.n_silencio = max(1, round(silencio_fin_ms / ms))
        self.n_min_voz = max(1, round(min_voz_ms / ms))
        self.n_max = max(1, round(max_frase_s * 1000 / ms))
        self.n_previo = round(previo_ms / ms)
        self.reiniciar()

    def reiniciar(self) -> None:
        self.previo: list[np.ndarray] = []
        self.frase: list[np.ndarray] | None = None
        self.voz = 0
        self.silencio = 0

    @property
    def en_frase(self) -> bool:
        return self.frase is not None

    def meter(self, trozo: np.ndarray, prob: float) -> np.ndarray | None:
        if self.frase is None:
            if prob >= self.umbral:
                self.frase = self.previo + [trozo]
                self.previo = []
                self.voz, self.silencio = 1, 0
            else:
                self.previo.append(trozo)
                if len(self.previo) > self.n_previo:
                    self.previo.pop(0)
            return None
        self.frase.append(trozo)
        if prob >= self.umbral_bajo:
            self.voz += 1
            self.silencio = 0
        else:
            self.silencio += 1
        if self.silencio >= self.n_silencio or len(self.frase) >= self.n_max:
            frase, voz = self.frase, self.voz
            self.reiniciar()
            if voz >= self.n_min_voz:
                # se quita el silencio del final menos ~100 ms
                corte = max(0, self.silencio - 3)
                return np.concatenate(frase[:len(frase) - corte] if corte else frase)
        return None


# ===========================================================================
_FIN = re.compile(r"[.!?;:…](?:[\"')»\]]*)(?=\s)|\n")


def trocear_frases(buffer: str, min_chars: int = 12, max_chars: int = 140) -> tuple[list[str], str]:
    """Saca frases completas de `buffer`. Devuelve (frases, resto).

    Corta en fin de frase (. ! ? ; : y salto de linea) si la frase tiene al
    menos `min_chars`. Si el resto pasa de `max_chars` sin fin de frase, corta
    en la ultima coma o espacio, para no esperar a una frase eterna."""
    frases = []
    inicio = 0
    for m in _FIN.finditer(buffer):
        fin = m.end()
        trozo = buffer[inicio:fin].strip()
        if len(trozo) >= min_chars:
            frases.append(trozo)
            inicio = fin
    resto = buffer[inicio:]
    if len(resto) > max_chars:
        corte = max(resto.rfind(", ", 0, max_chars), resto.rfind(" ", 0, max_chars))
        if corte > min_chars:
            frases.append(resto[:corte + 1].strip())
            resto = resto[corte + 1:]
    return frases, resto.lstrip() if frases else resto


def limpiar_para_voz(texto: str) -> str:
    """Quita markdown y simbolos que el TTS leeria mal."""
    texto = re.sub(r"[*_#`>~|]+", "", texto)
    texto = re.sub(r"^\s*[-•]\s+", "", texto, flags=re.M)
    texto = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", texto)
    # CJK, kana y hangul: el LLM a veces cuela uno ("veint五", 2026-12-02)
    texto = re.sub(r"[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]", "", texto)
    return re.sub(r"\s+", " ", texto).strip()


# ===========================================================================
RETARDO_ECO_S = 0.37          # altavoz del robot -> su micro (medido con `eco`)


def eco_por_frase(mic16k: np.ndarray, frases: list[tuple[float, float]],
                  retardo: float = RETARDO_ECO_S, umbral_db: float = 6.0) -> list[float]:
    """dB sobre el fondo del micro del robot mientras sonaba cada frase.

    `frases`: (inicio_s, duracion_s) relativos a la primera muestra del micro,
    contando desde que se empezo a ENVIAR. El fondo es el percentil 20 de la
    envolvente de todo el audio (la mediana falla si casi todo es voz). Una
    frase que de verdad sonó queda >= `umbral_db` por encima (11-19 dB
    medidos); una que el robot no reprodujo, ~0 dB."""
    n = 320                                                    # 20 ms
    trozos = len(mic16k) // n
    if trozos == 0:
        return [float("nan")] * len(frases)
    env = np.sqrt(np.mean(mic16k[:trozos * n].astype(np.float64).reshape(trozos, n) ** 2, axis=1))
    fondo = float(np.percentile(env, 20)) + 1e-9
    res = []
    for ini, dur in frases:
        a, b = int((ini + retardo) * 50), int((ini + retardo + dur) * 50)
        seg = env[max(a, 0):min(max(b, 0), trozos)]
        res.append(float(20 * np.log10(np.percentile(seg, 75) / fondo)) if len(seg) else float("nan"))
    return res
