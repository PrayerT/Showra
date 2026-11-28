import { db } from "../../db.ts";
import { env } from "../../env.ts";
import { CatalogClient } from "@shared/catalog/client";
import { SettingsPostgres } from "./repository/settings/settings.postgres.ts";
import { SettingsRepository } from "./repository/settings/settings.repository.ts";
import { SettingsService } from "./settings.service.ts";
import { createSettingsRouter } from "./settings.controller.ts";

const settingsRepository = new SettingsRepository(new SettingsPostgres(db));

const catalogClient: CatalogClient | null =
  env.SHOWRA_CATALOG_SERVICE_SIGNING_KEY === undefined ||
  env.SHOWRA_CATALOG_ORGANIZATION_ID === undefined
    ? null
    : new CatalogClient({
        baseUrl: env.SHOWRA_CATALOG_API_BASE_URL,
        signingKey: env.SHOWRA_CATALOG_SERVICE_SIGNING_KEY,
        organizationId: env.SHOWRA_CATALOG_ORGANIZATION_ID,
        publicOrigin: env.SHOWRA_PUBLIC_ORIGIN,
      });

const settingsService = new SettingsService(settingsRepository, catalogClient);

export const settingsRouter = createSettingsRouter(settingsService);
