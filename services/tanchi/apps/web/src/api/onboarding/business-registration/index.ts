import { AxiosError, type AxiosInstance } from 'axios';
import { throwSanitizeError } from '@/utils/lib/utils';
import { BusinessRegistrationErrors } from '../entities/errors';
import type {
  RequestPhoneVerificationDto,
  VerifyPhoneDto,
} from '../entities/request.entities';
import type {
  PhoneChallengeDto,
  RecognizedBusinessLicenseDto,
  VerifiedPhoneDto,
} from '../entities/response.entities';

function errorCode(error: unknown): string {
  if (!(error instanceof AxiosError)) return 'unknown';
  const data = error.response?.data;
  return data instanceof Object && 'message' in data && typeof data.message === 'string'
    ? data.message
    : 'unknown';
}

function registrationError(error: unknown): never {
  const code = errorCode(error);
  return throwSanitizeError(
    Object.values(BusinessRegistrationErrors).includes(
      code as BusinessRegistrationErrors,
    )
      ? code
      : 'registrationFailed',
  );
}

export const recognizeBusinessLicense =
  (axios: AxiosInstance) =>
  async (file: File): Promise<RecognizedBusinessLicenseDto> => {
    const form = new FormData();
    form.append('license', file);
    try {
      const response = await axios.post<RecognizedBusinessLicenseDto>(
        '/onboarding/business-license/recognize',
        form,
      );
      return response.data;
    } catch (error) {
      return registrationError(error);
    }
  };

export const requestPhoneVerification =
  (axios: AxiosInstance) =>
  async (dto: RequestPhoneVerificationDto): Promise<PhoneChallengeDto> => {
    try {
      const response = await axios.post<PhoneChallengeDto>(
        '/onboarding/phone/request',
        dto,
      );
      return response.data;
    } catch (error) {
      return registrationError(error);
    }
  };

export const verifyPhone =
  (axios: AxiosInstance) =>
  async (dto: VerifyPhoneDto): Promise<VerifiedPhoneDto> => {
    try {
      const response = await axios.post<VerifiedPhoneDto>(
        '/onboarding/phone/verify',
        dto,
      );
      return response.data;
    } catch (error) {
      return registrationError(error);
    }
  };
