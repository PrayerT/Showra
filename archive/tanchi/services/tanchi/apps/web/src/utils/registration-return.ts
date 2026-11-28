export type RegistrationSource =
  | 'admin'
  | 'capture'
  | 'growth'
  | 'mobile'
  | 'tanchi';

const sourceLabels: Readonly<Record<RegistrationSource, string>> = {
  admin: 'Showra 企业后台',
  capture: 'Showra 采集网页',
  growth: 'Showra 获客',
  mobile: 'Showra App',
  tanchi: 'Showra 获客工作台',
};

const sourceDestinations: Readonly<Record<RegistrationSource, string>> = {
  admin:
    import.meta.env.VITE_SHOWRA_ADMIN_ORIGIN ??
    'https://showra-admin.yisuitec.com/login',
  capture:
    import.meta.env.VITE_SHOWRA_CAPTURE_ORIGIN ??
    'https://showra-capture.yisuitec.com/login',
  growth:
    import.meta.env.VITE_SHOWRA_GROWTH_ORIGIN ??
    'https://showra-growth.yisuitec.com/',
  mobile: import.meta.env.VITE_SHOWRA_MOBILE_RETURN_URL ?? 'showra://auth/registered',
  tanchi: '/',
};

export function registrationSource(value: string | null): RegistrationSource | null {
  return value !== null && value in sourceDestinations
    ? (value as RegistrationSource)
    : null;
}

export function registrationSourceLabel(source: RegistrationSource): string {
  return sourceLabels[source];
}

export function registrationReturnUrl(
  source: RegistrationSource,
  email: string,
): string {
  const destination = new URL(sourceDestinations[source], window.location.origin);
  destination.searchParams.set('registered', '1');
  destination.searchParams.set('email', email);
  return destination.toString();
}
