"""usecases/uc10_text_commands/deploy/wifi.py

Transporte de uc10 POR WIFI: el mismo Sport Mode, pero sin cable ni DDS. Usa
la conexion WebRTC LocalSTA que ya usan uc14 y uc15 (misma libreria).

    cable (por defecto):  ChannelFactoryInitialize (DDS) -> SportClient
    wifi  (--conexion wifi): UnitreeWebRTCConnection(LocalSTA, ip) -> este modulo

Robot (text_commands.py) es sincrono: la conexion vive en un hilo con su
propio bucle asyncio y aqui se expone una API sincrona. Solo se usan las 7
llamadas de Sport Mode de uc10 (lista blanca); nunca Move ni Damp.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading

# api_id de Sport Mode (los mismos que en uc15/postura.py y en el SDK oficial).
SPORT_API = {"BalanceStand": 1002, "StopMove": 1003, "StandUp": 1004, "StandDown": 1005,
             "Sit": 1009, "RiseSit": 1010, "Hello": 1016}
TEMA_SPORT = "rt/api/sport/request"          # RTC_TOPIC["SPORT_MOD"]
TEMA_ESTADO = "rt/lf/sportmodestate"         # RTC_TOPIC["LF_SPORT_MOD_STATE"]


class Conexion:
    """Una conexion WebRTC al robot, con su bucle asyncio en un hilo aparte."""

    def __init__(self, ip: str, aes_128_key: str | None, timeout_conexion_s: float = 30.0,
                 log=print, red: str = "sta") -> None:
        # red "sta": el robot esta en tu WiFi (IP de la red). "ap": el PC esta en
        # la WiFi propia del robot (Go2_...), robot en 192.168.12.1.
        self.red = red
        self.ip = ip
        self.aes_128_key = aes_128_key
        self.timeout_conexion_s = timeout_conexion_s
        self.log = log
        self.conn = None
        self._loop = asyncio.new_event_loop()
        self._hilo = threading.Thread(target=self._loop.run_forever, daemon=True,
                                      name="webrtc-uc10")
        self._hilo.start()

    def _correr(self, coro, timeout: float):
        """Ejecuta una corrutina en el bucle del hilo y espera su resultado."""
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def conectar(self) -> None:
        from unitree_webrtc_connect import (AesKeyRequiredError, UnitreeWebRTCConnection,
                                            WebRTCConnectionMethod)
        from unitree_webrtc_connect import WebRTCConnectionMethod as M
        metodo = M.LocalAP if self.red == "ap" else M.LocalSTA
        self.log(f"Conectando por WiFi (WebRTC, {self.red}) a {self.ip} "
                 f"(clave AES: {'si' if self.aes_128_key else 'no'})...")
        self.log("  (la app Unitree del movil tiene que estar CERRADA)")
        self.conn = UnitreeWebRTCConnection(metodo, ip=self.ip,
                                            aes_128_key=self.aes_128_key)
        try:
            self._correr(self.conn.connect(), self.timeout_conexion_s)
        except AesKeyRequiredError:
            raise RuntimeError("el firmware pide la clave AES (>= 1.1.15): pon "
                               "UNITREE_AES_128_KEY=<32 hex> en .env") from None

    def suscribir_estado(self, estado) -> None:
        """Estado (body_height, mode) por WebRTC. `estado._on` se llama desde el hilo."""
        self.conn.datachannel.pub_sub.subscribe(TEMA_ESTADO, estado._on)

    def llamar(self, nombre: str, timeout_s: float) -> int:
        """Manda una orden de Sport Mode. 0 = aceptada. -1 = sin respuesta o
        respuesta no reconocida (en ese caso no se asume que se haya hecho)."""
        if nombre not in SPORT_API:
            raise ValueError(f"comando no permitido en uc10: {nombre}")
        print(f"  -> WebRTC sport {nombre} ({SPORT_API[nombre]})")
        try:
            r = self._correr(self.conn.datachannel.pub_sub.publish_request_new(
                TEMA_SPORT, {"api_id": SPORT_API[nombre]}), timeout_s)
        except concurrent.futures.TimeoutError:
            print(f"  [!] {nombre}: sin respuesta en {timeout_s:.1f} s")
            return -1
        return codigo_respuesta(r)

    def cerrar(self) -> None:
        if self.conn is not None:
            try:
                self._correr(self.conn.disconnect(), 5.0)
            except Exception as e:                      # al cerrar no se propaga
                print(f"  [!] al desconectar: {type(e).__name__}: {e}")
        self._loop.call_soon_threadsafe(self._loop.stop)


def codigo_respuesta(r) -> int:
    """Codigo de estado de la respuesta de Sport Mode. -1 si no se entiende."""
    try:
        return int(r["data"]["header"]["status"]["code"])
    except (KeyError, TypeError, ValueError):
        return -1


class SalidaWebRTC:
    """Salida de uc10 con la conexion WiFi. Misma interfaz que SalidaRobot."""

    nombre = "robot por WiFi (Sport Mode por WebRTC)"

    def __init__(self, conexion: Conexion, timeout_orden_s: float = 10.0) -> None:
        self.conexion = conexion
        self.timeout_orden_s = timeout_orden_s

    def llamar(self, nombre: str) -> int:
        return self.conexion.llamar(nombre, self.timeout_orden_s)
