# 背景生成方案决策

日期：2026-07-17

## 1. 当前已经完成的抠图基线

- 输入压缩包共 12 张 JPG：4 张拼图和 8 张单图。
- Cutout 1.1 已在 CUDA 上处理 12/12 张图片。
- 本轮成品选择 `W1_white_screen_unmix`。
- W1 不修改 Alpha。
- `alpha >= 254` 的不透明主体区域 RGB 改动像素为 0。
- 带白边四宫格的注册对比指标为 IoU `0.984534`、Boundary F1 `0.980634`，是四宫格方案中最稳定的。

最终 RGBA：

`w1_full_resolution/rgba/`

## 2. 必须坚持的主体保护方式

生成模型不应该负责重新画人物。

正式工作流应当是：

1. Cutout 1.1 + W1 得到原始主体 RGBA。
2. 分析主体姿势、服装颜色、视角、脚底位置和可用留白。
3. 只让背景模型生成背景或背景参考图。
4. 本地把原始 RGBA 覆盖回背景。
5. 在本地生成接触阴影、环境色和轻微边缘融合。
6. 自动校验不透明主体 RGB 差异仍为 0。

这样可以把“背景好不好”和“人物有没有被重画”拆成两个独立问题。

## 3. 供应商判断

| 方案 | 优点 | 当前风险 | 建议 |
|---|---|---|---|
| PhotoRoom | AI Background、主体定位和阴影是一体化能力；Studio 背景模型偏电商场景；单次调用可组合多个编辑能力 | 官方接口仍以一张输入图和一个画布级 AI 背景为主；没有文档证明四个格子可分别使用四个独立背景提示词 | 第一优先级的单图外部 API 基准 |
| GPT Image 2 | 背景创意、风格变化和多面板构图空间更大；可一次生成一张含四种场景的背景四宫格 | 精确构图和跨格隔离仍需实测；不能依赖编辑模式保证人物像素绝对不变 | 用于“背景单独生成 + 本地合成” |
| Bria | `high_control`、原始位置和自定义坐标控制较强 | 产品摄影导向明显，全身服装模特的适配度未验证 | 第二个外部 API 对照组 |
| Claid | 接受透明前景，支持原始位置和绝对位置控制 | 同样偏商品摄影；人物、头发和脚底接触效果需要实测 | Bria 的备选对照组 |
| 模板库 + 生成变体 | 稳定、可复用、能按服装风格检索，且主体和构图完全可控 | 前期需要积累场景模板、标签和阴影参数 | 最适合长期量产的架构 |

## 4. PhotoRoom 四宫格的明确结论

PhotoRoom Templating Mode 最多可以替换 10 个图片层，并允许多个图片层参与同一个 AI Background 的构建。

但是当前官方文档只展示了：

- 一个模板画布；
- 多个可替换图片层；
- 一个画布级 AI 背景；
- 每个图片层是否参与该 AI 背景。

文档没有提供每个图片层独立设置 `background.prompt` 的参数，也没有承诺四个象限分别生成四种背景。

因此：

- “四个主体放在同一画布，生成一个统一背景”可以测试为一次调用。
- “四个格子分别生成四种不同背景，而且互不影响”目前不能按官方能力承诺。
- 想证明成本能降到四分之一，仍需要一次真实 API 调用验证，不能只根据模板层数量推断。

## 5. 更有希望的四宫格降本方案

优先测试 GPT Image 2 的背景专用四宫格：

1. 使用固定 2x2 画布和白色分隔线。
2. 每格只放主体轮廓、脚底位置和服装风格摘要，不把真实人物交给模型重画。
3. 一个提示词中分别描述左上、右上、左下、右下的背景。
4. 一次生成完整背景四宫格。
5. 本地切成四格。
6. 分别覆盖四张原始 Cutout RGBA。
7. 每格单独生成接触阴影和环境色。

这一方案在计费上是一张输出图，但每格有效分辨率会下降，因此应同时保留单图生成作为质量上限。

## 6. 当前价格口径

截至 2026-07-17：

- PhotoRoom Image Editing API 官方价格为每次调用 `0.10 美元`，同一次调用组合多个编辑能力不会加价。
- GPT Image 2 的 1024x1024 输出价格约为：低质量 `0.006 美元`、中质量 `0.053 美元`、高质量 `0.211 美元`。
- GPT Image 2 编辑请求还需要计算文字输入和高保真图片输入 token，因此最终成本会高于纯输出价格。
- 四宫格如果只生成一张背景画布，账面上是一张输出；但若四格中只有部分结果可用，真实单张可用图成本会升高。

## 7. 下一轮 A/B 测试

代表性单图：

`w1_full_resolution/rgba/single_04010758_w1_rgba.png`

代表性四宫格：

`w1_full_resolution/rgba/grid_02_gap_4_w1_rgba.png`

建议一次对比以下四组：

1. `P1`：PhotoRoom Studio，单图直接生成 AI Background，使用其自带场景阴影。
2. `O1`：GPT Image 2，单图背景专用生成，本地覆盖原始 RGBA，再生成本地接触阴影。
3. `O4`：GPT Image 2，一次生成四种背景的 2x2 背景图，本地切分和覆盖主体。
4. `P4`：PhotoRoom 四宫格单次调用，仅作为探索性验证，观察它生成统一场景还是能理解四个独立区域。

Bria `high_control` 可在上述四组完成后作为第五组加入。

## 8. 验收指标

- 主体保护：不透明主体 RGB 改动像素必须为 0。
- 边缘质量：黑色、灰色和彩色背景下不能出现明显白边或色边。
- 阴影质量：脚底接触点准确，方向、软硬和背景光源一致。
- 风格适配：背景色温、材质、镜头高度和服装风格协调。
- 四格隔离：每格背景不同，不能串景、跨格延伸或污染相邻格。
- 成本：记录每张最终可用图的真实 API 成本，而不是只记录请求次数。
- 可用率：同一方案至少生成 4 次，统计无需人工返工的比例。

## 9. 当前推荐

短期先用 PhotoRoom 做单图效果上限基准，同时用 GPT Image 2 验证背景专用四宫格是否真的能把成本压到约四分之一。

长期不要绑定单一背景模型。建议采用“场景检索与规划 + 背景生成 + 原始 RGBA 本地合成 + 阴影重建 + 自动质检”的组合架构。

## 10. 官方资料

- PhotoRoom AI Backgrounds: https://docs.photoroom.com/image-editing-api-plus-plan/ai-backgrounds
- PhotoRoom AI Shadows: https://docs.photoroom.com/image-editing-api-plus-plan/ai-shadows
- PhotoRoom Templating Mode: https://docs.photoroom.com/image-editing-api-plus-plan/preview-templating-mode
- PhotoRoom Pricing: https://docs.photoroom.com/image-editing-api-plus-plan/pricing
- OpenAI Image Generation: https://developers.openai.com/api/docs/guides/image-generation
- Bria Lifestyle Product Shot: https://docs.bria.ai/product-shot-editing/product-endpoints/product-lifestyle-shot-by-text
- Claid AI Background Object Placement: https://docs.claid.ai/ai-background-api/ai-background-options/object
