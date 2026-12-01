"""usecases/uc13_gesture_follow/tests/correr_uc13.py

Bateria COMPLETA de test_uc13.py en paralelo: un proceso con las secciones
rapidas (--sin-7) y un proceso por cada caso de la seccion 7 (--casos X).
Los casos de la 7 corren main() en tiempo real y casi todo el rato esperan,
asi que en paralelo tarda lo que el caso mas largo (~80 s en vez de ~5 min).

    python3 usecases/uc13_gesture_follow/tests/correr_uc13.py [-j 12]

Sale con 0 si todo pasa y 1 si algo falla. Para un caso suelto mientras se
trabaja: test_uc13.py --casos I2 (ver su cabecera).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TEST = Path(__file__).resolve().parent / "test_uc13.py"


def correr(args: list[str]) -> tuple[list[str], int, str, float]:
    t = time.monotonic()
    r = subprocess.run([sys.executable, str(TEST), *args], capture_output=True, text=True)
    return args, r.returncode, r.stdout + r.stderr, time.monotonic() - t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=max(2, (os.cpu_count() or 4) - 2),
                    help="procesos a la vez")
    a = ap.parse_args()
    casos = subprocess.run([sys.executable, str(TEST), "--lista"], capture_output=True,
                           text=True, check=True).stdout.split()
    trabajos = [["--sin-7"]] + [["--casos", c] for c in casos]
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=a.j) as ex:
        res = list(ex.map(correr, trabajos))

    # Cada proceso repite las secciones rapidas: de cada caso se cuenta solo lo
    # que pasa de la base (--sin-7).
    base = re.search(r"(\d+) comprobaciones OK", res[0][2])
    base_ok = int(base.group(1)) if base else 0
    ok = fallos = 0
    malos = []
    for args, codigo, salida, dur in res:
        nombre = "secciones 1-6, 7b, 8" if args == ["--sin-7"] else f"caso {args[1]}"
        m = re.search(r"(\d+) comprobaciones OK, (\d+) fallos", salida)
        if m:
            ok += int(m.group(1)) - (0 if args == ["--sin-7"] else base_ok)
            fallos += int(m.group(2))
        if codigo != 0 or not m:
            malos.append(nombre)
            print(f"\n==== {nombre}: FALLA (codigo {codigo}, {dur:.0f} s) ====")
            lineas = [l for l in salida.splitlines() if "FALLO" in l or "Error" in l
                      or "Traceback" in l]
            print("\n".join(lineas[-15:] or salida.splitlines()[-15:]))
        else:
            # Las lineas de resumen del caso ("  X. ...").
            res_l = [l for l in salida.splitlines()
                     if args != ["--sin-7"] and re.match(rf"  {args[1]}\d*\. ", l)]
            print(f"  [{dur:4.0f} s] {nombre}: ok" + (f" | {res_l[0].strip()[:90]}" if res_l else ""))
    print(f"\n{ok} comprobaciones OK, {fallos} fallos | {len(trabajos)} procesos, "
          f"{time.monotonic() - t0:.0f} s" + (f" | FALLAN: {', '.join(malos)}" if malos else ""))
    return 1 if malos else 0


if __name__ == "__main__":
    sys.exit(main())
