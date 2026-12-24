/**
 * Novedades de Echo, de la más nueva a la más vieja. Lo que se ve en
 * /changelog sale de acá.
 *
 * Para sumar una tanda: agregá una entrada al principio de RELEASES y poné
 * las capturas en public/changelog/<fecha>/. Las de antes y después tienen
 * que tener el mismo tamaño (1280×800 a 2x, o el mismo recorte) para que se puedan deslizar una
 * sobre otra.
 */

export type ChangeArea = "producto" | "confiabilidad" | "por-dentro";

export const AREA_LABEL: Record<ChangeArea, string> = {
  producto: "Producto",
  confiabilidad: "Confiabilidad",
  "por-dentro": "Por dentro",
};

export interface ChangeVisual {
  /** Captura de cómo era. Sin ella, la novedad se muestra sola (es nueva). */
  before?: string;
  after: string;
  /** Qué se muestra arriba al abrir. Por defecto se desliza una sobre otra. */
  mode?: "slider" | "side";
  /** Capturas recortadas y angostas (una parte de la pantalla): se muestran más chicas. */
  narrow?: boolean;
  caption?: string;
}

export interface ChangeItem {
  id: string;
  area: ChangeArea;
  title: string;
  /** Qué cambia para quien usa Echo, en una o dos frases. */
  summary: string;
  /** Detalle opcional, en viñetas. */
  details?: string[];
  visuals?: ChangeVisual[];
  /** Dónde verlo en la app, si se puede. */
  link?: { to: string; label: string };
}

export interface Release {
  /** AAAA-MM-DD */
  date: string;
  title: string;
  summary: string;
  pr?: { number: number; url: string };
  items: ChangeItem[];
}

const img = (date: string, name: string) => `/changelog/${date}/${name}.webp`;
const D1 = "2026-12-15";

const D2 = "2026-12-24";

export const RELEASES: Release[] = [
  {
    date: D2,
    title: "Si un servicio de IA se queda sin crédito, Echo espera y termina el trabajo después",
    summary:
      "Echo usa varios servicios de IA. Si uno se queda sin saldo, la reunión igual queda guardada y transcripta, y lo que falte se hace solo cuando el servicio vuelve.",
    items: [
      {
        id: "analisis-pendiente",
        area: "confiabilidad",
        title: "El acta, el resumen y las tareas se hacen solos cuando vuelve la IA",
        summary:
          "Antes la reunión quedaba sin análisis y había que pedir el acta a mano. Ahora avisa que se demora, lo hace sola y te manda un aviso cuando está.",
        details: [
          "Si mientras tanto generaste el acta a mano, no se pisa.",
          "Separar quién habló se reintenta durante las 48 horas que se guarda el audio. Antes se rendía a la hora y media.",
          "La búsqueda por significado se completa sola; mientras tanto se busca por palabras.",
        ],
        visuals: [
          {
            before: img(D2, "analisis-before"),
            after: img(D2, "analisis-after"),
            caption: "Una reunión que terminó con el servicio de IA sin crédito.",
          },
        ],
      },
    ],
  },
  {
    date: D2,
    title: "Mejoras según cómo se usa Echo, y política de privacidad al día",
    summary:
      "Sumamos estadísticas de uso de la aplicación, para dejar a mano lo que más sirve y sacar del medio lo que molesta. Son sobre pantallas y botones: no incluyen nada de lo que se dice o se escribe.",
    items: [
      {
        id: "mediciones-de-uso",
        area: "producto",
        title: "Estadísticas de uso para mejorar Echo",
        summary:
          "Muestran qué pantallas y botones sirven, cuáles sobran y qué acciones fallan.",
        details: [
          "Son sobre la aplicación, no sobre tus reuniones: no incluyen textos, búsquedas, títulos ni nombres.",
          "En vez de tu nombre o tu email va un código, y se borran a los 180 días.",
          "Quedan en el servidor de Echo, sin servicios de analítica de terceros.",
        ],
        visuals: [{ after: img(D2, "aviso-after"), caption: "El aviso de la política actualizada, que se acepta una sola vez." }],
        link: { to: "/legal/privacidad", label: "Leer la página de privacidad" },
      },
      {
        id: "audio-de-llamadas-completo",
        area: "confiabilidad",
        title: "El audio de las llamadas se graba completo",
        summary:
          "Al grabar el micrófono junto con el audio de la computadora se perdía un 1,5 % del sonido y quedaba algo distorsionado. Ahora llega entero a la transcripción.",
      },
    ],
  },
  {
    date: "2026-12-16",
    title: "Cuando el servicio de transcripción llega a su tope, Echo no se cuelga esperando",
    summary:
      "Si el servicio que transcribe en vivo llega a su límite del día, Echo lo dice claro en la reunión y deja de insistir. Antes cada pedazo rechazado se reintentaba durante tres minutos. El audio se sigue guardando y la transcripción completa sale igual al finalizar.",
    items: [
      {
        id: "stt-cupo-diario",
        area: "confiabilidad",
        title: "Aviso claro cuando se acaba el cupo de transcripción en vivo",
        summary:
          "En vez de \"la transcripción en vivo se demora\", la reunión avisa que se llegó al límite del día. Echo no vuelve a pedirle nada a ese servicio hasta que el cupo se renueva.",
      },
      {
        id: "tiempos-cierre",
        area: "por-dentro",
        title: "Más detalle de cuánto tarda cada paso al finalizar",
        summary: "Se mide por separado la preparación y la protección de nombres, para encontrar qué demora el cierre.",
      },
    ],
  },
  {
    date: D1,
    title: "Backups que avisan si fallan y más orden por dentro",
    summary:
      "El servicio de backups ahora avisa en Coolify si una copia falla, en vez de dar por buena una que no se hizo. Además, los archivos más grandes del servidor quedaron partidos por etapa, para que los próximos arreglos lleguen antes.",
    pr: { number: 6, url: "https://github.com/becodeb/echo/pull/6" },
    items: [
      {
        id: "backups-que-avisan",
        area: "confiabilidad",
        title: "Un backup fallido ya no pasa por bueno",
        summary:
          "Si la copia de la noche falla, el servicio de backups queda marcado en rojo en Coolify hasta que la siguiente salga bien. También se marca si pasa más de un día sin copias nuevas.",
        details: [
          "Antes, si pg_dump fallaba en la corrida automática, el script seguía de largo y dejaba escrito «subido a R2» sin haber subido nada.",
          "La prueba manual de hoy salió bien: la copia de 150 MB está en R2 y se pudo descifrar y abrir.",
        ],
      },
      {
        id: "changelog-link-directo",
        area: "producto",
        title: "Esta página se abre bien desde un link",
        summary: "Entrar a Novedades con un link o recargando la página daba un error 403. Ya está arreglado.",
        link: { to: "/changelog", label: "Abrir Novedades" },
      },
      {
        id: "limites-sin-acumular",
        area: "confiabilidad",
        title: "El límite de pedidos ya no acumula memoria",
        summary:
          "El servidor recuerda cuántos pedidos hizo cada usuario para frenar abusos. Antes nunca olvidaba a nadie y la memoria crecía con el tiempo; ahora borra lo que tiene más de una hora.",
      },
      {
        id: "orden-servidor",
        area: "por-dentro",
        title: "Los archivos más grandes, partidos por etapa",
        summary: "Nada cambia para quien usa Echo. El código queda más fácil de leer y de probar.",
        details: [
          "La pasada final de la transcripción, de 1.245 líneas, quedó en cinco partes: plan, tramos en disco, transcripción, voces y pasada previa.",
          "Quién habló, de 1.223 líneas, quedó en seis partes: pasada final, personas, reintentos, texto, nombres y piezas comunes.",
          "Las familias del API pasaron a seis archivos, y el panel para empezar una reunión en vivo tiene archivo propio.",
          "Las pruebas ya no dependen de cómo está organizado cada archivo por dentro.",
        ],
      },
    ],
  },
  {
    date: D1,
    title: "Menú a medida, reportes para bajar y reuniones que no se traban",
    summary:
      "Cada organización elige qué ve en el menú, los reportes se bajan en Excel o PDF, el acta suma comentarios del equipo y una reunión que falla se puede volver a procesar. Por dentro: backups diarios y un vigilante que destraba reuniones solas.",
    pr: { number: 2, url: "https://github.com/becodeb/echo/pull/2" },
    items: [
      {
        id: "menu-por-organizacion",
        area: "producto",
        title: "El menú muestra sólo lo que usa cada organización",
        summary:
          "En Ajustes → Organización y miembros hay una opción nueva: Colegio, Empresa o Todo. Un colegio deja de ver Proyectos; una empresa deja de ver Familias y Reportes. No se borra nada y se puede volver atrás cuando quieras.",
        visuals: [
          { before: img(D1, "menu-before"), after: img(D1, "menu-after"), caption: "Ajustes → Organización y miembros" },
          {
            before: img(D1, "sidebar-before"),
            after: img(D1, "sidebar-after"),
            mode: "side",
            narrow: true,
            caption: "El menú de la izquierda con «Colegio» elegido: Proyectos ya no aparece",
          },
        ],
        link: { to: "/settings/org", label: "Abrir Ajustes" },
      },
      {
        id: "reportes-csv-pdf",
        area: "producto",
        title: "Reportes en Excel y PDF",
        summary:
          "Arriba a la derecha de Reportes aparecen dos botones. CSV baja una planilla que Excel en castellano abre directo, con acentos y columnas en su lugar. PDF abre una hoja limpia, lista para imprimir o guardar.",
        visuals: [
          { before: img(D1, "reports-before"), after: img(D1, "reports-after"), caption: "Los botones CSV y PDF, arriba a la derecha" },
          { after: img(D1, "print-after"), caption: "La hoja para imprimir o guardar como PDF" },
        ],
        link: { to: "/reports", label: "Ir a Reportes" },
      },
      {
        id: "comentarios-acta",
        area: "producto",
        title: "Comentarios del equipo en el acta",
        summary:
          "Debajo del acta hay un espacio para que el equipo deje notas antes de aprobarla: qué falta, qué corregir. Con @Nombre le llega un aviso a esa persona, y cada comentario se marca resuelto cuando ya está.",
        visuals: [
          {
            before: img(D1, "acta-before"),
            after: img(D1, "acta-after"),
            mode: "side",
            caption: "Pestaña Acta de una reunión",
          },
        ],
      },
      {
        id: "reuniones-relacionadas",
        area: "producto",
        title: "Reuniones relacionadas en el resumen",
        summary:
          "Echo ya detectaba reuniones anteriores sobre el mismo tema, pero no se mostraban. Ahora aparecen en el Resumen: las sugeridas se confirman con «Sí, es sobre lo mismo» o se descartan.",
        visuals: [
          { before: img(D1, "resumen-before"), after: img(D1, "resumen-after"), caption: "Pestaña Resumen de una reunión" },
        ],
      },
      {
        id: "volver-a-procesar",
        area: "confiabilidad",
        title: "«Volver a procesar» cuando una reunión falla",
        summary:
          "Antes, una reunión que fallaba quedaba así para siempre. Ahora se ve el motivo y un botón para procesarla de nuevo: la transcripción está guardada, así que no se pierde nada.",
        visuals: [
          { before: img(D1, "failed-before"), after: img(D1, "failed-after"), caption: "Una reunión que se cortó a mitad del procesamiento" },
        ],
      },
      {
        id: "reuniones-trabadas",
        area: "confiabilidad",
        title: "Las reuniones ya no quedan trabadas después de un deploy",
        summary:
          "Si el servidor se reinicia mientras procesa una reunión, Echo se da cuenta en minutos y la relanza sola. Si vuelve a fallar, la marca como fallida para que se pueda reintentar a mano.",
        details: [
          "Cada reunión en proceso «late» cada minuto; un barrido cada 5 minutos relanza las que dejaron de latir hace más de 15.",
          "Antes sólo se revisaba al arrancar el servidor y con 3 horas de demora: una reunión podía quedar trabada hasta el deploy siguiente.",
        ],
      },
      {
        id: "backups",
        area: "confiabilidad",
        title: "Backups diarios de la base",
        summary:
          "Todas las noches a las 3 se guarda una copia cifrada de la base: 7 días en el servidor y 30 días en Cloudflare R2, fuera del servidor. Hay un paso a paso para restaurarla.",
        details: [
          "pg_dump cifrado con gpg; restore.sh la restaura en una base nueva sin tocar la de producción.",
          "Probado de punta a punta: backup → restaurar → mismos datos.",
        ],
      },
      {
        id: "un-solo-proceso",
        area: "confiabilidad",
        title: "Aviso si quedan dos servidores andando a la vez",
        summary:
          "Si por un deploy a medias quedan dos copias del API vivas, Echo lo deja escrito en el log y en /api/health, en vez de que las dos procesen lo mismo sin que nadie se entere.",
      },
      {
        id: "limpieza",
        area: "por-dentro",
        title: "Limpieza y orden en el código",
        summary:
          "Cambios que no se ven pero hacen que Echo sea más fácil de mantener y que los próximos arreglos lleguen antes.",
        details: [
          "Fuera tablas y columnas que ningún código usaba.",
          "Las pantallas más grandes (detalle de reunión y de familia) partidas por pestaña: de 1.865 a 647 líneas y de 1.156 a 134.",
          "Pruebas de punta a punta con Playwright que corren solas en cada cambio.",
          "README y documentación al día con lo que hace el código.",
        ],
      },
    ],
  },
];

/** "15 de diciembre de 2026" */
export function formatReleaseDate(date: string): string {
  const [year, month, day] = date.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString("es-AR", { day: "numeric", month: "long", year: "numeric" });
}
