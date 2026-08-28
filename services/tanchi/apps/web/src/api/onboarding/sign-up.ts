import { AxiosError, type AxiosInstance } from 'axios';
import { throwSanitizeError } from '@/utils/lib/utils';
import { SignUpErrors } from './entities/errors';
import { type SignUpDto } from './entities/request.entities';
import { type SignedUpDto } from './entities/response.entities';

const extractErrorCode = (error: AxiosError): string | undefined => {
  const data = error.response?.data;
  if (
    data instanceof Object &&
    'message' in data &&
    typeof data.message === 'string'
  ) {
    return data.message;
  }
  return undefined;
};

const signUp =
  (axios: AxiosInstance) =>
  async (dto: SignUpDto): Promise<SignedUpDto> => {
    try {
      const response = await axios.post<SignedUpDto>(
        '/onboarding/business-sign-up',
        dto,
      );
      return response.data;
    } catch (error: unknown) {
      if (error instanceof AxiosError) {
        switch (extractErrorCode(error)) {
          case SignUpErrors.invalidPassword:
            return throwSanitizeError(SignUpErrors.invalidPassword);
          case SignUpErrors.invalidContactName:
            return throwSanitizeError(SignUpErrors.invalidContactName);
          case SignUpErrors.invalidCompany:
            return throwSanitizeError(SignUpErrors.invalidCompany);
          case SignUpErrors.invalidCreditCode:
            return throwSanitizeError(SignUpErrors.invalidCreditCode);
          case SignUpErrors.invalidMailbox:
            return throwSanitizeError(SignUpErrors.invalidMailbox);
          case SignUpErrors.invalidRegistrationProof:
            return throwSanitizeError(SignUpErrors.invalidRegistrationProof);
          case SignUpErrors.mailboxTaken:
            return throwSanitizeError(SignUpErrors.mailboxTaken);
          case SignUpErrors.signupDisabled:
            return throwSanitizeError(SignUpErrors.signupDisabled);
          case SignUpErrors.organizationCreationFailed:
            return throwSanitizeError(SignUpErrors.organizationCreationFailed);
          default:
            return throwSanitizeError(SignUpErrors.signUpFailed);
        }
      }
      return throwSanitizeError(SignUpErrors.signUpFailed);
    }
  };

export { signUp };
