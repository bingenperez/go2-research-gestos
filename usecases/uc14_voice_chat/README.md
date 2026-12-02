# uc14 — chat de voz con el Go2

Le hablas al robot, te entiende y te contesta en voz alta por su altavoz, en español.

```
micro del robot ─WebRTC─► VAD (silero) ─► Whisper small (es, CPU) ─► LLM en streaming
   ─► frases ─► TTS piper (es_ES-davefx) ─WebRTC─► altavoz del robot
```

- **Una sola conexión WebRTC** ([legion1581/unitree_webrtc_connect](https://github.com/legion1581/unitree_webrtc_connect) 2.3.0)
  para el micro y el altavoz. El SDK oficial (DDS) no da el micrófono.
  No usa DDS y **no mueve el robot**.
- La primera frase de la respuesta suena mientras el LLM sigue escribiendo el resto.
- **No se oye a sí mismo**: mientras piensa y habla, el micro no cuenta, y sigue
  sordo `eco.cola_s` (0,8 s) después de enviar la última muestra.

## Arrancar

En el anfitrión (Linux), con el cable al robot y `./env/go2_net.sh up` hecho:

```bash
./voz.sh build        # una vez (~15 min): imagen con WebRTC, Whisper, silero y piper
./voz.sh chat         # EL CHAT. Ctrl+C (una vez) para salir
```

**La app Unitree Go del móvil tiene que estar cerrada del todo**: el robot solo
acepta un cliente WebRTC.

Al arrancar tarda ~3 s en cargar modelos y ~9 s en "calentar" el audio. Después
dice «Hola, ya te escucho» y aparece `[escuchando...]`. Háblale a 0,5–1 m de la
cabeza y espera a que acabe de contestar antes de volver a hablar.

Otras órdenes:

| orden | qué hace |
|---|---|
| `./voz.sh altavoz` | pitido + frase de prueba por el altavoz |
| `./voz.sh micro -s 8` | graba el micro a `experiments/uc14_voice_chat/*_micro/` (48 kHz original y 16 kHz mono) |
| `./voz.sh eco` | pitidos por el altavoz grabados por el micro: mide el retardo (sin persona) |
| `./voz.sh decir [--llm]` | escribes y el robot lo dice (o contesta el LLM) |
| `./voz.sh local --wav F.wav` | sin robot: F → VAD → Whisper → LLM → TTS → `respuesta.wav` |
| `./voz.sh clave --email ...` | saca `UNITREE_AES_128_KEY` del cloud de Unitree |
| `./voz.sh shell` | terminal dentro del contenedor |

Cada `chat` deja `experiments/uc14_voice_chat/<fecha>_<sha>_chat/` con
`manifest.json` y `turnos.csv` (texto y latencias de cada turno).

## Claves (`.env` en la raíz del repo; git lo ignora)

```
UNITREE_AES_128_KEY=<32 hex>      # firmware Go2 >= 1.1.15 (el nuestro lo pide)
GEMINI_API_KEY=<clave>            # https://aistudio.google.com/apikey (las nuevas empiezan por AQ.)
# ANTHROPIC_API_KEY=<clave>       # alternativa: Claude
```

- **Clave AES**: una vez por robot, con la cuenta de Unitree a la que está
  vinculado. Ejecútalo **en tu terminal**, no pases la contraseña como argumento
  (te la pide sin mostrarla): `./voz.sh clave --email <tu-email>`.
- **LLM**: `llm.proveedor: auto` usa Gemini si hay `GEMINI_API_KEY`, y si no, Claude.
  Modelo por defecto `gemini-3.5-flash-lite` con `thinking_level: minimal`
  (`gemini-2.5-flash` ya no se da a usuarios nuevos; `thinking_budget: 0` no
  vale en 3.x). Todo en `configs/voice_chat.yaml`.

## Medido en el robot (2026-12-02)

| | |
|---|---|
| micro | 48 kHz, s16, estéreo con los dos canales idénticos, trozos de 20 ms; ancho de banda real hasta 8 kHz (micro a 16 kHz); ruido de ventilador ~210 y ~1080 Hz |
| arranque del micro | los primeros ~9 s tras abrirlo no traen nada (igual que el altavoz) |
| altavoz → micro | 0,38 s; el eco acaba ~0,57 s después de la última muestra |
| desde que callas hasta que suena | ~2,4 s: VAD 0,5 + Whisper ~0,8 + LLM ~0,5 + piper ~0,25 + robot 0,38 |

## Ajustes (`configs/voice_chat.yaml`)

- **Te corta a media frase** → sube `vad.silencio_fin_ms` (500). Bajarlo responde antes.
- **Se contesta a sí mismo** → sube `eco.cola_s` (0,8). **Se come tu primera palabra** → bájalo.
- **Transcribe mal** → `whisper.beam: 5` (más lento) o habla más cerca.
- **Más rápido**: Whisper es el tramo más largo (0,74 s en CPU es el mínimo
  con `small`). Con GPU bajaría a ~0,1 s, pero Docker necesita
  `nvidia-container-toolkit` en el anfitrión y `whisper.dispositivo: cuda`.

## Si falla

| síntoma | causa |
|---|---|
| `El firmware pide la clave AES` | falta `UNITREE_AES_128_KEY` en `.env` |
| `RobotBusyError` / no conecta | la app del móvil está abierta, u otro script conectado |
| `401 API key not valid` | la clave del LLM no vale |
| `404 ... no longer available` | cambia `llm.modelo_gemini` al que diga el mensaje |
| no suena nada | espera los 9 s de calentamiento; prueba `./voz.sh altavoz` |

## Ficheros

- `deploy/voice_chat.py` — órdenes, conexión, bucle del chat
- `deploy/audio.py` — conversión de formatos, cortador de frases (VAD), troceo del texto
- `deploy/llm.py` — Gemini / Claude en streaming con historial
- `tests/test_uc14.py` — piezas sin robot: `./voz.sh shell` y `python3 usecases/uc14_voice_chat/tests/test_uc14.py`
- `../../docker/Dockerfile.voz`, `../../voz.sh` — imagen y lanzador
