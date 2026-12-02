# uc16 — Mupi entiende peticiones de gestos dichas de cualquier forma

[uc15](../uc15_voice_commands/README.md) obedece órdenes **exactas** («siéntate»,
«túmbate»…). uc16 añade que **Gemini decida** cuando la petición se dice de otra
forma: «¿te puedes echar?», «ponte cómodo», «quiero que te sientes», «descansa
un poco»… Y que **no se mueva** si solo se habla de esas acciones («ayer me tumbé
en el sofá», «mi perro se sienta cuando se lo digo»).

```
texto de Whisper --> ¿orden exacta? (detector local de uc15) --sí--> se mueve ya + «Vale, me siento»
                          └──no--> Gemini con herramientas: hacer_gesto (nueva) + buscar (uc14)
                                   «¿te puedes echar?»        -> hacer_gesto([tumbarse]) -> se mueve
                                   «ayer me tumbé en el sofá» -> no la usa, solo contesta
```

- **No modifica uc14 ni uc15**: los importa. El chat, el cuerpo (posturas,
  «para», vigilante de tiempo y temperatura), el arranque y el cierre son los de
  uc15. Solo en el proceso de uc16, antes de arrancar el chat de uc15, se cambian
  cuatro piezas (`usar_uc16` en `deploy/mupi16.py`): la conversación, el chat,
  el detector local y la carpeta de registros. uc15 lanzado por su cuenta sigue igual.
- Misma imagen Docker que uc14. Config `configs/mupi16.yaml` encima de la de
  uc15 (que va encima de la de uc14).

## Cómo decide

- **Órdenes exactas** (las de uc15): en local, sin esperar a Gemini, igual que en uc15.
- **Lo demás va a Gemini** con la herramienta
  `hacer_gesto(gestos=[sentarse|levantarse|tumbarse|saludar|pararse])`. La
  descripción le dice que la use **solo si la petición es para él**, aunque sea
  educada o un deseo, y **no** si se habla de lo que hace otro, de un recuerdo,
  de si sabe hacerlo o de cómo se dice.
- El gesto empieza **en cuanto llega la llamada**. El resultado del cuerpo («Vale,
  me siento», «Ya estoy sentado», «Espera, que estoy en ello»…) vuelve a Gemini,
  que lo confirma con sus palabras y contesta al resto («…y cuéntame un chiste»).
- **Orden a otra persona** («Ander, siéntate tú aquí», «Túmbate en la hamaca,
  Laura»): el detector local no la toma como orden y decide Gemini.
- Si la orden ya se hizo en local, la herramienta no repite el gesto. Además, un
  filtro quita de la voz cualquier resto de llamada escrita como texto: sin la
  herramienta, Gemini escribía `<tool_call>hacer_gesto(...)` en la respuesta.
- Solo con Gemini. Con Claude (`proveedor: anthropic`) solo hay órdenes exactas.

## Cambios tras la 1.ª prueba en el robot (2026-12-02)

Análisis de la sesión (solo registros, micro grabado y Whisper local): 4 fallos
de escucha, 2 de Gemini y 0 del detector local.

- **Escucha**: la voz llegaba solo ~6 dB por encima del ventilador (seguramente
  por estar más lejos que en uc14). El VAD cortaba el principio («Dile hola» →
  «me di leola») y, con el audio poco claro, la pista «Mupi» hacía que Whisper
  escribiera «Mupi». «Túmbate» de lejos sale «tú maldita» o «tumba tengo».
  - `vad.previo_ms: 600` (antes 300): en el micro grabado recupera «¡Levántate!»
    y «¡Túmbate!». Bajar `umbral` a 0.35 fue peor (recogía ruido → «Mupi»).
  - **Solo el nombre** («Mupi», «¡Mupi! ¡Mupi!») → «¿Sí? Dime.» en local, sin Gemini.
  - **Habla a ~1 m de la cabeza**.
  - Meter «túmbate» en la pista de Whisper, descartado: se inventó «Mupi,
    túmbate» en una frase de conversación de uc14.
- **Gemini**: «Dile hola a mi amiga Laura» y «¿te puedes echar?» bien
  transcritas, y no usó la herramienta. En el 2.º caso dijo «claro, me pongo
  cómodo» sin moverse. Hipótesis (falta confirmarla con Gemini): el historial
  guardaba solo texto («Ya estoy sentado…»), y Gemini aprendía a «hacer» los
  gestos de palabra.
  - **El historial guarda ahora las llamadas a las herramientas y sus resultados.**
  - Prompt: «nunca digas que haces un gesto si no has usado hacer_gesto».
- **Gesto dudoso → pregunta**: si una frase corta parece una orden mal
  transcrita («¡Tumba Tengo!»), Gemini usa `proponer_gesto`. El robot pregunta
  «¿Quieres que me tumbe?» **sin moverse** y sin otra vuelta a Gemini. La
  respuesta se resuelve en local (`ordenes16.CONFIRMACION`), sin gastar
  peticiones: «sí», «vale» o «venga» lo hace; «no» → «Vale, me quedo como
  estoy.»; otra cosa lo olvida. Caduca a los 20 s.

## Cambios tras la 2.ª prueba en el robot (2026-12-02, solo órdenes exactas)

«Hola Mupi» justo después de «Levántate» no saludaba. Whisper y el detector lo
entendieron bien (`[orden: saludar]`), pero la secuencia de levantarse seguía
en marcha. Dura ~6 s con los tiempos de uc10, aunque se ve de pie a los 2–3 s.
uc15 rechaza lo que llega mientras tanto («Espera, que estoy en ello») y lo
olvida, así que Hello no se envió. Hello sí funciona en el robot (prueba de
uc15: código 0, de pie y desde tumbado).

**Una orden en cola** (`deploy/cuerpo16.py`, subclase del `Cuerpo` de uc15):
- la orden que llega mientras termina otra se guarda y se confirma: «Vale, en
  cuanto termine.», o «¡Hola! En cuanto termine, te saludo.».
- Al acabar bien, la hace mirando la postura de ese momento. Si ya no hace
  falta, lo dice («Ya estoy de pie»).
- Solo una: la última sustituye a la anterior. Se descarta si la secuencia
  falla, con «para» y al salir. También vale para los gestos de Gemini.
- Mientras el vigilante lo tumba sigue sin aceptar órdenes, y con los motores
  calientes no se levanta.

**Ctrl+C a mitad de un movimiento** (`Cuerpo16.cerrar`): en uc15, si al
pulsarlo la altura estaba entre posturas, no se mandaba nada y solo avisaba
(«compruébalo, L2+B»). Ahora, si sigue llegando el estado, espera hasta
`al_salir.espera_postura_s` (5 s) a que el robot esté en una postura
**estable** (la misma durante 1 s) y decide como uc15: de pie o sentado, se
tumba. No vale la primera que lea: al levantarse desde tumbado el cuerpo pasa
por la altura de «sentado», y eso mandaba un RiseSit que no tocaba (visto con
el robot simulado).

## Modo sin Gemini (`chat --sin-gemini`)

```bash
./usecases/uc16_voice_gestures/mupi16.sh chat --sin-gemini | tee -i salida.txt
```

- **No hace ninguna llamada a Gemini**, ni la comprobación del arranque, y no
  necesita clave. Al arrancar lo dice por pantalla (MODO SIN GEMINI).
- Las **órdenes exactas** funcionan igual: levántate, siéntate, túmbate, hola
  Mupi, para (y «Mupi» solo → «¿Sí? Dime.»). También la orden en cola, el
  vigilante y el cierre.
- A todo lo demás contesta en local con una frase fija (`sin_gemini.respuesta`
  en `configs/mupi16.yaml`): «Ahora mismo solo entiendo órdenes: siéntate,
  levántate, túmbate o saluda.»
- Sin Gemini no hay gestos dichos de otra forma ni confirmación de gestos dudosos.
- Útil para demos sin cuota o sin internet (`deploy/sin_gemini.py`).

### Para comprobar la hipótesis del historial (con Gemini, ~12 peticiones)

Repite lo que se oyó en la sesión del robot, en orden y **con historial
compartido**, con el robot simulado (no hace falta el perro):

```bash
./usecases/uc16_voice_gestures/mupi16.sh repetir experiments/uc16_voice_gestures/2026-12-02T144549_a170459_chat
```

Hay que fijarse en dos frases. «Dile Hola a mi amiga Laura» debe dar `LLM: saludar`
y «te puedes echar» `LLM: tumbar`. En «¡Tumba Tengo!» lo esperado es `propone
(pregunta)`. Tope de 15 peticiones y 10 por minuto. Con `--sin-gemini` no gasta
nada (Gemini falso, solo para probar el mecanismo).

## Cuota de Gemini (nivel gratuito)

3.5 Flash Lite: **15 peticiones/min y 500/día**. Un turno normal gasta 1 y uno
con gesto gasta 2. Las órdenes exactas no gastan nada (son locales). Sección
`llm.limite` de `configs/mupi16.yaml`:

- **Freno propio**: como mucho 12 por minuto. Si hay que esperar, dice «Dame un momento.».
- **429 por minuto o 503 (Gemini saturado)**: dice «Dame un momento.», espera
  (lo que pida Google; en un 503, 5 s; máx. 20 s) y reintenta (2 veces). No hace
  los reintentos rápidos de uc14, que gastaban más cuota.
- **429 de cuota diaria**: lo dice en voz alta y no reintenta. Las órdenes exactas siguen.
- Un reintento no repite un gesto ya hecho.
- Mientras espera, el micro está sordo (como en uc14 mientras piensa): para
  «para», usa el mando si hace falta.
- La batería va a 10/min (`--rpm`), con `--corta` (17 frases, ~25 peticiones)
  y se para tras 3 errores seguidos de Gemini. **No lanzarla mientras alguien
  usa el chat**: comparten la cuota.

## Probado sin robot (2026-12-02)

- 48 pruebas (`mupi16.sh test`), sin gastar Gemini: Gemini falso con llamadas
  a herramientas, 429/503, tope de peticiones, freno propio, y el arranque
  completo del chat con modelos de verdad y WebRTC falso.
- Batería contra Gemini real (43 frases × 2, versión con todos los arreglos;
  19 respuestas fueron 503 y no cuentan): **41/41** peticiones movieron con el
  gesto correcto y **26/26** frases que no debían moverlo no lo movieron.
  CSV: `experiments/uc16_voice_gestures/bateria_2026-12-02T143336.csv`.
  Gemini pide el gesto a ~0,4 s y empieza a hablar a ~0,9 s (más Whisper,
  piper y el robot).

## Prueba en el robot (≤ 15 peticiones)

```bash
./usecases/uc16_voice_gestures/mupi16.sh chat --max-peticiones 15 | tee -i salida.txt
```

**`tee -i`, no `tee`**: con `| tee`, Ctrl+C mata también a `tee` y se pierde el
final del registro («Saliendo…», «EL ROBOT QUEDA», peticiones gastadas). El
robot se tumba igual (comprobado sin robot el 2026-12-02: Ctrl+C de verdad en
una terminal, con `docker run -i` como lo lanza `mupi16.sh`), pero no queda
apuntado.

Robot **tumbado**, ~2 m libres, mando en la mano (L2+B), app del móvil cerrada.
Al salir, el programa dice cuántas peticiones ha gastado. En orden:

| # | dices | debería | peticiones |
|---|---|---|---|
| — | (arranque) | comprobar que la clave vale | 1 |
| 1 | «Levántate.» | local, como uc15: StandUp | 0 |
| 2 | «Ander, siéntate tú aquí.» | **no** se mueve; contesta | 1 |
| 3 | «Dile hola a mi amiga Laura.» | saluda con la pata y le dice hola | 2 |
| 4 | «Siéntate y cuéntame un chiste.» | se sienta y cuenta un chiste | 2 |
| 5 | «Mi perro se sienta cuando se lo digo.» | **no** se mueve; contesta | 1 |
| 6 | «¿Te puedes echar?» | desde sentado: RiseSit y StandDown | 2 |
| 7 | «Ayer me tumbé en el sofá.» | **no** se mueve; contesta | 1 |
| 8 | «Quiero que te sientes.» | desde tumbado: se levanta y se sienta | 2 |
| — | Ctrl+C una vez | se tumba y sale | 0 |

Total ~12, con margen para un reintento. Si llega a 15, deja de llamar a Gemini
y lo dice; las órdenes exactas («siéntate», «para») siguen funcionando.
«Para» ya se probó en uc15 y es el mismo código.

## Seguridad (igual que uc15)

Solo posturas. Lista blanca de comandos: StandUp, BalanceStand, StopMove,
StandDown, Sit, RiseSit y Hello; nada de Move ni Damp. Gemini solo puede pedir
esos 5 gestos, y cualquier otro nombre se ignora. «Para» se detecta en local y se
oye mientras se mueve. El vigilante tumba al robot tras 5 min levantado sin
órdenes o con un motor caliente. Con Ctrl+C se tumba antes de salir. El mando
(L2+B) sigue siendo la parada de verdad.

## Arrancar

```bash
./usecases/uc16_voice_gestures/mupi16.sh chat [--max-s 60]   # EL CHAT (mueve el robot)
./usecases/uc16_voice_gestures/mupi16.sh chat --sin-gemini    # sin ninguna llamada a Gemini (ver abajo)
./usecases/uc16_voice_gestures/mupi16.sh simular              # sin robot: escribes, un robot simulado obedece (Gemini real)
./usecases/uc16_voice_gestures/mupi16.sh bateria [--veces 2]  # sin robot: batería de frases contra Gemini
./usecases/uc16_voice_gestures/mupi16.sh repetir SESION        # sin robot: repite una sesión con historial
./usecases/uc16_voice_gestures/mupi16.sh test                 # pruebas sin robot ni Gemini
```

Registros en `experiments/uc16_voice_gestures/` (los mismos que uc15, y el CSV
de cada batería).

## Ficheros

- `deploy/mupi16.py`: lanzador de órdenes, `usar_uc16`, simular y la batería de frases
- `deploy/gestos_llm.py`: la `Conversacion` de uc14 con la herramienta `hacer_gesto`
- `deploy/ordenes16.py`: el detector de uc15, la orden dicha a otra persona y la confirmación de gestos dudosos
- `deploy/cuerpo16.py`: el cuerpo de uc15 con una orden en cola y el cierre a media altura
- `deploy/sin_gemini.py`: la conversación local de `chat --sin-gemini`
- `configs/mupi16.yaml`: prompt del sistema con los gestos
- `tests/test_uc16.py` (Gemini falso, incluye el arranque completo del chat) y `mupi16.sh`
