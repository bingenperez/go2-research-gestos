"""usecases/uc14_voice_chat/deploy/pista.py

Pista de salida hacia el altavoz del robot que rellena los silencios con un
ruido muy bajo (-60 dBFS) en vez de con ceros.

OJO, es una PRECAUCION, no un arreglo demostrado. El 2026-12-02 el robot dejo
de reproducir nuestro audio ~30 s en una sesion (se enviaba bien: sin huecos
entre tramas). Se probo la hipotesis "tras un silencio de ceros, el robot
descarta lo siguiente" con `./voz.sh eco --hueco 8 --ruido ceros` y NO se
cumplio: los pitidos sonaron todos. Se deja el relleno porque la sesion larga
que funciono bien (13 turnos, 0 frases perdidas) se hizo con el. Para volver a
lo de la libreria: robot.ruido_fondo_dbfs: null en el yaml.
"""
from __future__ import annotations

import numpy as np
from unitree_webrtc_connect import QueuedAudioTrack


def ruido(segundos: float, dbfs: float, sr: int = 48000, semilla: int | None = None) -> bytes:
    """Ruido blanco s16 estereo a `dbfs` (rms). dbfs=None -> ceros."""
    n = int(segundos * sr)
    if dbfs is None:
        return bytes(n * 4)
    rng = np.random.default_rng(semilla)
    amp = 32767 * 10 ** (dbfs / 20)
    x = np.clip(np.round(rng.normal(0, amp, n)), -32768, 32767).astype(np.int16)
    return np.repeat(x, 2).tobytes()


class PistaSinSilencio(QueuedAudioTrack):
    """QueuedAudioTrack que rellena los huecos con ruido a `ruido_dbfs`.

    Solo cambia el relleno: el calentamiento inicial y el final de cada trama
    a medias son ruido en vez de ceros. La cola, los futuros y el ritmo de
    envio son los de la libreria."""

    def __init__(self, warmup: float = 9.0, ruido_dbfs: float | None = -60.0):
        super().__init__(warmup=warmup)
        self.ruido_dbfs = ruido_dbfs
        # 1 s de ruido precalculado que se va recorriendo
        self._ruido = ruido(1.0, ruido_dbfs, self.SAMPLE_RATE, semilla=0)
        self._pos_ruido = 0
        if ruido_dbfs is not None:
            n = len(self._buf)
            self._buf[:] = (self._ruido * (n // len(self._ruido) + 1))[:n]

    def _relleno(self, nbytes: int) -> bytes:
        out = bytearray()
        while len(out) < nbytes:
            trozo = self._ruido[self._pos_ruido:self._pos_ruido + nbytes - len(out)]
            out += trozo
            self._pos_ruido = (self._pos_ruido + len(trozo)) % len(self._ruido)
        return bytes(out)

    async def recv(self):
        n = self.SAMPLES_PER_FRAME * self._BYTES_PER_SAMPLE
        falta = n - len(self._buf)
        if falta > 0 and self.ruido_dbfs is not None:
            # el relleno va DETRAS de todo lo encolado y se cuenta en _queued
            # igual que en _sent: los futuros de enqueue_pcm siguen cuadrando
            self._buf += self._relleno(falta)
            self._queued += falta
        return await super().recv()
