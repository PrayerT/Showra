import { expect, test } from "vitest";
import { channelLabels, formatDate, fullName, stageLabels } from "./labels";

test("阶段标签为中文", () => {
  expect(stageLabels.identified).toBe("已识别");
  expect(stageLabels.contacted).toBe("已联系");
  expect(stageLabels.won).toBe("成交");
});

test("渠道标签为中文", () => {
  expect(channelLabels.email).toBe("邮件");
  expect(channelLabels.call).toBe("电话");
});

test("姓名拼接", () => {
  expect(fullName("张", "三")).toBe("张 三");
  expect(fullName("", "三")).toBe("三");
  expect(fullName("", "")).toBe("—");
});

test("日期格式化", () => {
  expect(formatDate("2026-08-23T10:00:00Z")).toBe("2026-08-23");
  expect(formatDate(null)).toBe("—");
});
