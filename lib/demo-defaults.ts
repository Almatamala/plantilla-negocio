import rawSnapshot from "@/scripts/demo-snapshot.json";
import type { Product, ProductStatus } from "@/lib/products";
import { mergeSettings, storeConfig, type ApiSettings } from "@/lib/store-config";

/**
 * Identidad y catálogo de la **demo de BOSQUE**, tomados de `scripts/demo-snapshot.json`
 * (lo escribe `npm run demo:export`). Es el respaldo del frontend, no un segundo origen de verdad.
 *
 * El problema que resuelve: la tienda arrancaba con los valores de la plantilla («Tienda Base») y solo
 * se veía Bosque cuando `GET /api/settings` respondía. Así, una primera visita con la API lenta, caída
 * o con la base sin sembrar mostraba «Tienda Base» en vez de la repostería. Con esto, la demo **parte**
 * de Bosque y la API solo la ajusta: lo que no responde nunca deja la tienda con la identidad genérica.
 *
 * Modo demo: se activa **solo en Vercel** (el despliegue de la demo). `NEXT_PUBLIC_VERCEL_ENV` la
 * inyecta Vercel al compilar, así que en local vale `undefined` y la tienda sigue partiendo de la
 * plantilla: este respaldo nunca cambia un desarrollo. En Vercel se prende solo, sin tener que cargar
 * una variable más, y se apaga con `NEXT_PUBLIC_DEMO_MODE=false` para desplegar una tienda real.
 * Al ser `NEXT_PUBLIC_*`, se fija al compilar.
 */
const demoFlag = process.env.NEXT_PUBLIC_DEMO_MODE;
export const demoMode = demoFlag ? demoFlag === "true" : Boolean(process.env.NEXT_PUBLIC_VERCEL_ENV);

type SnapshotProduct = {
  name: string;
  slug: string;
  category: string;
  price: number;
  description?: string | null;
  ingredients?: string | null;
  allergens?: string[];
  status?: string;
  inventory?: number;
  preparation_days?: number;
  image_url?: string | null;
  images?: string[];
};

const snapshot = rawSnapshot as unknown as {
  categories: { name: string; slug: string }[];
  products: SnapshotProduct[];
  settings: Partial<ApiSettings>;
};

/** Los tonos de relleno se reparten igual que en `mapApiProduct`, para que el catálogo no cambie de look. */
const productTones = ["warm", "light", "deep", "classic"] as const;

const categoryNames = new Map(snapshot.categories.map((category) => [category.slug, category.name]));

/**
 * Catálogo de la demo con la forma que usan las pantallas. Los ids llevan el prefijo `demo-` para no
 * chocar con los de la API; cuando llega el catálogo real, `useCatalog` purga del carrito esos ítems.
 */
export const demoProducts: Product[] = (snapshot.products ?? []).map((row, index) => ({
  id: `demo-${row.slug}`,
  slug: row.slug,
  name: row.name,
  price: row.price,
  category: categoryNames.get(row.category) ?? "Productos",
  tone: productTones[index % productTones.length],
  description: row.description ?? "",
  images: row.images ?? [],
  image_url: row.image_url ?? null,
  ingredients: row.ingredients || undefined,
  allergens: row.allergens ?? [],
  status: (row.status === "inactive" ? "inactive" : "active") satisfies ProductStatus,
  inventory: row.inventory ?? 0,
  preparation_days: row.preparation_days ?? 0,
}));

/** Ajustes de la demo con la forma de `GET /api/settings`; cada campo se copia por nombre. */
export const demoApiSettings: ApiSettings = {
  name: snapshot.settings.name ?? storeConfig.name,
  announcement: snapshot.settings.announcement ?? null,
  hero_title: snapshot.settings.hero_title ?? null,
  hero_description: snapshot.settings.hero_description ?? null,
  hero_image: snapshot.settings.hero_image ?? null,
  hero_image_position: snapshot.settings.hero_image_position ?? null,
  hero_logo: snapshot.settings.hero_logo ?? null,
  hero_logo_shape: snapshot.settings.hero_logo_shape ?? null,
  hero_eyebrow: snapshot.settings.hero_eyebrow ?? null,
  story_headline: snapshot.settings.story_headline ?? null,
  story_description: snapshot.settings.story_description ?? null,
  story_eyebrow: snapshot.settings.story_eyebrow ?? null,
  story_image: snapshot.settings.story_image ?? null,
  footer_location: snapshot.settings.footer_location ?? null,
  footer_tagline: snapshot.settings.footer_tagline ?? null,
  contact_email: snapshot.settings.contact_email ?? null,
  contact_phone: snapshot.settings.contact_phone ?? null,
  whatsapp_phone: snapshot.settings.whatsapp_phone ?? null,
  instagram_url: snapshot.settings.instagram_url ?? null,
  theme_colors: snapshot.settings.theme_colors ?? null,
};

/**
 * Ajustes con los que la demo arranca **antes** de que la API responda (y a los que vuelve si no
 * responde): la identidad de Bosque combinada con la plantilla con la misma regla que usa la tienda
 * (`mergeSettings`), así el respaldo se ve igual que la API.
 */
export const demoStoreConfig = mergeSettings(storeConfig, demoApiSettings);

/**
 * Productos con los que se dibuja la vitrina: los de la demo o, fuera del modo demo, ninguno. La tienda
 * nunca inventa productos: si la API no responde, la vitrina queda vacía hasta que conteste.
 */
export const initialProducts: Product[] = demoMode ? demoProducts : [];

/**
 * ¿La fila de `store_settings` tiene contenido propio? Una base recién creada responde con el nombre de
 * la plantilla y todos los textos vacíos; eso **no** es una tienda configurada, así que en modo demo la
 * vista conserva la identidad de Bosque en vez de pintar una repostería sin nombre.
 */
export function hasStoreContent(raw: ApiSettings): boolean {
  const name = raw.name?.trim() ?? "";
  return Boolean(
    (name && name !== storeConfig.name) ||
      raw.announcement?.trim() ||
      raw.hero_title?.trim() ||
      raw.hero_description?.trim() ||
      raw.hero_image?.trim() ||
      raw.hero_eyebrow?.trim() ||
      raw.story_headline?.trim() ||
      (raw.theme_colors && Object.keys(raw.theme_colors).length > 0),
  );
}
