"""tools/acrobacias_wifi.py — transporte WiFi (WebRTC) para tools/acrobacias.py.

Mismo robot, mismas acrobacias y misma lista blanca, pero sin cable ni DDS:
conexion WebRTC (LocalSTA o LocalAP, como uc10/uc14/uc15 de go2-research-gestos).

    estado : rt/lf/sportmodestate (body_height, mode, imu_state.rpy) y
             rt/lf/lowstate (bms_state.soc)
    salida : rt/api/sport/request con el api_id de SPORT_CMD_MCF de la libreria

Los api_id son los de MCF (el servicio que usa el robot): FrontFlip 1030,
BackFlip 2043, BalanceStand 1002, StopMove 1003. tests/test_uc18.py
comprueba que coinciden con los de tools/acrobacias.py.

El diagnostico RPC de DDS (CheckMode, evitar obstaculos) no existe por WebRTC:
se omite y queda anotado en el registro. Es solo lectura, asi que no cambia nada.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time

TEMA_SPORT = "rt/api/sport/request"
TEMA_ESTADO = "rt/lf/sportmodestate"
TEMA_LOWSTATE = "rt/lf/lowstate"

ACROBACIAS = {"frontflip": "FrontFlip", "backflip": "BackFlip"}
API_IDS_WIFI = {"FrontFlip": 1030, "BackFlip": 2043, "BalanceStand": 1002, "StopMove": 1003}
CODIGO_TIMEOUT = 3104          # igual que tools/acrobacias.py: sin respuesta a tiempo


class EstadoWebRTC:
    """Mismo `leer()` que EstadoRobot de acrobacias.py (mismas claves)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._altura = None
        self._rpy = None
        self._mode = None
        self._t = 0.0
        self._soc = None
        self._t_low = 0.0

    @staticmethod
    def _datos(msg):
        return msg.get("data", msg) if isinstance(msg, dict) else None

    def _on_sport(self, msg) -> None:
        d = self._datos(msg)
        if not isinstance(d, dict) or d.get("body_height") is None:
            return
        try:
            rpy = tuple(float(v) for v in d["imu_state"]["rpy"])
        except (KeyError, TypeError, ValueError):
            rpy = None
        with self._lock:
            self._altura = float(d["body_height"])
            self._mode = None if d.get("mode") is None else int(d["mode"])
            self._rpy = rpy
            self._t = time.monotonic()

    def _on_low(self, msg) -> None:
        d = self._datos(msg)
        try:
            soc = float(d["bms_state"]["soc"])
        except (KeyError, TypeError, ValueError):
            return
        with self._lock:
            self._soc, self._t_low = soc, time.monotonic()

    def leer(self) -> dict:
        with self._lock:
            ahora = time.monotonic()
            return {"altura": self._altura, "rpy": self._rpy, "mode": self._mode,
                    "edad": ahora - self._t if self._t else float("inf"),
                    "soc": self._soc,
                    "edad_low": ahora - self._t_low if self._t_low else float("inf")}

    def suscribir(self, conn) -> None:
        ps = conn.datachannel.pub_sub
        ps.subscribe(TEMA_ESTADO, self._on_sport)
        ps.subscribe(TEMA_LOWSTATE, self._on_low)


class Conexion:
    """Conexion WebRTC con su bucle asyncio en un hilo. API sincrona."""

    def __init__(self, ip: str, aes_128_key: str | None, red: str = "sta",
                 timeout_conexion_s: float = 30.0, log=print) -> None:
        self.ip = ip
        self.aes_128_key = aes_128_key
        self.red = red                      # "sta": robot en tu red; "ap": WiFi del robot
        self.timeout_conexion_s = timeout_conexion_s
        self.log = log
        self.conn = None
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True,
                         name="webrtc-acrobacias").start()

    def _correr(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def conectar(self) -> None:
        from unitree_webrtc_connect import (AesKeyRequiredError, UnitreeWebRTCConnection,
                                            WebRTCConnectionMethod)
        metodo = WebRTCConnectionMethod.LocalAP if self.red == "ap" else WebRTCConnectionMethod.LocalSTA
        self.log(f"Conectando por WiFi (WebRTC, {self.red}) a {self.ip} "
                 f"(clave AES: {'si' if self.aes_128_key else 'no'})...")
        self.conn = UnitreeWebRTCConnection(metodo, ip=self.ip, aes_128_key=self.aes_128_key)
        try:
            self._correr(self.conn.connect(), self.timeout_conexion_s)
        except AesKeyRequiredError:
            raise RuntimeError("el firmware pide la clave AES (>= 1.1.15): pon "
                               "UNITREE_AES_128_KEY=<32 hex> en .env") from None

    def llamar(self, nombre: str, timeout_s: float) -> int:
        """0 = aceptado; 3104 = sin respuesta a tiempo (NO quiere decir que no lo haya hecho);
        otro codigo = el robot lo ha rechazado; -1 = respuesta no reconocida."""
        try:
            r = self._correr(self.conn.datachannel.pub_sub.publish_request_new(
                TEMA_SPORT, {"api_id": API_IDS_WIFI[nombre]}), timeout_s)
        except concurrent.futures.TimeoutError:
            return CODIGO_TIMEOUT
        try:
            return int(r["data"]["header"]["status"]["code"])
        except (KeyError, TypeError, ValueError):
            return -1

    def cerrar(self) -> None:
        if self.conn is not None:
            try:
                self._correr(self.conn.disconnect(), 5.0)
            except Exception as e:
                self.log(f"  [!] al desconectar: {type(e).__name__}: {e}")
        self._loop.call_soon_threadsafe(self._loop.stop)


class SalidaWebRTC:
    """Lista blanca igual que acrobacias.py: la acrobacia elegida, BalanceStand y StopMove."""

    nombre = "robot real por WiFi (WebRTC, Sport Mode MCF)"
    envia = True

    def __init__(self, acrobacia: str, conexion: Conexion) -> None:
        if acrobacia not in ACROBACIAS:
            raise ValueError(f"acrobacia no permitida: {acrobacia}")
        self.acrobacia = ACROBACIAS[acrobacia]
        self.permitidas = frozenset({self.acrobacia, "BalanceStand", "StopMove"})
        self.conexion = conexion

    def llamar(self, nombre: str, timeout_s: float) -> int:
        if nombre not in self.permitidas:
            raise ValueError(f"llamada no permitida: {nombre}")
        print(f"  -> WebRTC sport {nombre}  (api_id {API_IDS_WIFI[nombre]}, timeout {timeout_s} s)",
              flush=True)
        return self.conexion.llamar(nombre, timeout_s)

    def diagnostico(self) -> dict:
        return {"nota": "WiFi: el diagnostico RPC de DDS (CheckMode, evitar obstaculos) "
                        "no se consulta por WebRTC. Solo lectura: no cambia nada."}
