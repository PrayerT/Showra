# Showra 粉末冶金正式流程测试数据

## 数据边界

`seed_powder_metallurgy_demo` 创建独立测试租户 `SINTERA 精密烧结件有限公司`，
以及四个行业中真实存在的粉末冶金产品族。它们按正式产品记录参与 Catalog 流程，
但测试企业名称、联系方式和内部型号不代表现实世界中的注册企业、库存、报价或认证。

产品以 `ACTIVE` 进入本地后台，且不带 `_demo_data` 特权标记。初始化命令不直接登记
任何生成图片；产品图片必须经过正式采集上传、系统任务生成、人工审核和公开可见性设置。
目录保持 `DRAFT`，直到至少一个产品完成这条链路。

## 产品与资料来源

| 产品 | 行业事实来源 | 使用范围 |
| --- | --- | --- |
| 铁基烧结直齿轮 | [BLUE 粉末冶金齿轮资料](https://powdermetallurgy.com/powder-metallurgy-gear/) | 齿轮类型、材料族、制造流程与典型应用；未使用其图片 |
| 粉末冶金行星齿轮组 | [BLUE 粉末冶金齿轮资料](https://powdermetallurgy.com/powder-metallurgy-gear/) | 行星齿轮产品族与工艺边界；未使用其图片 |
| 粉末冶金内外转子组件 | [Wikimedia Commons gerotor 实物图](https://commons.wikimedia.org/wiki/File:Ko%C5%82a_z%C4%99bate_pompy_gerotorowej.jpg)、[粉末冶金件图库](https://powdermetallurgy.com/powder-metallurgy-parts-gallery/) | 实物图按 CC BY-SA 4.0 作为正式上传链路的原始证据；其余资料仅作类别参照 |
| 含油烧结青铜轴套 | [烧结含油轴套资料](https://www.powdermetalgear.com/powder-metallurgy/sintered-bushing/sintered-iron-bushings.html)、[Wikimedia Commons 青铜烧结轴套](https://commons.wikimedia.org/wiki/File:DSM_Bronze_Sintered_Bush.jpeg) | 材料、含油结构、工况参数类别与外观参照；未直接复用图片 |

外部资料只作为行业参考 Evidence 保存，不证明测试企业自身能力。官网明确禁止下载的图库素材
没有进入仓库。Wikimedia gerotor 图片保留作者、来源与许可证，并作为上传接口测试的原始证据；
由它生成的白底图和场景图永久标记为 AI 生成。

## 历史占位图 Prompt（不注册为正式资产）

仓库仍保留四张早期界面占位图，均使用内置 imagegen 的 `product-mockup` 模式生成，
但初始化命令不会把它们登记到正式产品。它们统一采用暖灰色影棚背景、4:3 横图、品牌中性且无文字水印：

1. `sintered-spur-gear.webp`：粉末冶金直齿轮，铁基烧结纹理、中心键槽、三分之四俯视。
2. `planetary-gear-set.webp`：一个内齿圈、太阳轮与三颗行星轮组成的紧凑齿轮组。
3. `gerotor-set.webp`：成对的内外转子，分开展示相互匹配的摆线型线。
4. `sintered-bronze-bushings.webp`：三只不同尺寸的含油烧结青铜圆柱轴套。

共同约束：机械结构合理、B2B 工业目录摄影、柔和影棚光、克制接触阴影；无品牌、无文字、
无水印、无包装，不把 AI 图描述为实拍证据。

## 本地创建

```bash
uv run --project services/api python services/api/manage.py seed_powder_metallurgy_demo
```

默认登录：

```text
owner@sintera-pm.example / showra-demo
```

管理命令可重复执行，不会重复创建产品、素材、Evidence、成员或目录条目。
