#!/usr/bin/env bash
# usecases/uc15_voice_commands/mupi.sh — uc15: Mupi, chat de voz con ordenes de postura.
#
# Usa la MISMA imagen que uc14 (./voz.sh build), sin cambiarla.
#
# USO (en el anfitrion, con ./env/go2_net.sh up hecho y la app del movil CERRADA)
#   ./usecases/uc15_voice_commands/mupi.sh chat           EL CHAT CON ORDENES (mueve el robot)
#   ./usecases/uc15_voice_commands/mupi.sh estado [-s 15] solo lectura: postura y temperatura
#   ./usecases/uc15_voice_commands/mupi.sh simular        sin robot: escribes y un robot simulado obedece
#   ./usecases/uc15_voice_commands/mupi.sh autoprueba     sin robot: piper -> Whisper -> ordenes
#   ./usecases/uc15_voice_commands/mupi.sh local --wav F  sin robot: WAV -> ordenes
#   ./usecases/uc15_voice_commands/mupi.sh test           pruebas sin robot (y arranque del chat con modelos)
#   ./usecases/uc15_voice_commands/mupi.sh shell          terminal dentro del contenedor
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
    test)  exec "${DOCKER[@]}" --entrypoint bash "${IMAGEN}" -c \
               "python3 usecases/uc15_voice_commands/tests/test_uc15.py && python3 usecases/uc15_voice_commands/tests/test_arranque.py" ;;
    *)     exec "${DOCKER[@]}" --entrypoint python3 "${IMAGEN}" \
               usecases/uc15_voice_commands/deploy/mupi.py "$@" ;;
esac
