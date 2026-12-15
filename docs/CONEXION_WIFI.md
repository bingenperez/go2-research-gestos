# Conexión al Go2 por WiFi (sin cable)

Cómo conectar el PC con el Go2 por WiFi en vez de por el cable Ethernet, y qué
ejecutar después. Lo probado es el **modo AP** (el PC entra en la WiFi propia
del robot). El modo "robot en tu red" está previsto pero **sin probar** (ver al final).

> **Seguridad.** Mando en la mano (`L2 + B` para parar) en todo momento.
> Lee antes [`docs/SAFETY.md`](SAFETY.md). Las contraseñas de este documento son
> marcadores: **nunca** las subas al repo ni las pegues en un chat.

---

## 1. Qué se necesita

- El Go2 cargado (batería por encima del 50 %) y su mando.
- Un PC con Docker y la imagen **`go2-research-gestos-voz:local`** (`./voz.sh build`).
  Es la que tiene la librería WebRTC. La imagen estándar `go2-research-gestos` **no** la tiene.
- La **app de Unitree** en el móvil, para activar el modo AP y leer la red.
- Tiempo: unos 5 minutos la primera vez.

---

## 2. Qué es cada cosa (para no liarse)

| Concepto | Qué es | Cuándo cambia |
|---|---|---|
| **Red del robot** `Go2_57600_xxxxxxxx` | WiFi propia del robot (modo AP) | **Cada vez que activas el modo AP en la app** (nombre y clave nuevos) |
| **Clave de esa red** | Contraseña WPA2 de esa WiFi | Igual que el nombre |
| **IP del robot en la red del robot** | `192.168.12.1` (fija) | Nunca |
| **IP por cable** | `192.168.123.161` (fija) | Nunca |
| **Red del iPhone** | Tu punto de acceso personal | Cuando lo cambias en el móvil |

Clave práctica: **el nombre y la clave de la red del robot solo cambian si vuelves a
pulsar "AP Mode" en la app.** Si apagas y enciendes el robot sin tocar eso, la red
y la clave guardadas en el PC siguen valiendo (comprobado el 11 de diciembre).

---

## 3. Conectar por WiFi (modo AP): paso a paso

### 3.1 Encender y preparar

1. Pon el robot **tumbado** en el suelo, con espacio libre.
2. Enciende la batería (pulsación corta y luego larga, unos 2 s).
3. **Espera 1–2 minutos** a que arranque del todo.
4. Enciende el mando.
5. **Cierra del todo la app de Unitree** del móvil (no en segundo plano).
   Si la app tiene el robot conectado, el PC no podrá conectar por WebRTC.

### 3.2 Crear la sesión AP en la app (solo si no tienes ya la red guardada)

1. En la app de Unitree: **Settings > Network**.
2. Pulsa **AP Mode**. La app muestra un **nombre de red** (`Go2_57600_…`), una
   **contraseña** y, a veces, un **usuario** (ese no hace falta para la WiFi).
3. **Anota el nombre y la contraseña en un sitio seguro** (no en el repo).
4. Pulsa **Next**. La red del robot se activa.
5. **No vuelvas a pulsar AP Mode** mientras la uses: genera otro nombre y otra clave.

> Si el móvil ya tiene la sesión abierta, no hace falta volver a pulsar nada:
> basta con el nombre y la clave que anotaste.

### 3.3 Conectar el PC a la red del robot

En Ubuntu, con el icono de red de la barra:

1. Abre el menú WiFi y busca `Go2_57600_…` (el nombre que anotaste).
2. Elige esa red y escribe la **contraseña** tal cual.
3. Espera a que diga "Conectado".

O por terminal, sin escribir la clave en el historial (te la pide):

```bash
nmcli dev wifi connect "Go2_57600_<sufijo>" --ask
```

Comprueba que el PC está en esa red y que el robot responde:

```bash
nmcli -t -f NAME,DEVICE con show --active | grep wlo1   # Go2_57600_<sufijo>:wlo1
ping -c3 192.168.12.1                                   # 3 received, 0% packet loss
```

> **Internet.** Al cambiar la WiFi del PC a la del robot, se pierde el internet
> si la WiFi era la del móvil. Las pruebas del robot **no necesitan internet**.
> Si lo necesitas, conecta el móvil por USB (el PC usa esa interfaz para salir a internet).

### 3.4 Volver a conectarse otro día

Si la red del robot sigue igual (mismo nombre, sin volver a pulsar AP Mode), basta con:

```bash
nmcli connection up "Go2_57600_<sufijo>"
```

La clave ya está guardada en el PC. Si pide clave, es que el nombre o la clave han
cambiado: vuelve al paso 3.2.

---

## 4. Comprobar que la conexión funciona (solo lectura, no mueve el robot)

Desde la carpeta del repo, con el PC en la red del robot:

```bash
docker run --rm -it --network host -v "$PWD":/workspace:ro -w /workspace \
    --env-file .env --entrypoint python3 go2-research-gestos-voz:local \
    usecases/uc10_text_commands/deploy/text_commands.py --conexion wifi --red ap --estado
```

Debe salir `Data Channel Verification: ✅ OK` y una línea cada segundo con
`body_height` y la postura (`TUMBADO`, `DE_PIE` o `SENTADO`). No manda ninguna orden.

---

## 5. Órdenes de postura por WiFi (uc10)

Mismo uso que por cable, con las opciones de conexión:

```bash
docker run --rm -it --network host -v "$PWD":/workspace -w /workspace \
    --env-file .env --entrypoint python3 go2-research-gestos-voz:local \
    usecases/uc10_text_commands/deploy/text_commands.py --conexion wifi --red ap --log
```

- Pide escribir `si` antes de conectar y **no se mueve solo**: espera tus órdenes.
- `levántate`/`l`, `túmbate`/`t`, `saluda`/`h`, `siéntate`/`s`, `estado`, `salir`/`q`.
- **`--log` guarda el registro** en `experiments/uc10_text_commands/`. Necesita que
  el volumen **no** sea de solo lectura (no uses `:ro` con `--log`).

Probado el 11 de diciembre: levantar y tumbar por WiFi, cierre correcto.

---

## 6. Si falla

| Mensaje | Qué pasa | Qué hacer |
|---|---|---|
| `DataChannelTimeoutError` / `Data channel setup timed out` | El robot tiene otra sesión WebRTC abierta (la anterior no se ha liberado) | **Espera 2–3 minutos** y repite. Cierra la app de Unitree y desconecta el móvil |
| `No se encontró la red WiFi` al conectar | La red del robot ha cambiado de nombre o no está activa | Vuelve al paso 3.2 y lee el nombre nuevo |
| `Read-only file system` al guardar `experiments/` | El volumen está montado con `:ro` | Quita `:ro` del `-v` (el comando de la sección 5 ya lo tiene bien) |
| Carpetas de `experiments/` que no puedes borrar | Las creó Docker como `root` | `sudo chown -R $USER:$USER experiments/<carpeta>` |
| `ping 192.168.12.1` no responde | El PC no está en la red del robot | Repite el 3.3 |
| `ModuleNotFoundError: unitree_webrtc_connect` | Estás usando la imagen estándar | Usa `go2-research-gestos-voz:local` |

---

## 7. Modo "robot en tu red" (`--red sta`): sin probar

La idea es que el robot entre en una red **fija** (tu router o el hotspot del móvil)
y no cambie de nombre. Entonces el PC y el robot están en la misma red y se usa
`--red sta --ip <IP de wlan0>`. **No lo hemos probado**: en la app, el modo
"Wi-Fi Mode" nos pidió la clave de la red del robot y no la del hotspot. Queda
pendiente de comprobar qué red se puede elegir ahí.

---

## 8. Acrobacias por WiFi (solo referencia)

Las acrobacias (`frontflip`, `backflip`) están en el repo **`go2-acrobacias`**,
rama `acrobacias`, no en este repo. Tienen la misma conexión WiFi (`--conexion wifi --red ap`).

- **Prueba en seco** (no manda nada): sin `--enviar`.
- **Real** (mueve el robot): con `--enviar`; pide escribir el nombre de la acrobacia.
- Requisitos antes de enviar: robot **de pie y recto**, batería por encima del 50 %,
  motores **fríos** (la herramienta no lo comprueba: mídelo antes), espacio libre,
  mando en la mano, y el visto bueno de quien decide sobre el robot.
- Probado el 11 de diciembre de 2026: `frontflip` y `backflip` por WiFi, código 0
  en todas las órdenes y robot de pie después. Los registros están en
  `go2-acrobacias/experiments/acrobacias/`.

---

## 9. Después de cada sesión

1. Robot **tumbado** (uc10 con `t` o el mando) y dejar enfriar.
2. Cierra la conexión del PC a la red del robot si no la vas a usar, y vuelve a tu WiFi:
   `nmcli connection up "<tu-wifi-de-casa-o-hotspot>"`.
3. Si usaste el cable, `./env/go2_net.sh down`.
