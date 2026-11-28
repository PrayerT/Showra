import type { DbClient } from "@shared/db";
import { ARRAY, throwSanitizeError } from "@shared/utils";
import type { BusinessLicenseFields } from "@shared/business-license-ocr";
import type {
  FinalizeRegistrationInput,
  LicenseChallenge,
  PhoneChallenge,
  RegistrationProof,
  RegistryStatus,
} from "./registration.entities.ts";

export class RegistrationPostgres {
  constructor(private readonly db: DbClient) {}

  async createLicenseChallenge(input: Readonly<{
    id: string;
    tokenDigest: string;
    documentSha256: string;
    ocrProvider: string;
    ocrModel: string;
    fields: BusinessLicenseFields;
    registryStatus: RegistryStatus;
    registrySnapshot: Readonly<Record<string, unknown>> | null;
    expiresAt: Date;
  }>): Promise<void> {
    try {
      await this.db`
        INSERT INTO registration_license_challenge (
          id, token_digest, document_sha256, ocr_provider, ocr_model,
          extracted_fields, registry_status, registry_snapshot, expires_at
        ) VALUES (
          ${input.id}, ${input.tokenDigest}, ${input.documentSha256},
          ${input.ocrProvider}, ${input.ocrModel},
          ${this.db.json(input.fields as never)}, ${input.registryStatus},
          ${input.registrySnapshot === null ? null : this.db.json(input.registrySnapshot as never)},
          ${input.expiresAt}
        )
      `;
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async getLicenseByTokenDigest(tokenDigest: string): Promise<LicenseChallenge | null> {
    try {
      const rows = await this.db<ReadonlyArray<LicenseChallenge>>`
        SELECT id, document_sha256, ocr_provider, ocr_model, extracted_fields,
               registry_status, registry_snapshot
        FROM registration_license_challenge
        WHERE token_digest = ${tokenDigest}
          AND expires_at > NOW()
          AND consumed_at IS NULL
        LIMIT 1
      `;
      return rows[ARRAY.FIRST_INDEX] ?? null;
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async getRecentPhoneChallenge(phone: string): Promise<PhoneChallenge | null> {
    try {
      const rows = await this.db<ReadonlyArray<PhoneChallenge>>`
        SELECT id, license_challenge_id, phone, code_digest, attempts, created_at
        FROM registration_phone_challenge
        WHERE phone = ${phone}
        ORDER BY created_at DESC
        LIMIT 1
      `;
      return rows[ARRAY.FIRST_INDEX] ?? null;
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async getPhoneChallengeById(id: string): Promise<PhoneChallenge | null> {
    try {
      const rows = await this.db<ReadonlyArray<PhoneChallenge>>`
        SELECT id, license_challenge_id, phone, code_digest, attempts, created_at
        FROM registration_phone_challenge
        WHERE id = ${id}
        LIMIT 1
      `;
      return rows[ARRAY.FIRST_INDEX] ?? null;
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async createPhoneChallenge(input: Readonly<{
    id: string;
    licenseChallengeId: string;
    phone: string;
    codeDigest: string;
    expiresAt: Date;
  }>): Promise<void> {
    try {
      await this.db`
        INSERT INTO registration_phone_challenge (
          id, license_challenge_id, phone, code_digest, expires_at
        ) VALUES (
          ${input.id}, ${input.licenseChallengeId}, ${input.phone},
          ${input.codeDigest}, ${input.expiresAt}
        )
      `;
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async verifyPhoneChallenge(input: Readonly<{
    id: string;
    suppliedCodeDigest: string;
    verificationTokenDigest: string;
    tokenExpiresAt: Date;
  }>): Promise<Readonly<{ matched: boolean; attempts: number }> | null> {
    try {
      const rows = await this.db<
        ReadonlyArray<Readonly<{ matched: boolean; attempts: number }>>
      >`
        UPDATE registration_phone_challenge
        SET attempts = attempts + 1,
            verified_at = CASE
              WHEN code_digest = ${input.suppliedCodeDigest} THEN NOW()
              ELSE verified_at
            END,
            verification_token_digest = CASE
              WHEN code_digest = ${input.suppliedCodeDigest}
                THEN ${input.verificationTokenDigest}
              ELSE verification_token_digest
            END,
            token_expires_at = CASE
              WHEN code_digest = ${input.suppliedCodeDigest}
                THEN ${input.tokenExpiresAt}
              ELSE token_expires_at
            END
        WHERE id = ${input.id}
          AND expires_at > NOW()
          AND consumed_at IS NULL
          AND verified_at IS NULL
          AND attempts < 5
        RETURNING code_digest = ${input.suppliedCodeDigest} AS matched, attempts
      `;
      return rows[ARRAY.FIRST_INDEX] ?? null;
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async getRegistrationProof(
    licenseTokenDigest: string,
    phoneVerificationTokenDigest: string
  ): Promise<RegistrationProof | null> {
    try {
      const rows = await this.db<
        ReadonlyArray<
          Readonly<{
            license_id: string;
            document_sha256: string;
            ocr_provider: string;
            ocr_model: string;
            extracted_fields: BusinessLicenseFields;
            registry_status: RegistryStatus;
            registry_snapshot: Readonly<Record<string, unknown>> | null;
            phone_challenge_id: string;
            phone: string;
            phone_verified_at: Date;
          }>
        >
      >`
        SELECT l.id AS license_id, l.document_sha256, l.ocr_provider,
               l.ocr_model, l.extracted_fields, l.registry_status,
               l.registry_snapshot, p.id AS phone_challenge_id, p.phone,
               p.verified_at AS phone_verified_at
        FROM registration_license_challenge l
        JOIN registration_phone_challenge p ON p.license_challenge_id = l.id
        WHERE l.token_digest = ${licenseTokenDigest}
          AND p.verification_token_digest = ${phoneVerificationTokenDigest}
          AND l.expires_at > NOW()
          AND p.token_expires_at > NOW()
          AND l.consumed_at IS NULL
          AND p.consumed_at IS NULL
          AND p.verified_at IS NOT NULL
        LIMIT 1
      `;
      const row = rows[ARRAY.FIRST_INDEX];
      if (row === undefined) return null;
      return {
        licenseChallenge: {
          id: row.license_id,
          document_sha256: row.document_sha256,
          ocr_provider: row.ocr_provider,
          ocr_model: row.ocr_model,
          extracted_fields: row.extracted_fields,
          registry_status: row.registry_status,
          registry_snapshot: row.registry_snapshot,
        },
        phoneChallengeId: row.phone_challenge_id,
        phone: row.phone,
        phoneVerifiedAt: row.phone_verified_at,
      };
    } catch (error) {
      return throwSanitizeError(error);
    }
  }

  async finalizeRegistration(input: FinalizeRegistrationInput): Promise<boolean> {
    try {
      return await this.db.begin(async (tx) => {
        const locked = await tx<ReadonlyArray<Readonly<{ valid: boolean }>>>`
          SELECT TRUE AS valid
          FROM registration_license_challenge l
          JOIN registration_phone_challenge p ON p.license_challenge_id = l.id
          WHERE l.id = ${input.proof.licenseChallenge.id}
            AND p.id = ${input.proof.phoneChallengeId}
            AND l.token_digest = ${input.licenseTokenDigest}
            AND p.verification_token_digest = ${input.phoneVerificationTokenDigest}
            AND l.expires_at > NOW()
            AND p.token_expires_at > NOW()
            AND l.consumed_at IS NULL
            AND p.consumed_at IS NULL
            AND p.verified_at IS NOT NULL
          FOR UPDATE OF l, p
        `;
        if (locked.length === 0) return false;

        await tx`
          INSERT INTO organization_registration_identity (
            organization_id, user_id, phone, phone_verified_at,
            login_email, reserved_sender_email, enterprise_verification_status,
            company_name, unified_social_credit_code, legal_representative,
            registered_address, business_scope, document_sha256, evidence
          ) VALUES (
            ${input.organizationId}, ${input.userId}, ${input.proof.phone},
            ${input.proof.phoneVerifiedAt}, ${input.loginEmail}, ${input.loginEmail},
            ${input.enterpriseVerificationStatus}, ${input.companyName},
            ${input.unifiedSocialCreditCode}, ${input.legalRepresentative || null},
            ${input.registeredAddress || null}, ${input.businessScope || null},
            ${input.proof.licenseChallenge.document_sha256},
            ${tx.json({
              ocrProvider: input.proof.licenseChallenge.ocr_provider,
              ocrModel: input.proof.licenseChallenge.ocr_model,
              extracted: input.proof.licenseChallenge.extracted_fields,
              registryStatus: input.proof.licenseChallenge.registry_status,
              registrySnapshot: input.proof.licenseChallenge.registry_snapshot,
              confirmed: {
                companyName: input.companyName,
                unifiedSocialCreditCode: input.unifiedSocialCreditCode,
                legalRepresentative: input.legalRepresentative,
                registeredAddress: input.registeredAddress,
                businessScope: input.businessScope,
              },
            } as never)}
          )
        `;
        await tx`
          UPDATE registration_license_challenge
          SET consumed_at = NOW()
          WHERE id = ${input.proof.licenseChallenge.id}
        `;
        await tx`
          UPDATE registration_phone_challenge
          SET consumed_at = NOW()
          WHERE id = ${input.proof.phoneChallengeId}
        `;
        return true;
      });
    } catch (error) {
      return throwSanitizeError(error);
    }
  }
}
