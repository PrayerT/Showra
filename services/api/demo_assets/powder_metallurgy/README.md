# 粉末冶金测试素材

`gerotor-real-original.jpg` 是用于验证 Showra 正式采集链路的真实 gerotor
内外转子照片。原图作者为 HydremWadowice，来源为 Wikimedia Commons，采用
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 许可：

- 来源页：<https://commons.wikimedia.org/wiki/File:Ko%C5%82a_z%C4%99bate_pompy_gerotorowej.jpg>
- SHA-256：`524d0ff8e268e85ab5805f99ac34c4faee56bdecdbbe5319d5e523ffda25a1fe`

该图片必须通过 `capture-sessions/.../media/presign`、预签名上传、`media/complete`
和 `finalize` 接口进入系统。白底图和场景图由 Showra 自身任务链生成，不能由初始化
命令直接登记为正式产品资产。

## 50 产品批量验证素材

`batch50/` 包含 50 个独立粉末冶金产品的原始输入图和 `manifest.json`：

- 烧结传动件 15 个；
- 烧结轴承与衬套 20 个；
- 泵类转子 15 个。

Manifest 保存每个产品的名称、内部测试型号、预期分类、来源页、作者、许可证和派生关系。
这些图片只作为采集接口的原始输入，产品、白底图和场景图必须由 Showra 正式任务链创建。
批量导入产生的本地数据库 UUID 和任务 ID 不进入仓库。

## 历史占位图

本目录中的四张 WebP 图片由 OpenAI 内置 imagegen 于 2026-08-05 生成，用于
`seed_powder_metallurgy_demo` 本地演示数据：

- `sintered-spur-gear.webp`：铁基烧结直齿轮；
- `planetary-gear-set.webp`：粉末冶金行星齿轮组；
- `gerotor-set.webp`：内外转子组件；
- `sintered-bronze-bushings.webp`：含油烧结青铜轴套。

图片是品牌中性的 AI 目录示意图，不是企业实拍、第三方厂商产品照片或生产能力证据。
管理命令不会把它们登记为产品资产；正式产品图片只能通过上传和生成任务链进入系统。

完整生成 Prompt 与资料来源见
[`docs/demo/powder-metallurgy-demo.md`](../../../../docs/demo/powder-metallurgy-demo.md)。
