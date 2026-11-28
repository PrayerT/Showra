import Dypnsapi, {
  SendSmsVerifyCodeRequest,
} from "@alicloud/dypnsapi20170525";
import { Config } from "@alicloud/openapi-client";

export interface SmsSender {
  sendVerificationCode(phone: string, code: string): Promise<void>;
}

type SmsConfiguration = Readonly<{
  accessKeyId: string;
  accessKeySecret: string;
  signName: string;
  templateCode: string;
}>;

export class AliyunSmsSender implements SmsSender {
  private readonly client: Dypnsapi;

  constructor(private readonly configuration: SmsConfiguration) {
    this.client = new Dypnsapi(
      new Config({
        accessKeyId: configuration.accessKeyId,
        accessKeySecret: configuration.accessKeySecret,
        endpoint: "dypnsapi.aliyuncs.com",
      })
    );
  }

  async sendVerificationCode(phone: string, code: string): Promise<void> {
    const response = await this.client.sendSmsVerifyCode(
      new SendSmsVerifyCodeRequest({
        phoneNumber: phone,
        signName: this.configuration.signName,
        templateCode: this.configuration.templateCode,
        templateParam: JSON.stringify({ code, min: "5" }),
        countryCode: "86",
        interval: 60,
        validTime: 300,
        returnVerifyCode: false,
      })
    );
    if (response.body?.code !== "OK" || response.body?.success !== true) {
      throw new Error(
        `Aliyun SMS authentication rejected request: ${response.body?.code ?? "unknown"}`
      );
    }
  }
}

export function createSmsSender(
  configuration: Readonly<{
    accessKeyId: string | undefined;
    accessKeySecret: string | undefined;
    signName: string | undefined;
    templateCode: string | undefined;
  }>
): SmsSender | null {
  if (
    configuration.accessKeyId === undefined ||
    configuration.accessKeySecret === undefined ||
    configuration.signName === undefined ||
    configuration.templateCode === undefined
  ) {
    return null;
  }
  return new AliyunSmsSender(configuration as SmsConfiguration);
}
