const _defaultSignupUrl = 'https://showra-admin.yisuitec.com/register';

Uri unifiedRegistrationUri({required bool isWeb}) {
  const configured = String.fromEnvironment(
    'SHOWRA_SIGNUP_URL',
    defaultValue: _defaultSignupUrl,
  );
  final uri = Uri.parse(configured);
  return uri.replace(
    queryParameters: {
      ...uri.queryParameters,
      'return_to': isWeb ? 'capture' : 'mobile',
    },
  );
}

String? registrationEmailFromUri(Uri uri) {
  final isNativeReturn =
      uri.scheme == 'showra' && uri.host == 'auth' && uri.path == '/registered';
  final isWebReturn = uri.queryParameters['registered'] == '1';
  if (!isNativeReturn && !isWebReturn) return null;
  return uri.queryParameters['email']?.trim();
}
