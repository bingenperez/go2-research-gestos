# uc14 — chat de voz con el Go2

Le hablas al robot, te entiende y te contesta en voz alta por su altavoz, en español.

```
micro del robot ─WebRTC─► VAD (silero) ─► Whisper small (es, GPU o CPU) ─► LLM en streaming
   (+ búsqueda en internet si la pregunta lo necesita) ─► frases ─► TTS piper (es_ES-davefx)
   ─WebRTC─► altavoz del robot
```

- **Una sola conexión WebRTC** ([legion1581/unitree_webrtc_connect](https://github.com/legion1581/unitree_webrtc_connect) 2.3.0)
  para el micro y el altavoz. El SDK oficial (DDS) no da el micrófono.
  No usa DDS y **no mueve el robot**.
- La primera frase de la respuesta suena mientras el LLM sigue escribiendo el resto.
- **No se oye a sí mismo**: mientras piensa y habla, el micro no cuenta, y sigue
  sordo `eco.cola_s` (0,8 s) después de enviar la última muestra.
- **Conversación libre**: cualquier tema, también actualidad y política (con
  equilibrio). Para datos actuales, Gemini decide si busca en internet; mientras
  busca, dice «Un momento, que lo miro».
- **Comprueba que se le oye**: tras cada respuesta mira en el micro del robot si
  cada frase sonó de verdad, y avisa si no (`[!] el robot NO ha reproducido…`).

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
| `./voz.sh eco [--hueco 8] [--ruido ceros]` | pitidos por el altavoz grabados por el micro: mide el retardo (sin persona) |
| `./voz.sh diagnostico "pregunta" ...` | preguntas escritas por el altavoz grabando el micro: ¿suena cada frase?, huecos de envío, bloqueos |
| `./voz.sh decir [--llm]` | escribes y el robot lo dice (o contesta el LLM) |
| `./voz.sh local --wav F.wav` | sin robot: F → VAD → Whisper → LLM → TTS → `respuesta.wav` |
| `./voz.sh clave --email ...` | saca `UNITREE_AES_128_KEY` del cloud de Unitree |
| `./voz.sh shell` | terminal dentro del contenedor |

Cada `chat` deja `experiments/uc14_voice_chat/<fecha>_<sha>_chat/` con
`manifest.json`, `turnos.csv` (texto, latencias, búsqueda y frases no oídas de
cada turno), `micro_16k.wav` (todo el micro), `frases_eco.json` (eco de cada
frase) y `estado_audio_robot.log` (reproductor del robot).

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

## Búsqueda en internet (`llm.busqueda`)

El grounding con Google Search de Gemini **no está en la capa gratuita** de la
API (429 con nuestra clave). En su lugar:

- Gemini tiene una función `buscar_en_internet` (function calling, gratis) y la
  usa **solo** cuando la pregunta depende de datos actuales (noticias, el tiempo,
  quién ocupa un cargo, resultados...). Saludos y cultura general no buscan.
- La búsqueda la hace [`ddgs`](https://pypi.org/project/ddgs/) (DuckDuckGo,
  Yahoo, Brave; sin clave). Se lanzan todas las fuentes a la vez y se junta lo
  que llegue en 2,5 s. **No es oficial**: si los buscadores nos limitan, dice
  que no ha podido comprobarlo. Solo con Gemini (con Claude no busca).
- Si Gemini da un error pasajero (503 "high demand"), reintenta; si sigue,
  el robot dice que no puede contestar en vez de quedarse mudo.

## Whisper en la GPU

`./voz.sh` pasa `--gpus all` si Docker tiene el runtime de NVIDIA, y Whisper usa
`cuda` (float16) si ve la GPU; si no, CPU (int8). Una vez por PC, en el anfitrión:

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
docker run --rm --gpus all ghcr.io/bingenperez/go2-research-gestos:latest nvidia-smi   # debe salir la GPU
```

## Medido en el robot (2026-12-02)

| | |
|---|---|
| micro | 48 kHz, s16, estéreo con los dos canales idénticos, trozos de 20 ms; ancho de banda real hasta 8 kHz (micro a 16 kHz); ruido de ventilador ~210 y ~1080 Hz |
| arranque del micro | los primeros ~9 s tras abrirlo no traen nada (igual que el altavoz) |
| altavoz → micro | 0,38 s; el eco acaba ~0,57 s después de la última muestra |
| Whisper small (RTX 5060 Laptop) | 0,06 s en GPU (float16) frente a 0,60 s en CPU (int8), mismo texto |
| desde que callas hasta que suena | ~1,8 s con GPU: VAD 0,5 + Whisper 0,06 + LLM ~0,5–1,5 + piper ~0,25 + robot 0,38 |
| con búsqueda | aviso a ~0,5–1 s; respuesta a ~3–8 s (búsqueda ~1 s; el resto es Gemini, muy variable) |
| a ratos el robot no reproduce | una vez, ~30 s sin sonar aunque se enviaba bien; luego volvió solo. Causa sin encontrar: por eso el aviso de eco y la grabación |

## Ajustes (`configs/voice_chat.yaml`)

- **Te corta a media frase** → sube `vad.silencio_fin_ms` (500). Bajarlo responde antes.
- **Se contesta a sí mismo** → sube `eco.cola_s` (0,8). **Se come tu primera palabra** → bájalo.
- **Transcribe mal** → `whisper.beam: 5` (más lento) o habla más cerca.
- **Busca demasiado o demasiado poco** → retoca la descripción de
  `FUNCION_BUSCAR` en `deploy/llm.py`; `llm.busqueda.activa: false` la apaga.

## Si falla

| síntoma | causa |
|---|---|
| `El firmware pide la clave AES` | falta `UNITREE_AES_128_KEY` en `.env` |
| `RobotBusyError` / no conecta | la app del móvil está abierta, u otro script conectado |
| `401 API key not valid` | la clave del LLM no vale |
| `404 ... no longer available` | cambia `llm.modelo_gemini` al que diga el mensaje |
| no suena nada | espera los 9 s de calentamiento; prueba `./voz.sh altavoz` |
| `[!] el robot NO ha reproducido…` | el robot ignoró el audio (visto una vez, ~30 s). Guarda la carpeta del chat y apunta qué pasaba |
| `whisper small en cpu` con GPU | falta `nvidia-container-toolkit` (sección GPU) |

## Ficheros

- `deploy/voice_chat.py` — órdenes, conexión, bucle del chat
- `deploy/audio.py` — conversión de formatos, cortador de frases (VAD), troceo del texto
- `deploy/llm.py` — Gemini / Claude en streaming con historial y búsqueda
- `deploy/pista.py` — pista hacia el altavoz con relleno de ruido muy bajo (precaución)
- `tests/test_uc14.py` — piezas sin robot: `./voz.sh shell` y `python3 usecases/uc14_voice_chat/tests/test_uc14.py`
- `../../docker/Dockerfile.voz`, `../../voz.sh` — imagen y lanzador
