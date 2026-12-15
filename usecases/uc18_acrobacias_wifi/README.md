

https://github.com/user-attachments/assets/82c0d5ef-76e4-444c-8b71-ec1feffca7b4



https://github.com/user-attachments/assets/56a08ace-ec83-46fe-a1d6-263b7120e525

# uc18 — Acrobacias por WiFi (frontflip y backflip)

Lanza las acrobacias del Go2 **por WiFi** (sin cable). Solo dos acrobacias:
`frontflip` (FrontFlip, id 1030) y `backflip` (BackFlip, id 2043, servicio MCF).

> **Mueve el robot.** Solo con `--enviar`. Sin ese flag no manda nada.
> Mando en la mano (`L2 + B` para parar). Antes lee [`docs/SAFETY.md`](../../docs/SAFETY.md).

---

## 1. Antes de empezar

- Robot **de pie y recto**, batería **por encima del 50 %**.
- **Motores fríos.** La herramienta no comprueba la temperatura: mídela antes.
- Espacio libre de **varios metros** alrededor (más para el backflip), suelo plano, nadie cerca.
- App de Unitree **cerrada** y móvil **desconectado** del robot.
- Imagen `go2-research-gestos-voz:local` (`./voz.sh build` si no existe).
- Si la última sesión WebRTC fue hace menos de 2–3 minutos, espera.

---

## 2. Conectar el PC al robot por WiFi (modo AP)

1. Enciende el robot tumbado y espera 1–2 minutos.
2. En la app de Unitree: **Settings > Network > AP Mode**. Apunta el **nombre**
   (`Go2_57600_…`) y la **contraseña**. Luego pulsa **Next**.
3. **No vuelvas a pulsar AP Mode** mientras lo uses: cambia nombre y clave.
4. En Ubuntu, conecta la WiFi del PC a esa red (icono de red > `Go2_57600_…` > contraseña).

   O por terminal (te pide la clave, no queda en el historial):
   ```bash
   nmcli dev wifi connect "Go2_57600_<sufijo>" --ask
   ```

Si ya tienes la red guardada y el nombre no ha cambiado: `nmcli connection up "Go2_57600_<sufijo>"`.

---

## 3. Comprobar que la conexión WiFi funciona

Todo esto **no mueve el robot**.

```bash
nmcli -t -f NAME,DEVICE con show --active | grep wlo1
```
Debe salir `Go2_57600_<sufijo>:wlo1`.

```bash
ping -c3 192.168.12.1
```
Debe salir `3 received, 0% packet loss`.

Lectura de estado por WiFi (solo lectura):
```bash
cd ~/go2-research-gestos
docker run --rm -it --network host -v "$PWD":/workspace:ro -w /workspace \
    --env-file .env --entrypoint python3 go2-research-gestos-voz:local \
    usecases/uc10_text_commands/deploy/text_commands.py --conexion wifi --red ap --estado
```
Debe salir `Data Channel Verification: ✅ OK` y una línea por segundo con
`body_height` y la postura (`DE_PIE` o `TUMBADO`).

---

## 4. Prueba en seco (no manda nada)

Mismo comando que la acrobacia, **sin `--enviar`**. Sirve para ver las comprobaciones:

```bash
cd ~/go2-research-gestos
docker run --rm -it --network host -v "$PWD":/workspace -w /workspace \
    --env-file .env --entrypoint python3 go2-research-gestos-voz:local \
    -u usecases/uc18_acrobacias_wifi/deploy/acrobacias.py \
    --acrobacia frontflip --conexion wifi --red ap
```

Debe terminar con `todo bien` y `No se manda nada`. Si sale `no esta de pie`,
`bateria` por debajo del 50 % o un aviso de temperatura, **para aquí**.

---

## 5. Frontflip (voltereta hacia delante) — real

```bash
cd ~/go2-research-gestos
docker run --rm -it --network host -v "$PWD":/workspace -w /workspace \
    --env-file .env --entrypoint python3 go2-research-gestos-voz:local \
    -u usecases/uc18_acrobacias_wifi/deploy/acrobacias.py \
    --acrobacia frontflip --conexion wifi --red ap --enviar
```

Te pedirá que escribas `frontflip` para confirmar. Después manda `BalanceStand`,
espera 2 s, comprueba que sigue de pie, manda `FrontFlip`, observa 5 s y, si está
de pie, manda `StopMove`.

---

## 6. Backflip (salto hacia atrás) — real

Más exigente que el frontflip: **más espacio por detrás** y decisión previa de quien
dirige el proyecto.

```bash
cd ~/go2-research-gestos
docker run --rm -it --network host -v "$PWD":/workspace -w /workspace \
    --env-file .env --entrypoint python3 go2-research-gestos-voz:local \
    -u usecases/uc18_acrobacias_wifi/deploy/acrobacias.py \
    --acrobacia backflip --conexion wifi --red ap --enviar
```

Escribe `backflip` para confirmar. Misma secuencia que el frontflip.

---

## 7. Después

1. Si queda **de pie**, no lo dejes así: tumbalo con `text_commands` (`t`) o con el mando.
2. Anota el resultado. Cada ejecución guarda su registro en
   `experiments/uc18_acrobacias_wifi/<fecha>_<sha>_<acrobacia>/` (`manifest.json` y `serie.csv`).

---

## 8. Si falla

| Mensaje | Qué pasa | Qué hacer |
|---|---|---|
| `DataChannelTimeoutError` | El robot tiene otra sesión WebRTC abierta | Espera 2–3 min, cierra la app y repite |
| `3104` (sin respuesta) | El robot no contestó a tiempo | **No** das por hecho que no lo hizo: mira el estado después |
| `3203` | El robot no implementa esa API en el servicio activo | No lo repitas; anota el código |
| `Read-only file system` | El volumen está en `:ro` | Quita `:ro` del `-v` (la guía ya lo tiene bien) |
| `no esta de pie` | El robot no está de pie y recto | Levántalo y vuelve a empezar |
| `bateria` | No se lee o está por debajo del 50 % | No envíes: revisa la batería primero |

---

## Probado

- **11 de diciembre de 2026**: `frontflip` y `backflip` por WiFi (`--red ap`), código 0 en
  `BalanceStand`, en la acrobacia y en `StopMove`, y el robot de pie y recto después.
- Pendiente de probar: el modo "robot en tu red" (`--red sta`).

Las pruebas del código están en `tests/test_uc18.py` (sin robot):

```bash
docker run --rm --network none -v "$PWD":/workspace:ro -w /workspace \
    -e PYTHONDONTWRITEBYTECODE=1 ghcr.io/isoto-mondragon/go2-workspace:latest \
    python3 usecases/uc18_acrobacias_wifi/tests/test_uc18.py
```

---

## Vídeos (11 de diciembre de 2026)

Sin audio, con el logo de Mondragon Unibertsitatea en la esquina inferior derecha.

- **Frontflip** (voltereta hacia delante, desde el segundo 17): [MondragonUnibertsitatea_frontflip_2026-12-11.mp4](https://github.com/bingenperez/go2-research-gestos/releases/download/acrobacias-2026-12-11/MondragonUnibertsitatea_frontflip_2026-12-11.mp4)
- **Backflip** (salto hacia atrás): [MondragonUnibertsitatea_backflip_2026-12-11.mp4](https://github.com/bingenperez/go2-research-gestos/releases/download/acrobacias-2026-12-11/MondragonUnibertsitatea_backflip_2026-12-11.mp4)

Están en la [release acrobacias-2026-12-11](https://github.com/bingenperez/go2-research-gestos/releases/tag/acrobacias-2026-12-11),
no en el repo, para no engordar el historial de git.
