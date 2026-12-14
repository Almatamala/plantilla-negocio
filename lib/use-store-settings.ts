"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { loadResource } from "@/lib/resource";
import { demoMode, demoStoreConfig, hasStoreContent } from "@/lib/demo-defaults";
import { mergeSettings, storeConfig, type ApiSettings, type StoreConfig } from "@/lib/store-config";

/** Ajustes tal como los devuelve `GET /api/settings`, con los campos de solo lectura que agrega la API. */
export type RawSettings = ApiSettings & { id?: unknown; updated_at?: unknown };

/**
 * Lectura **compartida** de `GET /api/settings` (con respaldo de la última versión conocida).
 *
 * La tienda la usa a través de `useStoreSettings` y el editor visual la usa tal cual para mandar el
 * objeto completo al guardar; al compartir la clave, la página del editor hace **una** petición y no dos.
 */
export function loadSettings() {
  return loadResource<RawSettings>("settings", () => apiFetch<RawSettings>("/api/settings"));
}

/**
 * Ajustes de tienda (nombre, anuncio, hero, historia, WhatsApp, Instagram y paleta) con respaldo de
 * **última versión conocida** si la API no responde.
 *
 * Antes la tienda, la ficha, la cuenta y el checkout repetían el mismo efecto (fetch + `mergeSettings` +
 * caché). Devuelve los valores de la plantilla hasta que responde la API.
 *
 * En **modo demo** (D57) el punto de partida es la identidad de Bosque (`lib/demo-defaults.ts`), no la
 * plantilla: así la primera visita con la API lenta, caída o con la base sin sembrar nunca muestra
 * «Tienda Base». La API sigue mandando cuando responde con contenido; una fila vacía (`hasStoreContent`
 * en `false`) no reemplaza la identidad de la demo.
 */
export function useStoreSettings(): { config: StoreConfig; loading: boolean } {
  const [config, setConfig] = useState<StoreConfig>(demoMode ? demoStoreConfig : storeConfig);
  // En la demo la identidad ya es la de Bosque, así que no hay nada que esperar. Fuera de ella el nombre
  // inicial es el de la plantilla («Tienda Base») y las pantallas muestran un esqueleto en su lugar.
  const [loading, setLoading] = useState(!demoMode);

  useEffect(() => {
    let active = true;
    void loadSettings().then(({ value }) => {
      if (!active) return;
      setLoading(false);
      if (!value) {
        // Sin respuesta ni respaldo: en la demo se queda con Bosque en vez de la plantilla.
        if (demoMode) setConfig(demoStoreConfig);
        return;
      }
      if (demoMode && !hasStoreContent(value)) {
        setConfig(demoStoreConfig);
        return;
      }
      setConfig((current) => mergeSettings(current, value));
    });
    return () => {
      active = false;
    };
  }, []);

  return { config, loading };
}
