#!/usr/bin/env bash
# usecases/uc16_voice_gestures/mupi16.sh — uc16: Mupi entiende peticiones de gestos (Gemini).
#
# Usa la MISMA imagen que uc14 (./voz.sh build), sin cambiarla. Reutiliza uc15 sin tocarlo.
#
# USO (en el anfitrion, con ./env/go2_net.sh up hecho y la app del movil CERRADA)
#   ./usecases/uc16_voice_gestures/mupi16.sh chat [--max-s 60]  EL CHAT (mueve el robot)
#        con registro:  ... chat | tee -i salida.txt   (-i: si no, Ctrl+C mata a tee y se pierde el final)
#        sin Gemini:    ... chat --sin-gemini   (ninguna llamada; solo ordenes exactas, lo demas frase fija)
#   ./usecases/uc16_voice_gestures/mupi16.sh simular            sin robot: escribes, un robot simulado obedece
#   ./usecases/uc16_voice_gestures/mupi16.sh bateria [--veces 2] sin robot: frases de prueba contra Gemini
#   ./usecases/uc16_voice_gestures/mupi16.sh repetir SESION     sin robot: repite una sesion con historial
#   ./usecases/uc16_voice_gestures/mupi16.sh test               pruebas sin robot (sin gastar Gemini)
#   ./usecases/uc16_voice_gestures/mupi16.sh shell              terminal dentro del contenedor
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."          # raiz del repo

IMAGEN="${GO2_VOZ_IMAGEN:-go2-research-gestos-voz:local}"
ORDEN="${1:-}"

if [[ -z "${ORDEN}" || "${ORDEN}" == -h || "${ORDEN}" == --help ]]; then
    sed -n '2,14p' "$0"; exit 0
fi

if ! docker image inspect "${IMAGEN}" >/dev/null 2>&1; then
    echo "No existe la imagen ${IMAGEN}. Construyela una vez con:  ./voz.sh build"
    exit 1
fi

TTY=(-i)
[[ -t 0 && -t 1 ]] && TTY=(-it)
GPU=()
if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q nvidia; then
    GPU=(--gpus all)
fi
DOCKER=(docker run --rm "${TTY[@]}" --network host "${GPU[@]}"
        --user "$(id -u):$(id -g)" -e HOME=/tmp/voz-home
        -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1
        -v "$PWD":/workspace -w /workspace)

case "${ORDEN}" in
    shell) exec "${DOCKER[@]}" "${IMAGEN}" bash ;;
    test)  exec "${DOCKER[@]}" --entrypoint python3 "${IMAGEN}" \
               usecases/uc16_voice_gestures/tests/test_uc16.py ;;
    *)     exec "${DOCKER[@]}" --entrypoint python3 "${IMAGEN}" \
               usecases/uc16_voice_gestures/deploy/mupi16.py "$@" ;;
esac
