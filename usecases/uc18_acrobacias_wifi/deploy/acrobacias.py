#!/usr/bin/env python3
"""usecases/uc18_acrobacias_wifi/deploy/acrobacias.py — probar UNA acrobacia de Sport Mode en el Go2 real.

Aparte a propósito: uc09, uc13, uc15 y uc16 prohíben las acrobacias y sus
pruebas lo comprueban. Esto no importa nada de ellos.

    --acrobacia frontflip   SportClient.FrontFlip()  api_id 1030
    --acrobacia backflip    SportClient.BackFlip()   api_id 2043
(sdk: unitree_sdk2py/go2/sport/sport_api.py:35 y :43; sport_client.py:222 y :257)

SECUENCIA (con --enviar)
------------------------
    1. lee rt/sportmodestate y rt/lowstate. Si no llega estado: NO arranca
    2. diagnóstico de solo lectura: sport API del robot, MotionSwitcher.
       CheckMode y evitar obstáculos (SwitchGet). No cambia nada
    3. comprueba: de pie (body_height y cuerpo recto), estado reciente,
       batería >= 50 % (si no se puede leer, tampoco se manda)
    4. pide escribir el nombre de la acrobacia
    5. BalanceStand -> espera -> vuelve a comprobar que está de pie
    6. la acrobacia, con su código de respuesta y su duración
    7. observa el estado unos segundos (~50 Hz, en segundo plano desde el
       BalanceStand)
    8. de pie: StopMove. NO de pie: no manda NADA más; el mando es tuyo
    9. guarda experiments/uc18_acrobacias_wifi/<fecha>_<sha>_<acrobacia>/
       (manifest.json y serie.csv)

LISTA BLANCA: la acrobacia elegida, BalanceStand y StopMove. Nada más se manda
por SportClient. No se toca MotionSwitcher (CheckMode es solo lectura) ni el
servicio de evitar obstáculos (SwitchGet es solo lectura).

--dry-run (por defecto): solo ESCUCHA los topics de estado. No crea ningún
cliente RPC ni manda nada, así que tampoco consulta CheckMode ni SwitchGet.

Códigos: 0 = aceptado. 3104 = sin respuesta a tiempo: NO quiere decir que no
lo haya hecho (mira el estado de después). 3203 = el servicio activo (mcf) no
implementa esa API. Tabla completa en CODIGOS_RPC.

Uso (dentro de la caja, ./run.sh <interfaz>):
    python3 -u usecases/uc18_acrobacias_wifi/deploy/acrobacias.py --acrobacia frontflip              # dry-run
    python3 -u usecases/uc18_acrobacias_wifi/deploy/acrobacias.py --acrobacia frontflip --enviar

La parada de emergencia real es el mando: L2 + B (damping).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # usecases/uc18_acrobacias_wifi
REPO = Path(__file__).resolve().parents[3]          # raiz del repo (src/go2core)
sys.path.insert(0, str(REPO / "src"))

CONFIG = ROOT / "configs" / "acrobacias.yaml"

# argumento -> método de SportClient. Solo estas dos, a propósito.
ACROBACIAS = {"frontflip": "FrontFlip", "backflip": "BackFlip"}
API_IDS = {"FrontFlip": 1030, "BackFlip": 2043, "BalanceStand": 1002, "StopMove": 1003}

BATERIA_MIN_ABSOLUTA = 50.0   # SAFETY.md: > 50 %. La config no puede bajarlo.

# unitree_sdk2py/rpc/internal.py:15-31 y go2/sport/sport_api.py:60-63
CODIGOS_RPC = {
    0: "ok (aceptado)",
    -1: "excepcion en el SDK (ver mensaje)",
    3001: "error desconocido",
    3102: "el cliente no pudo enviar",
    3103: "API no registrada en el cliente",
    3104: "SIN RESPUESTA a tiempo (timeout): NO quiere decir que no lo haya hecho",
    3105: "respuesta que no corresponde",
    3106: "datos de respuesta erroneos",
    3107: "lease no valido",
    3201: "el robot no pudo responder",
    3202: "error interno del robot",
    3203: "el robot NO IMPLEMENTA esta API en el servicio activo",
    3204: "parametros rechazados por el robot",
    3205: "lease denegado (otro cliente tiene el control)",
    3206: "lease inexistente",
    3207: "lease ya existe",
    4101: "sport: error de trayectoria en el cliente",
    4201: "sport: el servidor se ha pasado de tiempo",
    4202: "sport: el servidor no esta inicializado",
}


def texto_codigo(codigo: int) -> str:
    return f"{codigo} = {CODIGOS_RPC.get(codigo, 'codigo no documentado en el SDK')}"


def _f(x, fmt: str = ".3f") -> str:
    return "?" if x is None else format(x, fmt)


# ===========================================================================
# Estado (solo lectura)
# ===========================================================================
class EstadoRobot:
    """Escucha rt/sportmodestate (altura, IMU) y rt/lowstate (batería)."""

    def __init__(self) -> None:
        from unitree_sdk2py.core.channel import ChannelSubscriber
        from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_, SportModeState_
        self._lock = threading.Lock()
        self._altura = None
        self._rpy = None
        self._mode = None
        self._t = 0.0
        self._soc = None
        self._t_low = 0.0
        self.sub = ChannelSubscriber("rt/sportmodestate", SportModeState_)
        self.sub.Init(self._on_sport, 10)
        self.sub_low = ChannelSubscriber("rt/lowstate", LowState_)
        self.sub_low.Init(self._on_low, 10)

    def _on_sport(self, m) -> None:
        with self._lock:
            self._altura = float(m.body_height)
            self._mode = int(m.mode)
            try:
                self._rpy = tuple(float(v) for v in m.imu_state.rpy)
            except Exception:
                self._rpy = None
            self._t = time.monotonic()

    def _on_low(self, m) -> None:
        try:
            soc = float(m.bms_state.soc)
        except Exception:
            return
        with self._lock:
            self._soc, self._t_low = soc, time.monotonic()

    def leer(self) -> dict:
        with self._lock:
            ahora = time.monotonic()
            return {"altura": self._altura, "rpy": self._rpy, "mode": self._mode,
                    "edad": ahora - self._t if self._t else math.inf,
                    "soc": self._soc,
                    "edad_low": ahora - self._t_low if self._t_low else math.inf}


def esperar_estado(estado, cfg: dict) -> dict | None:
    """Primer estado reciente de sportmodestate (y, si llega, la batería)."""
    fin = time.monotonic() + float(cfg["espera_estado_s"])
    max_edad = float(cfg["estado_max_edad_s"])
    while True:
        s = estado.leer()
        listo = s["altura"] is not None and s["edad"] <= max_edad
        if listo and (s["soc"] is not None or time.monotonic() >= fin):
            return s
        if time.monotonic() >= fin:
            return s if listo else None
        time.sleep(0.05)


def de_pie(s: dict | None, cfg: dict) -> tuple[bool, str]:
    """(está de pie, explicación). Sin estado reciente: NO."""
    if s is None or s.get("altura") is None:
        return False, "no hay estado del robot"
    if s["edad"] > float(cfg["estado_max_edad_s"]):
        return False, f"el estado es viejo ({s['edad']:.2f} s)"
    lo, hi = (float(v) for v in cfg["de_pie_m"])
    h = s["altura"]
    if not lo <= h <= hi:
        return False, f"body_height {h:.3f} m fuera de [{lo}, {hi}]"
    rpy = s.get("rpy")
    if rpy is None:
        return False, "no se puede leer la IMU (roll/pitch)"
    lim = float(cfg["max_inclinacion_de_pie_rad"])
    if abs(rpy[0]) > lim or abs(rpy[1]) > lim:
        return False, (f"cuerpo inclinado: roll {math.degrees(rpy[0]):+.0f} grados, "
                       f"pitch {math.degrees(rpy[1]):+.0f} grados "
                       f"(max {math.degrees(lim):.0f})")
    return True, f"body_height {h:.3f} m, cuerpo recto"


def texto_estado(s: dict | None) -> str:
    if s is None:
        return "sin estado"
    rpy = s.get("rpy")
    ang = ("roll ? pitch ?" if rpy is None else
           f"roll {math.degrees(rpy[0]):+.0f} pitch {math.degrees(rpy[1]):+.0f} grados")
    return (f"body_height {_f(s.get('altura'))} m, {ang}, "
            f"edad {_f(s.get('edad'), '.2f')} s")


def bateria_minima(cfg: dict) -> float:
    return max(BATERIA_MIN_ABSOLUTA, float(cfg.get("bateria_min_pct", BATERIA_MIN_ABSOLUTA)))


# ===========================================================================
# Salida: lista blanca
# ===========================================================================
class _ListaBlanca:
    def __init__(self, acrobacia: str) -> None:
        if acrobacia not in ACROBACIAS:
            raise ValueError(f"acrobacia no permitida: {acrobacia}")
        self.acrobacia = ACROBACIAS[acrobacia]
        self.permitidas = frozenset({self.acrobacia, "BalanceStand", "StopMove"})

    def _comprobar(self, nombre: str) -> None:
        if nombre not in self.permitidas:
            raise ValueError(f"llamada no permitida: {nombre} "
                             f"(solo {', '.join(sorted(self.permitidas))})")


class SalidaRobot(_ListaBlanca):
    """SportClient por DDS. Solo manda lo de la lista blanca."""

    nombre = "robot real (SportClient por DDS)"
    envia = True

    def __init__(self, acrobacia: str, sport=None, crear_ms=None, crear_oa=None) -> None:
        super().__init__(acrobacia)
        if sport is None:
            from unitree_sdk2py.go2.sport.sport_client import SportClient
            sport = SportClient()
            sport.SetTimeout(2.0)
            sport.Init()
        self.sport = sport
        self._crear_ms = crear_ms or _crear_motion_switcher
        self._crear_oa = crear_oa or _crear_evitar_obstaculos

    def llamar(self, nombre: str, timeout_s: float) -> int:
        self._comprobar(nombre)
        self.sport.SetTimeout(float(timeout_s))
        print(f"  -> SportClient.{nombre}()  (api_id {API_IDS[nombre]}, timeout {timeout_s} s)",
              flush=True)
        try:
            r = getattr(self.sport, nombre)()
        except Exception as e:
            print(f"  [!] {nombre} lanzo {type(e).__name__}: {e}")
            return -1
        return -1 if r is None else int(r)

    def diagnostico(self) -> dict:
        """Solo lectura. No cambia nada en el robot."""
        d: dict = {}
        try:
            codigo, ver = self.sport.GetServerApiVersion()
            d["sport_api_robot"] = ver if int(codigo) == 0 else f"codigo {texto_codigo(int(codigo))}"
        except Exception as e:
            d["sport_api_robot"] = f"error {e}"
        try:
            codigo, datos = self._crear_ms().CheckMode()
            d["check_mode"] = datos if int(codigo) == 0 else f"codigo {texto_codigo(int(codigo))}"
        except Exception as e:
            d["check_mode"] = f"error {e}"
        try:
            codigo, activo = self._crear_oa().SwitchGet()
            d["evitar_obstaculos"] = (bool(activo) if int(codigo) == 0
                                      else f"codigo {texto_codigo(int(codigo))}")
        except Exception as e:
            d["evitar_obstaculos"] = f"error {e}"
        return d


class SalidaNula(_ListaBlanca):
    """--dry-run: no crea clientes RPC ni manda nada."""

    nombre = "DRY RUN (no se envia nada)"
    envia = False

    def llamar(self, nombre: str, timeout_s: float) -> int:
        self._comprobar(nombre)
        print(f"  [DRY RUN] haria: SportClient.{nombre}()  (api_id {API_IDS[nombre]})")
        return 0

    def diagnostico(self) -> dict:
        return {"nota": "DRY RUN: no se consulta nada por RPC (ni CheckMode ni evitar "
                        "obstaculos); con --enviar se consultan antes de confirmar"}


def _crear_motion_switcher():
    from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient
    ms = MotionSwitcherClient()
    ms.SetTimeout(3.0)
    ms.Init()
    return ms


def _crear_evitar_obstaculos():
    from unitree_sdk2py.go2.obstacles_avoid.obstacles_avoid_client import ObstaclesAvoidClient
    oa = ObstaclesAvoidClient()
    oa.SetTimeout(3.0)
    oa.Init()
    return oa


# ===========================================================================
# Muestreo en segundo plano
# ===========================================================================
class Muestreo:
    def __init__(self, estado, periodo_s: float) -> None:
        self.estado = estado
        self.periodo = float(periodo_s)
        self.serie: list[dict] = []
        self.marcas: list[tuple[float, str]] = []
        self._t0 = time.monotonic()
        self._fin = threading.Event()
        self._hilo = threading.Thread(target=self._bucle, daemon=True)

    def t(self) -> float:
        return time.monotonic() - self._t0

    def marca(self, texto: str) -> None:
        self.marcas.append((self.t(), texto))

    def _fase(self) -> str:
        return self.marcas[-1][1] if self.marcas else ""

    def _bucle(self) -> None:
        while not self._fin.is_set():
            s = self.estado.leer()
            rpy = s.get("rpy") or (None, None, None)
            self.serie.append({"t": self.t(), "fase": self._fase(), "altura": s.get("altura"),
                               "roll": rpy[0], "pitch": rpy[1], "yaw": rpy[2],
                               "edad": s.get("edad")})
            self._fin.wait(self.periodo)

    def empezar(self) -> None:
        self._t0 = time.monotonic()
        self._hilo.start()

    def parar(self) -> None:
        self._fin.set()
        if self._hilo.is_alive():
            self._hilo.join(timeout=1.0)


# ===========================================================================
# Ejecución
# ===========================================================================
def ejecutar(acrobacia: str, cfg: dict, estado, salida, entrada=input,
             dir_experimentos: Path | None = None) -> int:
    """0 = acrobacia aceptada y de pie al final. 1 = no se ha mandado, o algo
    ha ido mal. 2 = el robot NO está de pie al final. 130 = Ctrl-C."""
    nombre = ACROBACIAS[acrobacia]
    print(f"acrobacias — {nombre} (api_id {API_IDS[nombre]})")
    print(f"  salida: {salida.nombre}")
    print(f"  lista blanca: {', '.join(sorted(salida.permitidas))}\n")

    # 1. estado
    s0 = esperar_estado(estado, cfg)
    if s0 is None:
        print("NO se puede leer el estado del robot (rt/sportmodestate) en "
              f"{cfg['espera_estado_s']} s. No arranco.\n"
              "  Revisa el cable, la interfaz (./run.sh <interfaz>) y que el robot este encendido.")
        return 1
    print(f"estado: {texto_estado(s0)}")
    soc = s0.get("soc")
    bat_min = bateria_minima(cfg)
    print(f"bateria: {'NO se puede leer (rt/lowstate)' if soc is None else f'{soc:.0f} %'}"
          f"  (minimo {bat_min:.0f} %)")

    # 2. diagnóstico (solo lectura)
    diag = salida.diagnostico()
    print("\n== diagnostico (solo lectura) ==")
    if "nota" in diag:
        print(f"  {diag['nota']}")
    else:
        print(f"  sport API del robot: {diag.get('sport_api_robot')}")
        print(f"  MotionSwitcher.CheckMode: {diag.get('check_mode')}  (no se toca)")
        oa = diag.get("evitar_obstaculos")
        if oa is True:
            print("  evitar obstaculos: ENCENDIDO  <- puede interferir con la acrobacia; "
                  "no se cambia desde aqui")
        elif oa is False:
            print("  evitar obstaculos: apagado")
        else:
            print(f"  evitar obstaculos: no se sabe ({oa})")

    # 3. comprobaciones
    bloqueos = []
    ok_pie, motivo = de_pie(s0, cfg)
    if not ok_pie:
        bloqueos.append(f"no esta de pie: {motivo}")
    if soc is None:
        bloqueos.append("no se puede leer la bateria")
    elif soc < bat_min:
        bloqueos.append(f"bateria {soc:.0f} % < {bat_min:.0f} %")
    print("\n== comprobaciones ==")
    print(f"  de pie: {'si' if ok_pie else 'NO'} ({motivo})")
    if bloqueos:
        for b in bloqueos:
            print(f"  [X] {b}")
        print("\nNo se manda nada." + ("" if salida.envia else
                                       " (DRY RUN: con --enviar tampoco se mandaria.)"))
        return 1
    print("  todo bien")

    print(f"\nPlan: BalanceStand, espera {cfg['espera_balance_s']} s, comprobar de pie, "
          f"{nombre}, observar {cfg['observar_despues_s']} s; de pie: StopMove; "
          "si no esta de pie: NADA mas (el mando es tuyo).")
    if salida.envia:
        print("\n  ATENCION: el robot va a hacer un "
              f"{nombre}. Mando en la mano (L2 + B = damping), 2 m libres, nadie cerca.")
    try:
        r = entrada(f"\nEscribe '{acrobacia}' para confirmar (otra cosa cancela): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelado. No se ha mandado nada.")
        return 1
    if r != acrobacia:
        print(f"Has escrito {r!r}, no {acrobacia!r}. Cancelado: no se ha mandado nada.")
        return 1

    if not salida.envia:
        salida.llamar("BalanceStand", cfg["timeout_balance_s"])
        print(f"  [DRY RUN] esperaria {cfg['espera_balance_s']} s y comprobaria que sigue de pie")
        salida.llamar(nombre, cfg["timeout_acrobacia_s"])
        print(f"  [DRY RUN] observaria {cfg['observar_despues_s']} s; de pie: StopMove; "
              "si no: nada")
        print("\nDRY RUN: no se ha enviado nada.")
        return 0

    # 4. envío
    reg: dict = {"acrobacia": nombre, "api_id": API_IDS[nombre], "diagnostico": diag,
                 "estado_antes": s0, "bateria_pct": soc, "codigos": {}, "duraciones_s": {}}
    s1 = estado.leer()
    ok, motivo = de_pie(s1, cfg)
    if not ok:
        print(f"\nAl confirmar ya no esta de pie ({motivo}). No se manda nada.")
        return 1

    mu = Muestreo(estado, float(cfg["periodo_muestreo_s"]))
    mu.empezar()
    try:
        mu.marca("BalanceStand")
        t = time.monotonic()
        c_bs = salida.llamar("BalanceStand", cfg["timeout_balance_s"])
        reg["codigos"]["BalanceStand"] = c_bs
        reg["duraciones_s"]["BalanceStand"] = time.monotonic() - t
        print(f"  BalanceStand: {texto_codigo(c_bs)} ({reg['duraciones_s']['BalanceStand'] * 1000:.0f} ms)")
        if c_bs != 0:
            print(f"\nBalanceStand NO aceptado: no mando el {nombre}.")
            reg["resultado"] = "balancestand_rechazado"
            return 1

        mu.marca("espera")
        time.sleep(float(cfg["espera_balance_s"]))
        s2 = estado.leer()
        ok, motivo = de_pie(s2, cfg)
        reg["estado_antes_acrobacia"] = s2
        if not ok:
            print(f"\nTras BalanceStand no esta de pie ({motivo}): no mando el {nombre}.")
            reg["resultado"] = "no_de_pie_tras_balancestand"
            return 1

        mu.marca(nombre)
        t = time.monotonic()
        c_ac = salida.llamar(nombre, cfg["timeout_acrobacia_s"])
        reg["codigos"][nombre] = c_ac
        reg["duraciones_s"][nombre] = time.monotonic() - t
        print(f"  {nombre}: {texto_codigo(c_ac)} ({reg['duraciones_s'][nombre]:.2f} s)")

        mu.marca("despues")
        print(f"  observando {cfg['observar_despues_s']} s...", flush=True)
        time.sleep(float(cfg["observar_despues_s"]))
        s3 = estado.leer()
        ok_fin, motivo_fin = de_pie(s3, cfg)
        reg["estado_despues"] = s3
        reg["de_pie_despues"] = ok_fin
        print(f"\n  despues: {texto_estado(s3)}")

        if ok_fin:
            mu.marca("StopMove")
            c_sm = salida.llamar("StopMove", cfg["timeout_balance_s"])
            reg["codigos"]["StopMove"] = c_sm
            print(f"  StopMove: {texto_codigo(c_sm)}")
        else:
            print("\n" + "!" * 70)
            print(f"  EL ROBOT NO ESTA DE PIE ({motivo_fin}).")
            print("  No mando nada mas ni intento levantarlo. El mando es tuyo:")
            print("  L2 + B = damping. Levantalo tu cuando sea seguro.")
            print("!" * 70)

        print("\n== resultado ==")
        print(f"  {nombre}: {texto_codigo(c_ac)}")
        if c_ac == 3104:
            print("  -> sin respuesta a tiempo: NO SE SABE si lo ha hecho. Mira la serie "
                  "(altura, roll, pitch) y lo que has visto.")
        elif c_ac == 3203:
            print("  -> el servicio activo (CheckMode arriba) no implementa esta API. "
                  "No se ha tocado MotionSwitcher: hay que hablarlo.")
        elif c_ac != 0:
            print("  -> rechazado o con error; mira el codigo.")
        reg["resultado"] = ("ok" if c_ac == 0 and ok_fin else
                            "no_de_pie_despues" if not ok_fin else f"codigo_{c_ac}")
        return 0 if c_ac == 0 and ok_fin else (2 if not ok_fin else 1)
    except KeyboardInterrupt:
        reg["resultado"] = "interrumpido"
        print("\n\nCtrl-C: no mando nada mas. Lo que ya se ha mandado puede seguir "
              "ejecutandose: el mando es tuyo (L2 + B = damping).")
        return 130
    finally:
        mu.parar()
        reg["marcas"] = mu.marcas
        _guardar(reg, mu.serie, acrobacia, dir_experimentos)


def _guardar(reg: dict, serie: list[dict], acrobacia: str, base: Path | None) -> None:
    try:
        from go2core.logging.run import git_dirty, git_sha
        sha, sha_largo, sucio = git_sha(), git_sha(short=False), git_dirty()
    except Exception:
        sha, sha_largo, sucio = "nogit", None, None
    base = base or (REPO / "experiments" / "uc18_acrobacias_wifi")
    destino = base / f"{datetime.now():%Y-%m-%dT%H%M%S}_{sha}_{acrobacia}"
    destino.mkdir(parents=True, exist_ok=True)
    cols = ["t", "fase", "altura", "roll", "pitch", "yaw", "edad"]
    with open(destino / "serie.csv", "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["t_s", "fase", "body_height_m", "roll_rad", "pitch_rad", "yaw_rad",
                    "edad_estado_s"])
        for x in serie:
            w.writerow(["" if x[c] is None else
                        (f"{x[c]:.4f}" if isinstance(x[c], float) else x[c]) for c in cols])
    (destino / "manifest.json").write_text(json.dumps({
        "herramienta": "usecases/uc18_acrobacias_wifi/deploy/acrobacias.py",
        "fecha": datetime.now().isoformat(timespec="seconds"),
        "git": {"sha": sha_largo, "dirty": sucio},
        **reg,
    }, indent=2, ensure_ascii=False, default=str))
    print(f"\n  escrito: {destino}")


# ===========================================================================
# main
# ===========================================================================
def crear_estado(domain: int, iface: str):
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    ChannelFactoryInitialize(domain, iface)
    return EstadoRobot()


def crear_salida(acrobacia: str, enviar: bool):
    return SalidaRobot(acrobacia) if enviar else SalidaNula(acrobacia)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--acrobacia", required=True, choices=sorted(ACROBACIAS))
    g = p.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true",
                   help="(por defecto) solo escucha el estado; no manda nada")
    g.add_argument("--enviar", action="store_true",
                   help="manda de verdad BalanceStand y la acrobacia")
    p.add_argument("--iface", default=None, help="cable: interfaz Ethernet (DDS)")
    p.add_argument("--conexion", choices=["cable", "wifi"], default="cable",
                   help="cable: DDS por Ethernet (por defecto). wifi: WebRTC por WiFi")
    p.add_argument("--red", choices=["sta", "ap"], default="sta",
                   help="wifi: sta = robot en tu WiFi (--ip); ap = PC en la WiFi del robot (192.168.12.1)")
    p.add_argument("--ip", default=None,
                   help="wifi + sta: IP del Go2 en tu red (o UNITREE_ROBOT_IP)")
    p.add_argument("--config", default=str(CONFIG))
    return p


def main_wifi(args, cfg: dict, ejecutar_fn=ejecutar) -> int:
    """Igual que main, pero el estado y la salida van por WiFi (WebRTC)."""
    import os
    import acrobacias_wifi as W

    ip = "192.168.12.1" if args.red == "ap" else (
        args.ip or os.environ.get("UNITREE_ROBOT_IP"))
    if not ip:
        print("ERROR: con --conexion wifi y --red sta hace falta --ip <IP> (o UNITREE_ROBOT_IP)")
        return 2
    print(f"CONEXION: WiFi ({args.red}), robot {ip}")
    if not args.enviar:
        print("DRY RUN (por defecto): solo se escucha el estado. Para mandar: --enviar\n")
    conexion = W.Conexion(ip, os.environ.get("UNITREE_AES_128_KEY") or None, red=args.red)
    try:
        conexion.conectar()
        estado = W.EstadoWebRTC()
        estado.suscribir(conexion.conn)
        salida = W.SalidaWebRTC(args.acrobacia, conexion) if args.enviar \
            else SalidaNula(args.acrobacia)
        return ejecutar_fn(args.acrobacia, cfg, estado, salida)
    finally:
        conexion.cerrar()


def main(argv: list[str] | None = None) -> int:
    import yaml

    args = parser().parse_args(argv)
    cfg = yaml.safe_load(Path(args.config).read_text())
    if args.conexion == "wifi":
        return main_wifi(args, cfg)
    from go2core import paths
    from go2core.control import contract as ct
    dds = ct.load_contract(paths.CONTRACT)["dds"]["real"]
    iface = args.iface or paths.iface() or dds["interface"]
    domain = paths.domain() if paths.domain() is not None else dds["domain_id"]
    print(f"DDS: domain {domain}, {iface}")
    if not args.enviar:
        print("DRY RUN (por defecto): solo se escucha el estado. Para mandar: --enviar\n")
    estado = crear_estado(domain, iface)
    salida = crear_salida(args.acrobacia, args.enviar)
    return ejecutar(args.acrobacia, cfg, estado, salida)


if __name__ == "__main__":
    sys.exit(main())
