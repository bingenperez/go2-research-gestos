"""usecases/uc13_gesture_follow/deploy/aviso_listo.py

Aviso de "vuelvo a aceptar gestos" (al acabar el cooldown entre gesto y
gesto), porque desde fuera no se nota. Seccion `aviso_listo` del yaml.

- Luz: VuiClient del SDK oficial (servicio "vui"): GetBrightness para
  guardar el brillo, SetBrightness(brillo) y vuelta al de antes, `parpadeos`
  veces. Niveles 0-10.
- Sonido: servicio "audiohub" del robot (topic rt/api/audiohub/request, el
  mismo mecanismo RPC que sport/vui). NO esta en el SDK oficial de Python:
  los api_id y los campos son los del driver WebRTC no oficial
  legion1581/unitree_webrtc_connect (MIT): 1001 lista, 1002 reproducir por
  unique_id, 2001 subir un wav en trozos base64. El wav se sube UNA vez con
  el nombre `nombre` y despues se reproduce por su unique_id. Probado en el
  robot el 2026-12-01 con --probar-aviso (no mueve el robot): suena.

Nada de esto mueve el robot. Todo va en un hilo aparte: el bucle no espera.
Si algo falla, se avisa una vez y el bucle sigue igual.
"""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path

AUDIOHUB_SERVICE = "audiohub"
AUDIOHUB_VERSION = "1.0.0.1"
API_LISTA, API_REPRODUCIR, API_SUBIR = 1001, 1002, 2001
TROZO_B64 = 16384            # caracteres base64 por peticion (lo que manda la app)


# ===========================================================================
# Clientes (las pruebas los sustituyen)
# ===========================================================================
def crear_vui(timeout_s: float):
    from unitree_sdk2py.go2.vui.vui_client import VuiClient
    v = VuiClient()
    v.SetTimeout(float(timeout_s))
    v.Init()
    return v


def crear_audiohub(timeout_s: float):
    from unitree_sdk2py.rpc.client import Client

    class AudioHubClient(Client):
        def __init__(self):
            super().__init__(AUDIOHUB_SERVICE, False)

        def Init(self):
            self._SetApiVerson(AUDIOHUB_VERSION)
            for api in (API_LISTA, API_REPRODUCIR, API_SUBIR):
                self._RegistApi(api, 0)

        def llamar(self, api: int, parametro: dict) -> tuple[int, str | None]:
            return self._Call(api, json.dumps(parametro, ensure_ascii=True))

    a = AudioHubClient()
    a.SetTimeout(float(timeout_s))
    a.Init()
    return a


# ===========================================================================
def buscar_unique_id(datos, nombre: str) -> str | None:
    """unique_id del audio llamado `nombre` en la respuesta de la lista (1001).

    El formato de la respuesta no esta documentado: se busca en todo el JSON
    un dict con una clave tipo unique_id y otra tipo *name* igual a `nombre`
    (sin mirar mayusculas)."""
    if isinstance(datos, str):
        try:
            datos = json.loads(datos)
        except (ValueError, TypeError):
            return None
    if isinstance(datos, dict):
        claves = {k.lower(): v for k, v in datos.items()}
        uid = claves.get("unique_id")
        nombres = [v for k, v in claves.items() if "name" in k and isinstance(v, str)]
        if uid and any(n == nombre or Path(n).stem == nombre for n in nombres):
            return str(uid)
        for v in datos.values():
            r = buscar_unique_id(v, nombre)
            if r:
                return r
    elif isinstance(datos, list):
        for v in datos:
            r = buscar_unique_id(v, nombre)
            if r:
                return r
    return None


def trozos_subida(wav: bytes, nombre: str, trozo: int = TROZO_B64) -> list[dict]:
    """Parametros de cada peticion 2001 (como upload_audio_file del driver)."""
    b64 = base64.b64encode(wav).decode("ascii")
    partes = [b64[i:i + trozo] for i in range(0, len(b64), trozo)]
    md5 = hashlib.md5(wav).hexdigest()
    ahora = int(time.time() * 1000)
    return [{"file_name": nombre, "file_type": "wav", "file_size": len(wav),
             "current_block_index": i, "total_block_number": len(partes),
             "block_content": p, "current_block_size": len(p), "file_md5": md5,
             "create_time": ahora} for i, p in enumerate(partes, 1)]


class AvisoListo:
    """Luz y/o ladrido cuando el robot vuelve a aceptar gestos.

    real=False (simulado, dry-run, webcam sin robot): solo la linea de texto.
    """

    def __init__(self, cfg: dict | None, real: bool, raiz: Path, timeout_s: float = 3.0,
                 log=print) -> None:
        cfg = cfg or {}
        self.activa = bool(cfg.get("activa", False))
        self.cl = dict(cfg.get("luz") or {})
        self.cs = dict(cfg.get("sonido") or {})
        self.luz_on = self.activa and bool(self.cl.get("activa", False))
        self.son_on = self.activa and bool(self.cs.get("activa", False))
        self.real = real
        self.raiz = raiz
        self.timeout_s = timeout_s
        self.log = log
        self.vui = None
        self.audio = None
        self.uid: str | None = None
        self.brillo_previo: int | None = None
        self.avisos = 0
        self._hilo: threading.Thread | None = None
        self._fallos: set[str] = set()

    # ------------------------------------------------------------------
    def preparar(self) -> list[str]:
        """Crea los clientes y deja el ladrido subido. Devuelve las lineas
        de resumen para imprimir al arrancar."""
        if not self.activa:
            return ["aviso listo: no"]
        partes = []
        if not self.real:
            return ["aviso listo: solo texto (sin robot)"]
        if self.luz_on:
            try:
                self.vui = crear_vui(self.timeout_s)
                codigo, b = self.vui.GetBrightness()
                if int(codigo) == 0 and b is not None:
                    self.brillo_previo = int(b)
                partes.append(f"luz (brillo {self.cl.get('brillo', 10)}, "
                              f"antes {self.brillo_previo if self.brillo_previo is not None else '?'})")
            except Exception as e:
                self.vui = None
                partes.append(f"luz NO ({e})")
        if self.son_on:
            try:
                self.audio = crear_audiohub(self.timeout_s)
                self.uid = self._uid_ladrido(subir=True)
                partes.append(f"ladrido (unique_id {self.uid})" if self.uid
                              else "ladrido NO (no esta en la lista del robot)")
            except Exception as e:
                self.audio = None
                partes.append(f"ladrido NO ({e})")
        return [f"aviso listo: {', '.join(partes) or 'nada activo'}"]

    def _uid_ladrido(self, subir: bool, info=None) -> str | None:
        nombre = str(self.cs.get("nombre", "uc13_ladrido"))
        codigo, datos = self.audio.llamar(API_LISTA, {})
        if info is not None:
            info.append(f"lista (1001): codigo {codigo}, datos {str(datos)[:300]}")
        if int(codigo) != 0:
            raise RuntimeError(f"lista de audios: codigo {codigo}")
        uid = buscar_unique_id(datos, nombre)
        if uid or not subir:
            return uid
        wav = (self.raiz / str(self.cs["wav"])).read_bytes()
        for p in trozos_subida(wav, nombre):
            codigo, datos = self.audio.llamar(API_SUBIR, p)
            if info is not None:
                info.append(f"subir trozo {p['current_block_index']}/{p['total_block_number']} "
                            f"(2001): codigo {codigo}, datos {str(datos)[:200]}")
            if int(codigo) != 0:
                raise RuntimeError(f"subir el wav: codigo {codigo} en el trozo "
                                   f"{p['current_block_index']}")
        return self._uid_ladrido(subir=False, info=info)

    # ------------------------------------------------------------------
    def avisar(self) -> None:
        """No bloquea: luz y ladrido en un hilo. Si sigue el anterior, se omite."""
        if not self.activa:
            return
        self.avisos += 1
        self.log("  >> listo: acepto gestos otra vez")
        if not self.real or (self.vui is None and self.uid is None):
            return
        if self._hilo is not None and self._hilo.is_alive():
            return
        self._hilo = threading.Thread(target=self._avisar, daemon=True)
        self._hilo.start()

    def _avisar(self) -> None:
        if self.audio is not None and self.uid:
            self._probar("ladrido", lambda: self.audio.llamar(API_REPRODUCIR,
                                                               {"unique_id": self.uid})[0])
        if self.vui is not None:
            brillo = int(self.cl.get("brillo", 10))
            vuelta = self.brillo_previo if self.brillo_previo is not None else 0
            for _ in range(int(self.cl.get("parpadeos", 2))):
                self._probar("luz", lambda: self.vui.SetBrightness(brillo))
                time.sleep(float(self.cl.get("encendida_s", 0.25)))
                self._probar("luz", lambda: self.vui.SetBrightness(vuelta))
                time.sleep(float(self.cl.get("encendida_s", 0.25)))

    def _probar(self, que: str, llamada) -> int:
        try:
            codigo = int(llamada() or 0)
        except Exception as e:
            codigo, texto = -1, str(e)
        else:
            texto = f"codigo {codigo}"
        if codigo != 0 and que not in self._fallos:
            self._fallos.add(que)           # una vez: no llenar la salida
            self.log(f"  [!] aviso listo, {que}: {texto} (sigo sin {que} si vuelve a fallar)")
        return codigo

    def cerrar(self) -> None:
        """Deja la luz como estaba."""
        if self._hilo is not None:
            self._hilo.join(timeout=2.0)
        if self.vui is not None and self.brillo_previo is not None:
            self._probar("luz", lambda: self.vui.SetBrightness(self.brillo_previo))


# ===========================================================================
def probar_aviso(cfg: dict | None, raiz: Path) -> int:
    """--probar-aviso: NO mueve el robot. Luz, lista de audios, subida del
    ladrido si falta y reproduccion, con cada codigo y respuesta."""
    cfg = dict(cfg or {})
    cfg["activa"] = True
    cfg["luz"] = dict(cfg.get("luz") or {}, activa=True)
    cfg["sonido"] = dict(cfg.get("sonido") or {}, activa=True)
    av = AvisoListo(cfg, real=True, raiz=raiz)
    ok = True
    print("--probar-aviso: NO mueve el robot.\n")
    print("1. luz (VuiClient, SDK oficial)")
    try:
        av.vui = crear_vui(av.timeout_s)
        codigo, b = av.vui.GetBrightness()
        print(f"   GetBrightness: codigo {codigo}, brillo {b}")
        av.brillo_previo = int(b) if int(codigo) == 0 and b is not None else 0
        for nivel in (int(av.cl.get("brillo", 10)), av.brillo_previo,
                      int(av.cl.get("brillo", 10)), av.brillo_previo):
            print(f"   SetBrightness({nivel}): codigo {av.vui.SetBrightness(nivel)}")
            time.sleep(0.5)
    except Exception as e:
        ok = False
        print(f"   FALLO: {e}")
    print("\n2. ladrido (audiohub, NO oficial)")
    info: list[str] = []
    try:
        av.audio = crear_audiohub(av.timeout_s)
        uid = av._uid_ladrido(subir=True, info=info)
        for l in info:
            print(f"   {l}")
        if not uid:
            ok = False
            print(f"   NO encuentro '{av.cs.get('nombre', 'uc13_ladrido')}' en la lista "
                  "(mira el formato de 'datos' arriba)")
        else:
            print(f"   unique_id: {uid}")
            for i in range(2):
                codigo, datos = av.audio.llamar(API_REPRODUCIR, {"unique_id": uid})
                print(f"   reproducir (1002) {i + 1}/2: codigo {codigo}, datos {str(datos)[:200]}")
                time.sleep(1.5)
    except Exception as e:
        for l in info:
            print(f"   {l}")
        ok = False
        print(f"   FALLO: {e}")
    print("\n" + ("OK por codigos. ¿Se ha visto la luz y se ha oido el ladrido? Dimelo."
                  if ok else "Algo ha fallado: pasame esta salida."))
    return 0 if ok else 1
