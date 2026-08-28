import { db } from "../../db.ts";
import { env } from "../../env.ts";
import { llm } from "@shared/llm";
import { CatalogClient } from "@shared/catalog/client";
import { createSourcingProvider, type SourcingProvider } from "@shared/sourcing";
import {
  createCompanyRegistryClient,
  type CompanyRegistryClient,
} from "@shared/company-registry";
import { createQueue } from "@shared/queue";
import { EnginePostgres } from "./repository/engine/engine.postgres.ts";
import { EngineRepository } from "./repository/engine/engine.repository.ts";
import { ChasseurService } from "./agents/chasseur/chasseur.service.ts";
import { ProfilerService } from "./agents/profiler/profiler.service.ts";
import { CopywriterService } from "./agents/copywriter/copywriter.service.ts";
import { AnalysteService } from "./agents/analyste/analyste.service.ts";
import { EngineService } from "./engine.service.ts";
import { createEngineRouter } from "./engine.controller.ts";
import { startEngineWorker } from "./engine.worker.ts";
import { startAnalysteWorker } from "./analyste.worker.ts";
import {
  ANALYSTE_QUEUE_NAME,
  ENGINE_QUEUE_NAME,
} from "./engine.constants.ts";

const engineRepository = new EngineRepository(new EnginePostgres(db));

const sourcing: SourcingProvider | null =
  env.HUNTER_API_KEY === undefined
    ? null
    : createSourcingProvider("hunter", env.HUNTER_API_KEY);

const companyRegistry: CompanyRegistryClient | null = createCompanyRegistryClient(
  env.GONGSHANG_APPCODE
);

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

const chasseur = new ChasseurService(
  engineRepository,
  llm,
  sourcing,
  companyRegistry
);
const profiler = new ProfilerService(engineRepository, llm);
const copywriter = new CopywriterService(
  engineRepository,
  llm,
  catalogClient,
  "tanchi"
);
const analyste = new AnalysteService(engineRepository, llm);

const engineService = new EngineService(
  engineRepository,
  chasseur,
  profiler,
  copywriter
);

const engineQueue = createQueue(ENGINE_QUEUE_NAME);
const analysteQueue = createQueue(ANALYSTE_QUEUE_NAME);

export const engineRouter = createEngineRouter(
  engineQueue,
  analysteQueue,
  engineService
);

export function startEngineWorkers(): void {
  startEngineWorker(engineQueue, engineService, engineRepository);
  startAnalysteWorker(analysteQueue, analyste, engineRepository);
}
