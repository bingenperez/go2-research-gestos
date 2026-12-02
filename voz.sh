#!/usr/bin/env bash
# voz.sh — uc14: chat de voz con el Go2 (micro y altavoz del robot por WebRTC).
#
# USO (en el anfitrion, con ./env/go2_net.sh up hecho y la app del movil CERRADA)
#   ./voz.sh build            construir la imagen (una vez; ~15 min, baja modelos)
#   ./voz.sh clave            sacar UNITREE_AES_128_KEY (firmware >= 1.1.15)
#   ./voz.sh altavoz          pitido + frase por el altavoz del robot
#   ./voz.sh micro [-s 5]     grabar el micro del robot a un WAV
#   ./voz.sh chat             EL CHAT DE VOZ
#   ./voz.sh decir [--llm]    escribes y el robot lo dice (o contesta)
#   ./voz.sh local --wav F    sin robot: F -> respuesta.wav
#   ./voz.sh shell            terminal dentro del contenedor
#
# Claves en .env (raiz del repo, git lo ignora): ver usecases/uc14_voice_chat/README.md
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

IMAGEN="${GO2_VOZ_IMAGEN:-go2-research-gestos-voz:local}"
ORDEN="${1:-}"

if [[ -z "${ORDEN}" || "${ORDEN}" == -h || "${ORDEN}" == --help ]]; then
    sed -n '2,15p' "$0"; exit 0
fi

if [[ "${ORDEN}" == build ]]; then
    exec docker build -f docker/Dockerfile.voz -t "${IMAGEN}" docker
fi

if ! docker image inspect "${IMAGEN}" >/dev/null 2>&1; then
    echo "No existe la imagen ${IMAGEN}. Construyela una vez con:  ./voz.sh build"
    exit 1
fi

TTY=(-i)
[[ -t 0 && -t 1 ]] && TTY=(-it)
# WebRTC no usa DDS: las ordenes se saltan el entrypoint (configura DDS e
# imprime "modo sim", que aqui confunde). `shell` lo mantiene.
# GPU para Whisper si Docker tiene el runtime de NVIDIA (nvidia-container-toolkit).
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
    clave)
        shift
        echo "Inicia sesion con la cuenta de Unitree a la que esta vinculado el robot."
        echo "La clave (32 hex) va a .env como:  UNITREE_AES_128_KEY=<clave>"
        exec "${DOCKER[@]}" --entrypoint unitree-fetch-aes-key "${IMAGEN}" --device-type Go2 "$@" ;;
    *) exec "${DOCKER[@]}" --entrypoint python3 "${IMAGEN}" \
            usecases/uc14_voice_chat/deploy/voice_chat.py "$@" ;;
esac
