"""tests/test_acrobacias.py — pruebas de tools/acrobacias.py SIN ROBOT.

Estado falso, SportClient / MotionSwitcher / ObstaclesAvoid falsos que
registran cada llamada. No abre DDS. Lo que escribe va a un directorio
temporal. Comprueba también que uc09, uc13, uc15 y uc16 siguen sin acrobacias.

Desde fuera, sin red y con el repo en solo lectura (~10 s):

    docker run --rm --network none -v "$PWD":/workspace:ro -w /workspace \\
        -e PYTHONDONTWRITEBYTECODE=1 ghcr.io/bingenperez/go2-research-gestos:latest \\
        python3 tests/test_acrobacias.py

Sale con código 0 si todo pasa y 1 si algo falla.
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # usecases/uc18_acrobacias_wifi
REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "deploy"))
import acrobacias as A  # noqa: E402

import yaml  # noqa: E402

CFG = yaml.safe_load((ROOT / "configs" / "acrobacias.yaml").read_text())
CFG_RAPIDA = dict(CFG, espera_estado_s=0.3, espera_balance_s=0.05,
                  observar_despues_s=0.1, periodo_muestreo_s=0.01)

FALLOS: list[str] = []


def check(ok: bool, msg: str) -> None:
    if not ok:
        FALLOS.append(msg)
        print(f"  FALLO: {msg}")


# ---------------------------------------------------------------------------
class EstadoFalso:
    def __init__(self, altura=0.315, rpy=(0.0, 0.0, 0.0), soc=80.0, edad=0.01):
        self.altura, self.rpy, self.soc, self.edad = altura, rpy, soc, edad

    def leer(self) -> dict:
        return {"altura": self.altura, "rpy": self.rpy, "mode": 0, "edad": self.edad,
                "soc": self.soc, "edad_low": 0.01 if self.soc is not None else math.inf}


class SportFalso:
    def __init__(self, estado=None, codigos=None, al_llamar=None):
        self.llamadas: list[str] = []
        self.timeouts: list[float] = []
        self.estado = estado
        self.codigos = codigos or {}
        self.al_llamar = al_llamar or {}

    def SetTimeout(self, t):
        self.timeouts.append(t)

    def GetServerApiVersion(self):
        return 0, "1.0.0.1"

    def __getattr__(self, nombre):
        if nombre.startswith("_") or not nombre[0].isupper():
            raise AttributeError(nombre)

        def f(*a):
            self.llamadas.append(nombre)
            if nombre in A.ACROBACIAS.values():
                time.sleep(0.05)        # en el robot la llamada bloquea
            if nombre in self.al_llamar:
                self.al_llamar[nombre](self.estado)
            return self.codigos.get(nombre, 0)
        return f


class MSFalso:
    def __init__(self):
        self.llamadas = []

    def CheckMode(self):
        self.llamadas.append("CheckMode")
        return 0, {"form": "0", "name": "mcf"}


class OAFalso:
    def __init__(self, activo=True):
        self.activo, self.llamadas = activo, []

    def SwitchGet(self):
        self.llamadas.append("SwitchGet")
        return 0, self.activo


def correr(acro="frontflip", estado=None, sport=None, respuesta=None, cfg=None,
           dry=False, oa=None):
    estado = estado or EstadoFalso()
    ms, oa = MSFalso(), oa or OAFalso()
    if dry:
        salida = A.SalidaNula(acro)
    else:
        sport = sport or SportFalso(estado)
        sport.estado = estado
        salida = A.SalidaRobot(acro, sport=sport, crear_ms=lambda: ms, crear_oa=lambda: oa)
    tmp = Path(tempfile.mkdtemp())
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = A.ejecutar(acro, cfg or CFG_RAPIDA, estado, salida,
                        entrada=lambda _p: acro if respuesta is None else respuesta,
                        dir_experimentos=tmp)
    return rc, (sport.llamadas if sport else []), out.getvalue(), tmp, ms, oa


# ---------------------------------------------------------------------------
def t_lista_blanca():
    for acro, otra in (("frontflip", "BackFlip"), ("backflip", "FrontFlip")):
        sp = SportFalso()
        sal = A.SalidaRobot(acro, sport=sp, crear_ms=MSFalso, crear_oa=OAFalso)
        for mala in (otra, "Sit", "Damp", "Move", "Euler", "LeftFlip", "HandStand",
                     "FrontJump", "StandUp", "RecoveryStand", "FreeJump"):
            for s in (sal, A.SalidaNula(acro)):
                try:
                    s.llamar(mala, 1.0)
                    check(False, f"{acro}: {mala} permitida")
                except ValueError:
                    pass
        check(sp.llamadas == [], f"{acro}: llego algo al SportClient: {sp.llamadas}")
        check(sal.permitidas == {A.ACROBACIAS[acro], "BalanceStand", "StopMove"},
              f"{acro}: lista blanca {sal.permitidas}")
    for mala in ("leftflip", "handstand", "frontjump", "FrontFlip", ""):
        try:
            A.SalidaNula(mala)
            check(False, f"acrobacia {mala!r} aceptada")
        except ValueError:
            pass


def t_api_ids():
    from unitree_sdk2py.go2.sport import sport_api as S
    check(S.SPORT_API_ID_FRONTFLIP == A.API_IDS["FrontFlip"] == 1030, "id FrontFlip")
    check(S.SPORT_API_ID_BACKFLIP == A.API_IDS["BackFlip"] == 2043, "id BackFlip")
    check(S.SPORT_API_ID_BALANCESTAND == A.API_IDS["BalanceStand"], "id BalanceStand")
    check(S.SPORT_API_ID_STOPMOVE == A.API_IDS["StopMove"], "id StopMove")


def t_sin_estado():
    rc, ll, out, *_ = correr(estado=EstadoFalso(altura=None))
    check(rc == 1 and ll == [] and "No arranco" in out, "sin estado: debe negarse")
    rc, ll, out, *_ = correr(estado=EstadoFalso(edad=5.0))
    check(rc == 1 and ll == [] and "No arranco" in out, "estado viejo: debe negarse")


def t_no_de_pie():
    for est, txt in ((EstadoFalso(altura=0.07), "tumbado"),
                     (EstadoFalso(altura=0.23), "sentado"),
                     (EstadoFalso(rpy=(1.2, 0.0, 0.0)), "volcado de lado"),
                     (EstadoFalso(rpy=(0.0, 3.0, 0.0)), "boca abajo"),
                     (EstadoFalso(rpy=None), "sin IMU")):
        rc, ll, out, *_ = correr(estado=est)
        check(rc == 1 and ll == [], f"{txt}: mando {ll}")
        check("No se manda nada" in out, f"{txt}: sin mensaje")


def t_bateria():
    rc, ll, out, *_ = correr(estado=EstadoFalso(soc=49.0))
    check(rc == 1 and ll == [] and "bateria 49" in out, "bateria 49 %")
    rc, ll, out, *_ = correr(estado=EstadoFalso(soc=None))
    check(rc == 1 and ll == [] and "no se puede leer la bateria" in out, "bateria sin leer")
    # la config no puede bajar el minimo de 50
    rc, ll, *_ = correr(estado=EstadoFalso(soc=45.0), cfg=dict(CFG_RAPIDA, bateria_min_pct=30))
    check(rc == 1 and ll == [], "config bateria_min 30 dejo mandar al 45 %")
    rc, ll, *_ = correr(estado=EstadoFalso(soc=50.0))
    check(rc == 0 and ll, "bateria 50 % deberia valer")


def t_confirmacion():
    for r in ("", "si", "FrontFlip", "frontflip ", "backflip", "s"):
        rc, ll, *_ = correr(respuesta=r)
        if r.strip() == "frontflip":
            continue
        check(rc == 1 and ll == [], f"confirmacion {r!r}: mando {ll}")


def t_ok():
    for acro in ("frontflip", "backflip"):
        rc, ll, out, tmp, ms, oa = correr(acro)
        n = A.ACROBACIAS[acro]
        check(rc == 0, f"{acro}: rc {rc}")
        check(ll == ["BalanceStand", n, "StopMove"], f"{acro}: llamadas {ll}")
        check(ms.llamadas == ["CheckMode"] and oa.llamadas == ["SwitchGet"],
              f"{acro}: diagnostico {ms.llamadas} {oa.llamadas}")
        dirs = list(tmp.iterdir())
        check(len(dirs) == 1, f"{acro}: sin directorio de experimento")
        if dirs:
            m = json.loads((dirs[0] / "manifest.json").read_text())
            check(m["codigos"] == {"BalanceStand": 0, n: 0, "StopMove": 0},
                  f"{acro}: manifest codigos {m['codigos']}")
            check(m["de_pie_despues"] is True, f"{acro}: manifest de_pie")
            lineas = (dirs[0] / "serie.csv").read_text().splitlines()
            check(len(lineas) > 3, f"{acro}: serie.csv vacia")
            check(any(f",{n}," in x for x in lineas), f"{acro}: serie sin fase {n}")


def t_obstaculos():
    _, _, out, *_ = correr(oa=OAFalso(True))
    check("evitar obstaculos: ENCENDIDO" in out, "no avisa de evitar obstaculos encendido")
    _, _, out, *_ = correr(oa=OAFalso(False))
    check("evitar obstaculos: apagado" in out, "no dice evitar obstaculos apagado")


def t_caido():
    def caer(est):
        est.altura, est.rpy = 0.09, (1.4, 0.1, 0.0)
    est = EstadoFalso()
    sp = SportFalso(est, al_llamar={"FrontFlip": caer})
    rc, ll, out, tmp, *_ = correr(estado=est, sport=sp)
    check(rc == 2, f"caido: rc {rc}")
    check(ll == ["BalanceStand", "FrontFlip"], f"caido: mando algo despues: {ll}")
    check("EL ROBOT NO ESTA DE PIE" in out and "No mando nada mas" in out, "caido: mensaje")
    m = json.loads(next(tmp.iterdir()).joinpath("manifest.json").read_text())
    check(m["de_pie_despues"] is False and m["resultado"] == "no_de_pie_despues",
          "caido: manifest")
    # estado perdido tras la acrobacia = no se sabe = no se manda nada
    def perder(e):
        e.edad = 9.0
    est = EstadoFalso()
    rc, ll, out, *_ = correr(estado=est, sport=SportFalso(est, al_llamar={"FrontFlip": perder}))
    check(rc == 2 and ll == ["BalanceStand", "FrontFlip"], f"estado perdido: {rc} {ll}")


def t_balancestand_rechazado():
    for c in (3203, 3104, -1):
        rc, ll, out, *_ = correr(sport=SportFalso(codigos={"BalanceStand": c}))
        check(rc == 1 and ll == ["BalanceStand"], f"BalanceStand {c}: {ll}")


def t_se_cae_tras_balancestand():
    def tumbar(e):
        e.altura = 0.07
    est = EstadoFalso()
    rc, ll, *_ = correr(estado=est, sport=SportFalso(est, al_llamar={"BalanceStand": tumbar}))
    check(rc == 1 and ll == ["BalanceStand"], f"tumbado tras BalanceStand: {ll}")


def t_codigos_acrobacia():
    rc, ll, out, *_ = correr(sport=SportFalso(codigos={"FrontFlip": 3104}))
    check(ll == ["BalanceStand", "FrontFlip", "StopMove"], f"3104: {ll}")
    check("NO SE SABE si lo ha hecho" in out and rc == 1, "3104: mensaje")
    rc, ll, out, *_ = correr(sport=SportFalso(codigos={"FrontFlip": 3203}))
    check("no implementa" in out and "No se ha tocado MotionSwitcher" in out and rc == 1,
          "3203: mensaje")
    sp = SportFalso()
    correr(sport=sp)
    check(sp.timeouts[1] == CFG_RAPIDA["timeout_acrobacia_s"], f"timeout acrobacia {sp.timeouts}")


def t_dry_run():
    rc, ll, out, tmp, ms, oa = correr(dry=True)
    check(rc == 0 and ll == [], "dry-run")
    check("[DRY RUN] haria: SportClient.BalanceStand()" in out
          and "[DRY RUN] haria: SportClient.FrontFlip()" in out, "dry-run: plan")
    check(ms.llamadas == [] and oa.llamadas == [], "dry-run consulto RPC")
    check(list(tmp.iterdir()) == [], "dry-run escribio experimento")
    rc, _, out, *_ = correr(dry=True, estado=EstadoFalso(altura=0.07))
    check(rc == 1 and "con --enviar tampoco" in out, "dry-run tumbado")


def t_argumentos():
    p = A.parser()
    a = p.parse_args(["--acrobacia", "frontflip"])
    check(not a.enviar, "por defecto debe ser dry-run")
    for malos in (["--acrobacia", "frontflip", "--enviar", "--dry-run"],
                  ["--acrobacia", "leftflip"], ["--acrobacia", "handstand"], []):
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                p.parse_args(malos)
            check(False, f"argumentos aceptados: {malos}")
        except SystemExit:
            pass
    # main sin --enviar crea SalidaNula, nunca SportClient
    creadas = []
    orig_e, orig_s = A.crear_estado, A.crear_salida
    A.crear_estado = lambda d, i: EstadoFalso(altura=None)
    A.crear_salida = lambda acro, env: creadas.append(env) or A.SalidaNula(acro)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            A.main(["--acrobacia", "frontflip"])
    finally:
        A.crear_estado, A.crear_salida = orig_e, orig_s
    check(creadas == [False], f"main sin --enviar: {creadas}")


def t_otros_uc_sin_acrobacias():
    patron = re.compile(r"\b(FrontFlip|BackFlip|LeftFlip|HandStand|FrontJump|FreeJump|"
                        r"FrontPounce)\b|\b(1030|1031|2041|2043|2044)\b")
    for uc in ("uc09_gesture_control", "uc13_gesture_follow", "uc15_voice_commands",
               "uc16_voice_gestures"):
        d = REPO / "usecases" / uc
        for f in d.rglob("*.py"):
            if "tests" in f.relative_to(d).parts:
                continue
            for n, linea in enumerate(f.read_text(errors="replace").splitlines(), 1):
                if patron.search(linea):
                    check(False, f"{f.relative_to(REPO)}:{n}: {linea.strip()}")


# ---------------------------------------------------------------------------
# Transporte WiFi (tools/acrobacias_wifi.py): sin robot, con conexion falsa
# ---------------------------------------------------------------------------
class _ConexionFalsa:
    def __init__(self, codigo: int = 0) -> None:
        self.codigo = codigo
        self.llamadas: list[str] = []

    def llamar(self, nombre: str, timeout_s: float) -> int:
        self.llamadas.append(nombre)
        return self.codigo


def t_wifi_ids():
    import acrobacias_wifi as W
    for nombre, api in W.API_IDS_WIFI.items():
        check(A.API_IDS[nombre] == api, f"api_id WiFi {nombre} = DDS ({api})")
    check(W.API_IDS_WIFI["FrontFlip"] == 1030 and W.API_IDS_WIFI["BackFlip"] == 2043,
          "acrobacias con los ids de MCF (FrontFlip 1030, BackFlip 2043)")


def t_wifi_lista_blanca():
    import acrobacias_wifi as W
    for acro, nombre in (("frontflip", "FrontFlip"), ("backflip", "BackFlip")):
        c = _ConexionFalsa()
        s = W.SalidaWebRTC(acro, c)
        check(set(s.permitidas) == {nombre, "BalanceStand", "StopMove"},
              f"{acro}: lista blanca = {nombre}, BalanceStand, StopMove")
        for prohibido in ("Move", "Damp", "StandDown", "Sit", "RiseSit", "Hello"):
            try:
                s.llamar(prohibido, 1.0)
                check(False, f"{acro}: {prohibido} NO debe pasar")
            except ValueError:
                check(True, f"{acro}: {prohibido} bloqueado")
        check(c.llamadas == [], f"{acro}: nada llegó a la conexión tras los bloqueos")
    try:
        W.SalidaWebRTC("otra", _ConexionFalsa())
        check(False, "acrobacia desconocida debe fallar")
    except ValueError:
        check(True, "acrobacia desconocida rechazada")


def t_wifi_codigos():
    import asyncio
    import acrobacias_wifi as W

    class _PubSub:
        def __init__(self, modo):
            self.modo = modo

        async def publish_request_new(self, topic, opts):
            if self.modo == "lento":
                await asyncio.sleep(2)
            if self.modo == "raro":
                return {"sin": "cabecera"}
            return {"data": {"header": {"status": {"code": self.modo}}}}

    class _Conn:
        def __init__(self, modo):
            self.datachannel = type("D", (), {})()
            self.datachannel.pub_sub = _PubSub(modo)

        async def disconnect(self):
            return None

    def con(modo):
        c = W.Conexion("127.0.0.1", None, log=lambda *a, **k: None)
        c.conn = _Conn(modo)
        return c

    c = con(0)
    check(c.llamar("BalanceStand", 2.0) == 0, "respuesta 0 = aceptado")
    check(con(3203).llamar("StopMove", 2.0) == 3203, "codigo del robot se devuelve tal cual")
    check(con("raro").llamar("StopMove", 2.0) == -1, "respuesta sin codigo = -1 (no se asume exito)")
    check(con("lento").llamar("StopMove", 0.2) == W.CODIGO_TIMEOUT,
          "sin respuesta a tiempo = 3104 (igual que DDS)")
    c.cerrar()


def t_wifi_estado():
    import acrobacias_wifi as W
    e = W.EstadoWebRTC()
    check(e.leer()["edad"] == math.inf, "sin datos: edad infinita")
    e._on_sport({"data": {"body_height": 0.319, "mode": 0,
                          "imu_state": {"rpy": [0.01, -0.02, 0.3]}}})
    e._on_low({"data": {"bms_state": {"soc": 77}}})
    s = e.leer()
    check(abs(s["altura"] - 0.319) < 1e-9, "body_height leido")
    check(s["rpy"] == (0.01, -0.02, 0.3), "IMU (roll, pitch, yaw) leida")
    check(s["soc"] == 77.0 and s["edad"] < 1.0, "bateria leida y reciente")
    e._on_sport({"data": {"body_height": 0.1}})
    check(e.leer()["rpy"] is None, "sin IMU -> rpy None (de_pie lo rechaza)")
    e._on_low({"data": {}})
    check(e.leer()["soc"] == 77.0, "lowstate sin bateria: no borra el ultimo valor")


def main() -> int:
    pruebas = [v for k, v in globals().items() if k.startswith("t_")]
    for t in pruebas:
        print(t.__name__)
        t()
    print(f"\n{len(pruebas)} pruebas, {len(FALLOS)} fallos")
    return 1 if FALLOS else 0


if __name__ == "__main__":
    sys.exit(main())
