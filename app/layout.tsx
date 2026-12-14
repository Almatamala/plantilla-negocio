import type { Metadata } from "next";
import { demoMode, demoStoreConfig } from "@/lib/demo-defaults";
import "./globals.css";

/**
 * Título de la pestaña: en la demo es el nombre de la tienda (`lib/demo-defaults.ts`), así la primera
 * visita ya no muestra «Tienda Base»; fuera de la demo queda el de la plantilla.
 */
const storeName = demoMode ? demoStoreConfig.name : "Tienda Base";

export const metadata: Metadata = {
  title: { default: `${storeName} | Plantilla de comercio`, template: `%s | ${storeName}` },
  description: "Tienda de panadería artesanal con pedidos agendados, conectada a la API dockerizada.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return <html lang="es"><body>{children}</body></html>;
}
