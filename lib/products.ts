/** Solo dos estados: `active` (visible en la tienda) e `inactive` (oculto en la tienda, visible en el panel). */
export type ProductStatus = "active" | "inactive";

export type Product = {
  id: string;
  slug: string;
  name: string;
  price: number;
  category: string;
  description: string;
  tone: "warm" | "deep" | "light" | "classic";
  images?: string[];
  image_url?: string | null;
  ingredients?: string;
  allergens?: string[];
  inventory: number;
  status: ProductStatus;
  /** Días de preparación antes de poder retirar el pedido (D35). */
  preparation_days: number;
};

/* La carta de ejemplo («Producto Uno»…) se retiró: la tienda solo muestra el catálogo que llega de la API
 * (o el respaldo empaquetado de la demo, ver `lib/demo-defaults.ts`). Sin catálogo, la vitrina queda vacía
 * con su aviso, en vez de inventar productos que la tienda no vende. */

/** Producto tal como lo devuelve la API (`/api/products`). */
export type ApiProduct = {
  id: string;
  slug: string;
  name: string;
  price: number;
  description: string | null;
  status: ProductStatus;
  inventory: number;
  preparation_days: number;
  images: string[];
  image_url: string | null;
  ingredients?: string | null;
  allergens: string[];
  category_id: string | null;
};

const productTones = ["warm", "light", "deep", "classic"] as const;

/** Normaliza un producto de la API al modelo que usan las pantallas. */
export function mapApiProduct(row: ApiProduct, index: number, categories: Map<string, string> = new Map()): Product {
  return {
    id: row.id,
    slug: row.slug,
    name: row.name,
    price: row.price,
    category: categories.get(row.category_id ?? "") ?? "Productos",
    tone: productTones[index % productTones.length],
    description: row.description ?? "",
    images: row.images ?? [],
    image_url: row.image_url,
    ingredients: row.ingredients ?? undefined,
    allergens: row.allergens ?? [],
    status: row.status,
    inventory: row.inventory,
    preparation_days: row.preparation_days ?? 0,
  };
}

export const formatPrice = (price: number) => new Intl.NumberFormat("es-CL", { style: "currency", currency: "CLP", maximumFractionDigits: 0 }).format(price);
