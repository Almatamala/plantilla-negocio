/**
 * ¿Está activo el **modo demo**?
 *
 * Se activa **solo en Vercel** (el despliegue de la demo): Vercel deja `NEXT_PUBLIC_VERCEL_ENV` al
 * compilar, así que en local esa variable no existe y la tienda parte de la plantilla. `NEXT_PUBLIC_DEMO_MODE`
 * manda cuando está definida: `true` lo enciende en cualquier host y `false` lo apaga (una tienda real
 * desplegada en Vercel). Al ser `NEXT_PUBLIC_*`, el valor queda fijo al compilar.
 *
 * Vive aparte de `lib/demo-defaults.ts` porque lo necesitan piezas livianas (como el enlace de cuenta del
 * header) que no tienen por qué cargar el catálogo empaquetado.
 */
const demoFlag = process.env.NEXT_PUBLIC_DEMO_MODE;

export const demoMode = demoFlag ? demoFlag === "true" : Boolean(process.env.NEXT_PUBLIC_VERCEL_ENV);
