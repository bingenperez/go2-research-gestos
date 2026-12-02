# uc15 — Mupi: chat de voz con órdenes de postura

El chat de voz de [uc14](../uc14_voice_chat/README.md) y, además, el perro
(**Mupi**) obedece órdenes de postura por voz.

```
micro --WebRTC--> VAD --> Whisper --> ¿orden? --sí--> Sport Mode (WebRTC) + «Vale, me siento.»
                                         └──no (o sobra pregunta)--> Gemini --> piper --> altavoz
```

- **Una sola conexión WebRTC** para el micro, el altavoz, los comandos de Sport Mode
  (`rt/api/sport/request`) y el estado del robot (`rt/lf/sportmodestate`,
  `rt/lf/lowstate`). Sin DDS ni una segunda conexión.
- **No modifica uc14**: lo importa (Whisper, VAD, piper, LLM, conexión) y cambia
  lo necesario en subclases dentro de uc15. Usa la misma imagen Docker (`./voz.sh build`).
- Las órdenes se detectan **en local** en el texto de Whisper, sin esperar a
  Gemini, y se confirman con una frase corta ya sintetizada.

## Órdenes

| dices | hace |
|---|---|
| «Hola Mupi» | saluda con la pata (Hello) y contesta «¡Hola!». Si no está de pie, antes se levanta |
| «Hola Mupi, ¿qué tiempo hace?» | saluda **y** la pregunta va a Gemini |
| «Siéntate» | de pie → Sit. Tumbado → se levanta y se sienta |
| «Levántate» / «arriba» / «ponte de pie» | sentado → RiseSit. Tumbado → StandUp + BalanceStand |
| «Túmbate» / «échate» | de pie → StopMove + StandDown. Sentado → antes RiseSit (StandDown sentado no es seguro, uc10) |
| «Para» / «quieto» / «stop» / «alto» | corta lo que esté haciendo y manda StopMove |
| lo demás | conversación con Gemini, como en uc14 |

- Nombre: acepta lo que suele escribir Whisper (Mupy, Lupi, Mopi, Moopy, Muppie…).
  Además a Whisper se le da «Mupi» como pista (`whisper.pista_nombre`).
- Si ya está en esa postura, lo dice («Ya estoy sentado»). Si está haciendo otra
  cosa: «Espera, que estoy en ello» (menos «para», que siempre vale).
- Si no sabe su postura (no llega el estado o está a media transición), no se
  mueve y lo dice.
- Si una secuencia falla a medias al levantarse, se tumba por seguridad y lo dice
  (igual que uc10).
- Para no confundir conversación con órdenes: «para», «alto» y «arriba» solo
  cuentan si no dices nada más («¿Qué hay **para** comer?» no lo para; «habla más
  **alto**» tampoco); «siéntate», «túmbate»… cuentan en frases cortas o si dices
  «Mupi». «No te sientes» no es una orden.

## Seguridad

- **Solo posturas**. Lista blanca: StandUp, BalanceStand, StopMove, StandDown,
  Sit, RiseSit, Hello. Nunca Move (andar o girar) ni Damp.
- **«Para» se oye mientras se mueve**: durante una orden el micro sigue escuchando
  (solo está sordo mientras suena su altavoz). Mientras contesta Gemini, no.
- **El mando sigue siendo la parada de verdad: L2+B.**
- **Vigilante de motores**: si lleva **5 min** (`vigilante.max_s: 300`) de pie o
  sentado sin órdenes de movimiento (hablar no cuenta), avisa 30 s antes, dice
  que se tumba y se tumba. Si algún motor llega a `temp_tumbar_c` (70 °C, **sin
  calibrar**) se tumba ya y no se levanta hasta que baje.
- **Al salir** (Ctrl+C una vez), si está levantado, se tumba antes de desconectar.
- `chat` pide escribir «si» antes de conectar (espacio libre, mando en la mano).

## Arrancar

En el anfitrión, con el cable al robot, `./env/go2_net.sh up` hecho, la app del
móvil **cerrada** y la imagen de uc14 construida (`./voz.sh build`):

```bash
./usecases/uc15_voice_commands/mupi.sh estado      # SOLO LECTURA: postura, body_height, temperatura
./usecases/uc15_voice_commands/mupi.sh chat        # EL CHAT CON ÓRDENES (mueve el robot)
```

Sin robot:

```bash
./usecases/uc15_voice_commands/mupi.sh test                    # pruebas (sin modelos)
./usecases/uc15_voice_commands/mupi.sh simular [--llm] [--max-s 20]   # escribes, un robot simulado obedece
./usecases/uc15_voice_commands/mupi.sh autoprueba [--wav W...] # piper -> Whisper -> órdenes; con --wav cuenta órdenes falsas
./usecases/uc15_voice_commands/mupi.sh local --wav F.wav       # tu grabación -> órdenes (simuladas)
```

Cada `chat` deja `experiments/uc15_voice_commands/<fecha>_<sha>_chat/` con
`turnos.csv` (texto, orden, confirmación, respuesta, latencias),
`movimientos.csv` (cada secuencia: postura antes y después, comandos, resultado,
motivo: orden / tiempo / temperatura / salir), `micro_16k.wav` y `manifest.json`.

## Probado sin robot (2026-12-02)

- 24 pruebas (`mupi.sh test`): detector, todas las secuencias contra el robot
  simulado, parar a mitad, vigilante por tiempo y por temperatura, sin estado,
  lista blanca, cierre, y el turno del chat con Whisper/piper/LLM falsos.
- Arranque completo de `chat` (`tests/test_arranque.py`, también en `mupi.sh test`):
  modelos de verdad, WebRTC falso con robot simulado detrás; le llega «Siéntate»
  dicho por piper, se sienta, y con Ctrl+C se tumba antes de desconectar.
- **Órdenes falsas en conversación real**: los 3 `micro_16k.wav` de uc14 (28
  frases de personas y del propio robot, con ventilador): **0 órdenes** con la
  pista «Mupi». Con todas las órdenes como pista, Whisper se inventó la lista
  entera en una frase ⇒ por eso solo se le da el nombre.
- Con la voz sintética de piper, Whisper entiende mal algunas palabras sueltas
  («Túmbate» → «Tú me ated», «¡Para!» → «BENEN»). Es la voz de piper; falta
  medirlo con personas (ver abajo).

## Pendiente de probar en el robot

1. `estado`: que `rt/lf/sportmodestate` trae `body_height` por WebRTC, a qué
   frecuencia (`estado.max_edad_s: 1.0` lo supone ≥ 2 Hz) y que las alturas
   cuadran con los rangos de uc10. Ver la temperatura normal de los motores
   para ajustar `temp_tumbar_c`.
2. Cada orden desde cada postura, y que se entienden con voces reales
   (si falla alguna palabra: `./voz.sh micro -s 8`, y `mupi.sh local --wav` con esa grabación).
3. «Para» durante «túmbate»: ¿StopMove corta el StandDown o lo deja acabar?
   Si lo corta a media altura, puede parecer «sentado» (por altura) y no lo es.

## Ficheros

- `deploy/mupi.py` — órdenes del lanzador, el chat con órdenes (subclases de uc14)
- `deploy/ordenes.py` — texto → órdenes (nombre, imperativos, frases cortas)
- `deploy/postura.py` — estado, comandos por WebRTC, secuencias, parada, vigilante, robot simulado
- `configs/mupi.yaml` — se carga **encima** de la config de uc14 (solo lo nuevo)
- `tests/test_uc15.py`, `mupi.sh` (lanzador propio; no toca `voz.sh`)
