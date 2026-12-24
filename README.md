<p align="center">
  <img src="apps/web/public/favicon.svg" width="72" alt="Echo" />
</p>

<h1 align="center">Echo</h1>

<p align="center"><strong>The meeting ends. Echo remembers.</strong><br/>
La reunión termina. Echo recuerda.</p>

Echo convierte reuniones en conocimiento consultable: transcripción en vivo,
hablantes, decisiones, tareas, acta verificada, búsqueda semántica, memoria
entre reuniones y chat con fuentes.

**Flujo:** REUNIÓN → AUDIO → TRANSCRIPCIÓN → HABLANTES → INFORMACIÓN ESTRUCTURADA → ACTA → MEMORIA → CHAT

## Qué es Echo hoy: dos capas que conviven

Esto es lo primero que hay que entender, porque el producto creció y no lo
dijo. Echo tiene **dos vocabularios funcionando al mismo tiempo**, y los dos
están navegables en el menú:

**La capa institucional** — para escuelas especiales, equipos de orientación
escolar y centros terapéuticos. El sujeto de la reunión no es un proyecto: es
una **familia**. Cada reunión se hace *con* una familia, por un **motivo** de
una lista que la institución define, con una **gravedad** (semáforo verde /
amarillo / rojo), y se registra **quién vino, tutor por tutor**. Encima de eso
hay **reportes** agregados y una integración con **Google Drive** que deja el
acta en la carpeta de cada familia.

**La capa corporativa original** — Proyectos, Personas, Mi trabajo y
Preguntale a Echo. Sigue viva, sin gate de rol ni feature flag, con sus
endpoints funcionando.

**No hay migración ni reemplazo entre una y otra.** Se ve en el modelo: una
reunión lleva `family_id`, `reason_id`, `severity` y `audience` como columnas
propias, **todas nullable** — el comentario junto a las tres primeras lo dice
así: *«una reunión se puede grabar primero y clasificar después, y no toda
reunión es con una familia»*. El vínculo con proyectos, en cambio, no es una
columna: va por una tabla puente aparte (`project_meetings`). Las dos
clasificaciones son opcionales e independientes, y nada en la UI te empuja
hacia una capa.

En la práctica cada organización usa la que le sirve y ignora la otra. Por
eso un admin puede elegir en **Ajustes → Organización y miembros → Qué muestra
el menú**: *Colegio* esconde Proyectos, *Empresa* esconde Familias y Reportes,
*Todo* muestra las dos (`organizations.menu_mode`). Sólo cambia el menú. Es una tensión real del producto, no una fase de
transición: si vas a trabajar acá, elegí a conciencia en qué capa cae lo que
estás construyendo.

## Principio fundamental: el audio no se guarda

Echo es **privacy-first**. El audio existe solo mientras dura la reunión y su
procesamiento (para transcribir y separar quién habló) y después se borra:

```
captura → STT → texto → separación de hablantes → borrar audio
```

- Con **Echo Bridge** (recomendado): el audio nunca sale de tu computadora;
  solo el texto llega al servidor.
- En **modo cloud**: el audio viaja cifrado al proveedor STT configurado y se
  descarta al transcribir. La UI siempre avisa qué modo está activo.
- Lo que persiste: transcript, timestamps, hablantes, decisiones, tareas,
  resúmenes, acta, embeddings y metadata. El audio solo se conserva si la reunión
  se graba (opción explícita), y va al Google Drive de quien grabó.
- Cuando hay captura activa, la web y el dispositivo muestran **● Grabando**.

## Arquitectura

```
┌─────────────┐   texto    ┌──────────────┐        ┌──────────────┐
│   Browser   │───────────▶│   Echo API   │───────▶│  PostgreSQL  │
│  (React)    │◀───────────│  (FastAPI)   │        │  + pgvector  │
└──────┬──────┘  WS live   └──────┬───────┘        └──────────────┘
       │ audio (localhost)        │ LLM/STT/Embeddings providers
┌──────▼──────┐            ┌──────▼───────┐
│ Echo Bridge │            │ Anthropic (Claude) / Groq / ElevenLabs  
│   (Rust)    │            └──────────────┘
└──────┬──────┘
       │ Murmur / whisper.cpp / servidor STT local
┌──────▼──────┐
│ Echo Device │  ESP32-S3 con carita (firmware/esp32)
└─────────────┘
```

```
echo/
├── apps/
│   ├── api/        FastAPI + SQLAlchemy + Alembic (corre en Docker)
│   ├── web/        React + Vite + TS + Tailwind 4 + TanStack Query (PWA)
│   └── bridge/     Echo Bridge en Rust (STT local en 127.0.0.1)
├── firmware/esp32/ Echo Device (PlatformIO, ESP32-S3)
├── docs/           arquitectura, bridge, murmur, esp32, seguridad, mediciones
└── docker-compose.yml
```

## Puesta en marcha (desarrollo)

Requisitos: Docker, Node 20+ con pnpm, y (opcional) Rust para el bridge.

```bash
# 1. entorno
cp .env.example .env
# completá JWT_SECRET y ENCRYPTION_KEY (los comandos están en el archivo)

# 2. backend (Postgres+pgvector + API con migraciones automáticas)
docker compose up -d
# API en http://localhost:8787  (Swagger: /api/docs)

# 3. web
cd apps/web && pnpm install && pnpm dev
# http://localhost:5173

# 4. (opcional) Echo Bridge — STT local
cd apps/bridge && cargo run --release
# escucha en http://127.0.0.1:8974

# 5. (opcional) datos de demo
docker compose exec api python -m echo_api.seed
# usuario demo@echodemo.dev / demo1234
```

### Primera ejecución real

1. Registrate y creá tu organización.
2. **La IA la pone el servidor**, no cada organización: las keys van en el
   `.env` (`ANTHROPIC_API_KEY` para actas y chat, `GROQ_API_KEY` para
   transcribir, `OPENAI_API_KEY` para la búsqueda por significado). El
   superadmin puede fijar otro proveedor para toda la instalación o para una
   organización desde `/admin`. Sin LLM Echo transcribe pero no analiza, y lo
   dice: nunca simula.
3. **Ajustes → Formato de acta**: pegá el modelo REAL de acta de tu
   organización. Es la source of truth del generador (hasta entonces rige una
   plantilla provisional marcada como tal).
4. `+ Nueva reunión` → elegí micrófono y motor → **Iniciar reunión**.
5. Al tocar **Finalizar**, Echo consolida hablantes, extrae decisiones/tareas
   (con fechas relativas resueltas), genera resúmenes, produce el acta y la
   **verifica afirmación por afirmación contra el transcript**.
6. Preguntale a la reunión (chat con fuentes y timestamps) o a toda la
   organización (**Preguntale a Echo**).

### Si vas a usar el vertical institucional

Antes de la primera reunión con una familia conviene dejar cargado esto:

1. **Ajustes → Motivos de reunión**: la lista es cerrada y la define cada
   organización, así que arranca vacía. Sin motivos no se puede clasificar.
2. **Familias**: cargá la familia y sus integrantes, marcando quiénes son
   responsables (`is_guardian`) — son los únicos que cuentan para «¿estuvieron
   todos?».
3. **Familias → Profesionales**: el catálogo es de la organización. Cargá cada
   profesional una sola vez y vinculalo a las familias que acompaña.
4. *(Opcional)* **Ajustes → Google Drive**: conectá la cuenta para que el acta
   aprobada se suba sola a la carpeta de cada familia.
5. Al terminar la reunión, clasificala: familia, motivo, gravedad, audiencia y
   quién vino. Recién ahí aparece en **Reportes**.

Para el superadmin: `SUPERADMIN_EMAILS` en el `.env` y reiniciar la API. No se
otorga desde la interfaz, por diseño.

## El vocabulario institucional

Todo esto vive en `apps/api/echo_api/models/families.py`, que tiene los
docstrings más explicativos del repo. Si vas a tocar el vertical, leelo antes.

| Concepto | Qué es |
|---|---|
| **Familia** | El sujeto de la reunión. Tiene nombre, `reference` (legajo o matrícula, «como lo llame la institución») y opcionalmente el link a su carpeta de Drive |
| **Integrante** | Madre, padre, tutor, estudiante u otro. `tutor` cubre abuelos, tíos y cualquier adulto responsable |
| **Profesional** | Terapeuta, acompañante, docente externo. **Cuelga de la organización, no de la familia** |
| **Motivo** | Lista cerrada que define cada organización. No es texto libre |
| **Gravedad** | Semáforo `verde` / `amarillo` / `rojo` |
| **Audiencia** | Con quién fue: `familia`, `profesionales`, `mixta`, `docentes`, `interna` |
| **Asistencia** | Tabla, una fila por integrante y por reunión |

### Las decisiones de diseño, y por qué

No las inventamos acá: están argumentadas en el código y vale la pena
entenderlas antes de «simplificar» alguna.

**La asistencia es una tabla, no un booleano en la reunión.** Textual del
modelo: *«la pregunta real no es "¿vinieron todos?" sino "¿quién faltó, y
falta seguido?". Con un booleano esa segunda pregunta no se puede contestar
nunca más.»* De ahí sale el ranking de ausentes del reporte.

**Los motivos se desactivan, no se borran** (`is_active`). *«Las reuniones
viejas tienen que seguir mostrando el motivo con el que se cargaron.»* Por eso
no existe un `DELETE` de motivo en la API. Lo mismo con familias y
profesionales: baja lógica, porque el histórico no se puede quedar sin el
nombre.

**El profesional vive a nivel organización.** *«El mismo profesional suele
acompañar a varias [familias]. Cargarlo una vez es lo que permite después
preguntar "¿a cuántas familias ve?".»*

**La gravedad es un color y no un número.** *«Para que dos personas puntúen
igual: "amarillo" admite menos interpretación que "3 sobre 5".»*

**La asistencia de profesionales es una tabla aparte de la familiar**, a
propósito: *«"vinieron todos los responsables" es una pregunta sobre la
familia, y mezclar profesionales ahí adentro la contestaría mal.»* Y son
asimétricas: a un integrante que no vino se lo marca **ausente** (queda el
registro de la falta), a un profesional que no vino simplemente **no se lo
registra** — no participó, no es una ausencia que haya que contar.

**«No se sabe» no es «no vinieron».** `all_guardians_present` es tri-estado
(`true` / `false` / `null`). Sin ningún registro de asistencia la respuesta
correcta es «no se sabe»: *«son cosas distintas en un reporte.»*

**Sólo los `is_guardian` cuentan para «¿estuvieron todos?»**. Un hermano mayor
puede figurar en la familia sin que su ausencia cuente.

### Clasificar una reunión

Va todo junto en un solo `PUT /api/meetings/{id}/classification` — familia,
motivo, gravedad, audiencia y asistencias — *«porque en la práctica se
completa de una sola sentada, al terminar la reunión»*. Requiere rol `editor`
o superior sobre la reunión.

Dos detalles que importan al integrar: hay que mandar la **lista completa** de
presentes, porque lo que no viene se marca como ausente; y si se cambia la
familia de una reunión ya clasificada, **se borran las asistencias previas**
(pertenecen a la familia anterior, dejarlas mezclaría integrantes de dos
familias en la misma reunión).

### Reportes

Un solo endpoint, `GET /api/reports/overview?date_from=&date_to=` (por defecto
los últimos 12 meses), que alimenta la página **Reportes**. Devuelve JSON:
totales (incluido cuántas reuniones quedaron sin clasificar), serie mensual,
por familia (con desglose del semáforo y última reunión), por motivo, por
gravedad, y asistencia (`complete` / `incomplete` / `unknown` + **top 10 de
ausentes**).

Lo ve cualquier miembro, incluso `viewer`. Se baja en **CSV**
(`GET /api/reports/overview.csv`, punto y coma y BOM para que el Excel en
castellano lo abra directo) y en **PDF** desde la hoja `/reports/print`, que
abre el diálogo de impresión del navegador.

Nota de implementación, textual del código: la agregación se hace **en Python,
no con GROUP BYs**, a propósito — *«el volumen acá es institucional (cientos, a
lo sumo miles de reuniones por año), y la pregunta de asistencia … en SQL puro
sale ilegible. Si algún día una organización llega a decenas de miles de
reuniones, esto se reescribe con agregados; hoy no paga la complejidad.»*

## Superadmin

Es un rol **de la instalación, no de una organización**: un superadmin no es
miembro de las orgs que administra, así que el panel no usa el header
`X-Organization-Id`.

Se otorga **sólo por la variable de entorno `SUPERADMIN_EMAILS`** (emails
separados por coma) y se sincroniza contra la DB **al arrancar la API**.
Deliberadamente fuera de la app: *«nadie se asciende a sí mismo desde la UI, se
cambia acá y se reinicia»*. Quien sale de la lista pierde el privilegio en el
próximo arranque; si todavía no se registró, queda marcado cuando lo haga. Si
la lista está vacía **no se revoca a nadie**.

Qué puede hacer, y nada más que eso: ver todas las organizaciones con sus
conteos, configurarles el proveedor de IA, y fijar el **default de IA de toda
la instalación**. Incluye un botón que **le pega de verdad al proveedor** —
*«es la diferencia entre "configuré una key" y "la key funciona". Una key
válida sobre una cuenta sin saldo pasa cualquier validación de formato y falla
recién cuando alguien intenta generar un acta.»*

Qué **no** puede: crear o borrar organizaciones, ver reuniones, transcripts o
actas, gestionar miembros, ni leer una API key en claro (siempre enmascarada).
Los cambios quedan en el audit log **de la organización afectada**, con el
nombre de quien los hizo.

Para quien no es superadmin el panel devuelve **404, no 403**: no existe.

## Google Login y Google Drive

Son dos integraciones distintas que comparten `GOOGLE_CLIENT_ID` /
`GOOGLE_CLIENT_SECRET`. Sin esas variables las dos se apagan solas y la UI no
ofrece el botón.

**Login** (`/api/auth/google/*`). Scope `openid email profile`, `access_type=online`.
Si el email ya existe como cuenta con contraseña, **se vincula** a la
preexistente. Si no existe, **crea el usuario sin contraseña**. Exige
`email_verified`: Google lo marca en falso en dominios delegados sin verificar
y ahí no se puede confiar en el email para unificar cuentas.

Ojo con esto: **entrar con Google no te mete en ninguna organización.** El
usuario queda suelto y tiene que crear una org o aceptar una invitación, igual
que en el registro normal.

**Drive** (`/api/org/drive/*`, Ajustes → Google Drive). Sube el acta aprobada
como **DOCX** a una carpeta madre por organización, con una subcarpeta por
familia que se crea sola. Requiere rol `admin`.

El scope es **`drive.file`, el mínimo posible**, y no es configurable a
propósito: *«Echo solo ve y toca lo que él mismo creó, así que no puede leer el
Drive de la institución aunque quisiera. El permiso amplio (`drive`) daría
acceso a todo y exige revisión de Google; no vale la pena para lo único que
hace falta acá, que es escribir actas.»* La constante vive en el código y no en
la config porque *«pedir más cambiaría el trato con el usuario y tiene que ser
una decisión de código»*.

Consecuencia práctica del scope mínimo: si alguien pega a mano en `drive_url`
una carpeta que **no creó Echo**, Echo no va a poder escribir ahí. `drive.file`
no da permiso sobre carpetas ajenas.

Se persiste un solo **refresh token por organización, cifrado**. Desconectar
borra el token pero **no toca los archivos**: ya son de la institución.

## Cómo se elige el modelo de IA (cadena de precedencia)

Es la parte más confusa de configurar, así que acá está completa.
`resolve_llm` (`services/ai_settings.py`) baja por cuatro niveles y **gana el
primero que resuelve**:

| # | Nivel | Dónde se configura |
|---|---|---|
| 1 | **Organización** | `/admin` → organización (superadmin; key cifrada en DB) |
| 2 | **Servidor** | `/admin` → default de la instalación (superadmin) |
| 3 | **Entorno explícito** | `DEFAULT_LLM_PROVIDER` + `DEFAULT_LLM_MODEL` |
| 4 | **Autodetección** | primera key presente: anthropic → groq → openrouter → orcarouter → gmi → ollama |

Si ninguno resuelve, no hay IA: las etapas se saltean y la UI lo dice. Nada se
simula.

El nivel 2 va **antes** que el entorno a propósito: es lo que permite cambiar
la key sin redeploy.

Dos comportamientos que sorprenden y conviene saber:

- **Elegir provider sin cargar key no salta de nivel por sí solo.** Echo busca
  la key de *ese* provider en el entorno; recién si no hay ninguna baja al
  nivel siguiente. Es decir: el provider que elegiste se respeta aunque la key
  venga del `.env`. (`ollama` es la excepción, no necesita key.)
- **`DEFAULT_LLM_PROVIDER` vacío significa autodetectar.** Explicitarlo evita
  que cargar una key para STT —por ejemplo la de Groq— te cambie de golpe el
  modelo del chat.

Y una asimetría real: **sólo el LLM tiene niveles.** `resolve_stt` usa siempre
Groq (`GROQ_API_KEY`) y `resolve_embeddings` usa OpenAI `text-embedding-3-small`
pedido a 384 dimensiones (`OPENAI_API_KEY`) u Ollama; los dos salen sólo del
entorno. El superadmin gobierna el LLM y nada más.

## Variables de entorno

Ver `.env.example`. Claves:

| Variable | Descripción |
|---|---|
| `DATABASE_URL` | PostgreSQL (asyncpg). Compose la setea sola |
| `JWT_SECRET` | Firma de tokens (obligatoria en prod) |
| `ENCRYPTION_KEY` | Fernet: cifra API keys y el refresh token de Drive en reposo (obligatoria en prod) |
| `WEB_ORIGIN` | Origin del frontend para CORS |
| `API_PUBLIC_URL` | URL pública del API. Con esto se arma el callback de Google |
| `SUPERADMIN_EMAILS` | Emails separados por coma. **Única forma de otorgar superadmin**; se sincroniza al arrancar |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Habilitan Google Login y Drive. Sin las dos, ambas se apagan |
| `GOOGLE_REDIRECT_URI` | Opcional: pisa el callback derivado de `API_PUBLIC_URL` |
| `DEFAULT_LLM_PROVIDER` / `DEFAULT_LLM_MODEL` | Nivel 3 de la cadena de precedencia. Vacío = autodetectar |
| `ANTHROPIC_API_KEY`, `GROQ_API_KEY`, `ELEVENLABS_API_KEY`… | Keys de los providers. En producción: `DEFAULT_LLM_PROVIDER=anthropic`, `DEFAULT_LLM_MODEL=claude-haiku-5-5,claude-sonnet-5-5` |

Las keys por organización se configuran desde la UI y **siempre** se guardan
cifradas; nunca vuelven completas al frontend ni aparecen en logs.

## Motor local: Murmur / whisper

Echo Bridge detecta automáticamente el motor STT instalado, sin asumir cómo:

1. `engine_command` de su config (override manual — ideal para Murmur:
   `"murmur transcribe {input}"`).
2. `murmur` en PATH (sondea sus subcomandos).
3. whisper.cpp (`whisper-cli`/`whisper-cpp`/`main`) + modelo ggml/gguf
   (autodetección en rutas típicas o `model_path`).
4. Servidor HTTP local compatible con whisper.cpp server (`server_url`).

Config del bridge: `%APPDATA%/echo-bridge/config.json` (Windows) o
`~/.config/echo-bridge/config.json`. Ver [docs/murmur.md](docs/murmur.md) y
[docs/bridge.md](docs/bridge.md).

> **En esta máquina el motor local ya está instalado y verificado**: el motor
> de Murmur (Parakeet TDT 0.6B v3 multilingüe vía sherpa-onnx) vive en
> `%LOCALAPPDATA%\echo-bridge\` y el bridge lo autodetecta. Transcripción
> en español e inglés, offline, ~16× tiempo real.

## Proveedores

| Rol | Opciones |
|---|---|
| LLM | **Anthropic (Claude Haiku 5.5, con Sonnet 5.5 de reserva)**; también Gemini, Groq, OpenRouter, Ollama (ningún modelo hardcodeado) |
| STT local | **Parakeet/sherpa-onnx (motor de Murmur — instalado)**, whisper.cpp, servidor compatible (vía Echo Bridge) |
| STT cloud | **Groq whisper-large-v3-turbo** (en vivo y pasada final), ElevenLabs Scribe (quién habló, según el plan y sin menores), Deepgram |
| Embeddings | OpenAI `text-embedding-3-small` a 384 dimensiones (`services/embeddings.py`), u Ollama. Sin ninguno, la búsqueda es por palabras |

## Tests

```bash
docker compose exec api pytest -q       # la suite te dice cuántos son
cd apps/web && pnpm test                # unidades de la web (vitest)
cd apps/web && pnpm e2e                 # punta a punta con Playwright
```

`pnpm e2e` levanta el API (con `DATABASE_URL` apuntando a una base migrada) y
la web, y recorre en Chromium: inicio, menú por organización, comentarios del
acta y reporte en CSV/PDF. El CI lo corre en su propio job.

No ponemos el número acá a propósito: una cifra en el README envejece al
siguiente commit y nadie la actualiza, y entonces el README miente. La suite
es la fuente de verdad; `pytest -q` la imprime en la última línea.

Cubren: auth (registro/login/refresh/CSRF), **aislamiento de tenant**
(headers ajenos, reuniones privadas, búsquedas), unidades (fechas relativas,
parseo LLM, chunking, contexto del verificador) y un **E2E del flujo completo**
del producto: crear cuenta → org → reunión → grabar por WS → finalizar →
pipeline → insights con evidencia → acta verificada → renombrar hablante →
chat con fuentes → editar transcript con historial → compartir por link →
re-login → búsqueda. Los providers de IA se reemplazan por fakes **solo en
tests** (§72: en producción nada se simula — las features sin configuración lo
indican).

## Seguridad

HTTPS-ready, JWT cortos + refresh rotativo httpOnly, header anti-CSRF, RBAC
(owner/admin/member/viewer), aislamiento por organización verificado en DB en
cada request, rate limiting, API keys cifradas, audit log, links de compartir
revocables con expiración, bridge solo-loopback con validación de Origin y
tokens de sesión. Detalle: [docs/security.md](docs/security.md).

## Echo Device (ESP32)

Firmware PlatformIO para ESP32-S3 + micrófono I2S + OLED con la carita de
Echo (estados 🙂 👂 ··· 😴 ✓ ⚠, indicador GRABANDO, botón físico, pairing por
código de 6 dígitos, streaming PCM16). Ver [docs/esp32.md](docs/esp32.md).
*El firmware está escrito como base funcional; no fue compilado ni probado sobre hardware en este repo.*

Dos límites que hay que saber **antes de comprar el hardware**:

- **No habla TLS.** Usa `HTTPClient` sobre `http://` y WebSocket sin SSL; no
  hay `WiFiClientSecure` en el firmware. **No puede conectarse a un Echo
  deployado detrás de HTTPS.** Sirve contra un API por HTTP plano en la LAN o
  contra el Echo Bridge de una PC de la sala.
- **No hay portal de configuración WiFi.** El header prometía un AP
  `Echo-Setup` que nunca se implementó (no hay `SoftAP`, ni `DNSServer`, ni
  `WebServer`): el firmware hace `WiFi.begin()` y nada más. **Flashear con
  `WIFI_SSID` vacío deja el equipo inutilizable** — sin credenciales previas en
  NVS no hay forma de configurarlo salvo volver a flashearlo por USB.

## Estado y limitaciones actuales

- **Quién habló**: al finalizar, la pasada final separa las voces con
  ElevenLabs Scribe (si el plan lo cubre y la reunión no tiene menores) o con
  Groq, y después pone nombres con **"Mi voz"**: cada persona que grabó 12 s de
  su voz tiene una huella (`user_voice_samples`) que se compara con cada voz
  de la reunión (`services/voiceprint.py`), y con su consentimiento la huella
  aprende de las reuniones (`voice_learnings`, `services/voice_learning.py`).
  O sea: **Echo sí guarda biometría de voz**, opt-in, declarado en
  /legal/privacidad. Quedan las herramientas manuales (renombrar, unir,
  separar, reasignar).
- **Deepgram streaming** WS: hoy usa el modo prerecorded por ventanas.
- **OTA del ESP32**: campos `firmware_version`/`available_version` y heartbeat
  listos; falta el servidor de binarios.
- **Mails**: salen por Resend (`RESEND_API_KEY`, `MAIL_FROM`) o SMTP
  (`services/mailer.py`): "Olvidé mi contraseña", contacto, pedidos de plan y
  tareas a gente de afuera. Sin configurar, van a la campanita de Becode.

### Backend terminado al que no se llega desde la web

Queda uno: el **grafo de memoria** (`routers/memory.py`). `GET /api/dashboard`,
`GET /api/prepare-meeting` y las reuniones relacionadas (en el Resumen de cada
reunión) se usan; `/api/memory/entities` y el detalle de entidad no tienen
pantalla. El import de grabaciones y los comentarios (en la pestaña Acta) ya
la tienen.

### ⚠️ Echo corre en UN SOLO proceso. No lo escales sin leer esto

Dos piezas viven en la memoria de un único proceso Python, sin nada compartido
detrás: el **bus de eventos en vivo** (`services/live_bus.py`, un dict de
`asyncio.Queue`) y el **rate limiting** (`deps.py`, un dict de deques).

Hoy funciona porque `docker-compose.prod.yml` arranca **un solo uvicorn sin
`--workers`**. Esa ausencia es lo que sostiene el diseño.

Si agregás `--workers 2`, un segundo contenedor de API o cualquier réplica:

- **La transcripción en vivo deja de verse.** El WebSocket del espectador cae
  en un worker y los segmentos entran por otro; el `publish` escribe en un
  dict que nadie está mirando.
- **El rate limit se divide por la cantidad de workers.** Cada proceso cuenta
  aparte: 5 intentos con 4 workers toleran 20.

**Y no vas a ver un solo error.** No hay excepción, ni log, ni healthcheck en
rojo: el bus encuentra cero suscriptores y retorna normal. Todo «anda», sólo
que la transcripción en vivo no aparece. Es el tipo de falla que se busca
durante días en el frontend.

Red de seguridad: cada proceso toma un advisory lock de Postgres al arrancar
(`services/singleton.py`). Si hay otro proceso vivo por más de 5 minutos (más
que lo que dura un deploy), el log muestra `HAY OTRO PROCESO DE ECHO VIVO` cada
10 minutos y `/api/health` devuelve `"single_instance": false`.

Antes de escalar hay que mover el bus a un pub/sub real (Redis, NATS, LISTEN/
NOTIFY de Postgres) y el rate limit a un store compartido. Ver
[docs/architecture.md](docs/architecture.md).

### Otras trampas que conviene saber de antemano

- **Migraciones**: los índices HNSW de pgvector (`ix_segments_embedding`,
  `ix_memory_entities_embedding`) se crean por SQL crudo en la migración
  inicial y no están en los modelos. `alembic/env.py` los excluye de
  autogenerate, así que `alembic check` queda limpio y el CI lo corre: si
  tocás un modelo sin escribir la migración, el CI falla.
- **Reinicios en medio de un trabajo**: el pipeline post-reunión y el acta
  corren en memoria. Mientras trabajan laten cada minuto
  (`services/jobs.py`); un barrido cada 5 minutos relanza una vez la reunión
  cuyo latido se cortó hace más de 15 minutos y, si vuelve a pasar, la deja en
  "failed" con el botón **Volver a procesar** (`POST
  /api/meetings/{id}/reprocess`). Un acta cortada queda con **Regenerar**.
- **Echo Bridge desde producción**: los `allowed_origins` por defecto son sólo
  `localhost`. Desde el dominio deployado el bridge responde **403** y la web
  ofrece el modo cloud como si no hubiera bridge. Hay que agregar el dominio a
  mano en su `config.json` — ver [docs/bridge.md](docs/bridge.md).

## Pendientes que dependen del usuario

1. **Backups**: variables `R2_*` y `BACKUP_PASSPHRASE` en Coolify
   ([docs/backups.md](docs/backups.md)).
2. **Mail**: `RESEND_API_KEY` y `MAIL_FROM` en Coolify.
3. **Modelo real de acta** → Ajustes → Formato de acta (o `PUT
   /api/org/minutes-template`).
4. **API keys** de LLM, STT y búsqueda en el `.env` (ver "Cómo se elige el
   modelo de IA").
5. **Murmur**: indicar dónde está instalado (o el comando exacto) en la config
   de Echo Bridge para que sea el motor local preferido. Si vas a usarlo desde
   el dominio de producción, agregá ese origin a `allowed_origins`.
6. **Motivos de reunión** (institucional) → Ajustes → Motivos. La lista
   arranca vacía a propósito: la define cada institución.
7. **`SUPERADMIN_EMAILS`** en el `.env` + reinicio de la API, si querés el
   panel de organizaciones. No se otorga desde la UI.
8. **Google** (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` + `API_PUBLIC_URL`),
   si querés login con Google o subida de actas a Drive.
