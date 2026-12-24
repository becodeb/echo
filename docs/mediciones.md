# Mediciones de uso

Qué pantallas y botones de Echo se usan, cómo se llega a cada uno y qué se ve
sin que nadie lo toque. Sirven para decidir qué mejorar, acercar o sacar.

## Leer el reporte

```
GET https://echo.becode.com.ar/api/usage-report?days=30
Authorization: Bearer $USAGE_REPORT_TOKEN
```

`USAGE_REPORT_TOKEN` (32 caracteres o más) es una variable de la app `echo` en
Coolify y solo sirve para leer este reporte. Sin ella el endpoint responde
únicamente a la sesión de un superadmin. Parámetros:

| Parámetro | Qué hace |
|---|---|
| `days` | Cuánto para atrás, de 1 a 180. Por defecto 30. |
| `org_id` | Una sola sede. |
| `include_staff` | `true` suma las cuentas de Becode, que por defecto no cuentan. |

| Parte | Qué contesta |
|---|---|
| `totals`, `weeks` | Cuánta gente usa Echo, y si crece o baja. |
| `audience` | Rol, celular o computadora, app instalada o navegador. |
| `pages` | Visitas, personas, `reach_pct` (qué parte de la gente activa entró), tiempo típico a la vista, `short_views` (menos de 5 s) y `arrivals`: de qué página y con qué botón se llegó. |
| `controls` | Toques, personas y `click_rate_pct`: de cada 100 pantallas donde se vio, en cuántas se tocó. |
| `seen_not_clicked` | Se vio 10 veces o más y nadie lo tocó: candidato a sacar, mover o explicar mejor. |
| `never_seen` | Existe pero nadie llegó a verlo: está escondido, depende de algo que nadie prende, o sobra. `null` si no se pudo leer el catálogo. |
| `actions` | Lo que se hizo de verdad (rutas de la API), cuántas veces falló y cuánto tardó. |
| `repeated_clicks` | Tres toques en 2 segundos: algo no respondió o no se entendió. |
| `errors` | Errores de pantalla, solo por tipo. |

`arrivals.via`: `click` (con qué botón), `back` (atrás del navegador), `direct`
(abrió Echo ahí), `auto` (lo llevó la app).

Antes de sacar conclusiones, mirar `totals.people`: con poca gente un
porcentaje no dice nada. Y poco uso no siempre es poco valor: el acta se
imprime una vez por reunión, Ajustes se abre una vez por año.

## Cómo se nombran los botones

`apps/web/vite/uiIds.ts` les pone nombre durante el build: `Archivo · Texto`.
Un botón nuevo se mide solo. Lo que se completa al usar la app queda como `…`;
si no hay texto fijo, va el nombre de la función (`Projects · setFilter`). Un
`#2` es el segundo con el mismo nombre en ese archivo. Las opciones de un
grupo van con `›`: `MeetingDetail · Secciones de la reunión › minutes`.

Cambiar el texto de un botón le cambia el nombre: su cuenta arranca de cero.
Para fijarlo, escribir `data-ui="Archivo · Nombre"` a mano.

El build publica la lista completa en `/ui-catalog.json`.

## Qué no se guarda

- Contenido: ni textos, ni búsquedas, ni títulos, ni qué reunión, familia o
  persona se miraba. Las páginas van como patrón (`/meetings/:id`) y el
  servidor descarta lo que no tenga esa forma. Las acciones se guardan con la
  ruta declarada en FastAPI, no con la que llegó.
- Quién fue: va un HMAC del usuario con `JWT_SECRET` (si se cambia, las
  personas se cuentan de nuevo).
- Pantallas sin sesión, links compartidos y el panel de Becode.
- Nada de quien todavía no aceptó el aviso de la migración 0043, porque la
  página de privacidad promete avisar antes.

Las filas (`ui_events`) se borran a los 180 días.
