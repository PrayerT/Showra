interface ImportMetaEnv {
  readonly VITE_API_URL: string;
  readonly VITE_POSTHOG_KEY?: string;
  readonly VITE_POSTHOG_HOST?: string;
  readonly VITE_SHOWRA_ADMIN_ORIGIN?: string;
  readonly VITE_SHOWRA_CAPTURE_ORIGIN?: string;
  readonly VITE_SHOWRA_GROWTH_ORIGIN?: string;
  readonly VITE_SHOWRA_MOBILE_RETURN_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
