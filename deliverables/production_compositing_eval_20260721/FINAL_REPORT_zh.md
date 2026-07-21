# Cutout 1.1 与生产级背景合成评估

日期：2026-07-21

## 一句话结论

当前系统已经具备可用的绿幕后处理、真实鞋底接触定位、三层阴影、光学匹配和四宫格自动 QA；但白衣白幕抠图仍未达到生产标准，当前 newapi 通道的单次四宫格背景分辨率也不够。现阶段最稳的生产路线是“四格一次 Cutout + 四张独立背景 + 本地覆盖原始 RGBA 主体”。PhotoRoom 真实 API 对照已经具备严格保真请求策略和自动验收契约，但仍缺 API Key。

## 1. Cutout 1.1 当前能力

### 已达到

- 绿幕四格过渡带残绿均值从 `39.608` 降到 `5.093`。
- 去绿后 Alpha 面积平均保留约 `99.88%`。
- 绿幕边缘处理不依赖重新生成主体，主体高 Alpha 核心基本不变。
- 能处理完整四宫格、有空位、白边间隙和无间隙排列。
- 四宫格分隔带残留 Alpha 可以自动清除。

### 尚未达到

- 发丝、手指缝、半透明衣物中已经混入主体 RGB 的绿幕反光，无法只靠 Alpha 完整恢复。
- 白衣对白幕属于低对比信息丢失。当前四格白边指标从 `0.724567` 降到 `0.456579`，仍然明显。
- 白幕结果中三个人像格仍被 QA 标记 `edge_white_fringe`，只有鞋履格通过。

### 是否因为 1.1 没有形成有效绿幕训练

是，这是根因之一，但准确说法不是“完全没见过绿色背景”，而是“没有形成有意义的显式绿幕训练或增强”。本地模型包和训练集审计给出了直接证据：

- Cutout 1.1 是 BiRefNet HR-matting 加一个单通道 Alpha refiner。
- 训练 manifest 为 `cutout_1_1_1349_pairs.csv`，其中 `1342` 张进入训练池，实际切分为 `1214` 张训练、`128` 张验证。
- 训练运行 `80` 轮，输入尺寸 `1024`，并从 Cutout 1.0 的 `refiner_v2_best.pt` 初始化。
- 对 `1342` 张训练原图的审计只发现 `3` 个严格绿幕候选和 `4` 个中等候选，属于少量偶发样本，不足以形成 chroma-key 能力。
- 训练配置没有显式绿幕数据集、绿幕合成或 chroma-key 增强。
- refiner 只预测 Alpha，不预测干净的前景 RGB，因此无法学习“去掉已经拍进皮肤、头发和衣服里的绿色光”。

这意味着 1.1 更像“蒙版修正器”，不是完整的前景颜色恢复模型。

## 2. 落地、阴影和光学融合

### 鞋底接触定位

- 全身图检测到 1 个主要接触区。
- 腿部图检测到 2 个接触区。
- 鞋履特写检测到 1 个主要接触区。
- 阴影测试中主体前景最大像素变化为 `0`。

### 三层阴影

系统当前按以下顺序合成：

1. 投影：较宽、方向性较弱的地面投影。
2. 环境遮蔽：贴近主体底部的柔暗区域。
3. 接触阴影：沿真实鞋底接触曲线生成最紧的暗边。

这比一个统一椭圆阴影更自然，也能适配单脚落地、双脚落地和鞋履特写。

### 光学匹配

当前会匹配：

- Lab 色温偏移。
- 局部亮度差。
- 背景清晰度和主体景深关系。
- 背景颗粒和主体噪声。
- 半透明边缘的局部环境光包裹。

不透明主体核心最大变化控制在 `4/255` 以内；最终严格保真流程仍建议在所有融合完成后重新覆盖原始 RGBA。

## 3. Image 2 背景实测

三条路线使用同一张 Cutout 四宫格、同一套本地合成和同一套 QA。

| 路线 | 总模型调用 | 背景调用 | 每格放大倍数 | 四格状态 | 结论 |
|---|---:|---:|---|---|---|
| 四张独立 Image 2 背景 | 5 | 4 | `2.67x-2.73x` | review / review / review / pass | 当前唯一候选 |
| 一次默认四宫格背景 | 2 | 1 | `6.61x-6.76x` | 全 fail | 不可生产 |
| 一次请求 HD 四宫格 | 2 | 1 | `5.35x-5.48x` | 全 fail | 通道降级，不可生产 |

### 独立四背景

- 四种镜头模板基本匹配。
- 鞋履格通过。
- 三个人像格主要问题是白衣白幕边缘。
- 两格背景仍偏软，清晰度比例不足。

### 单次四宫格

一次调用可以让四格拥有不同场景和不同镜头方向，说明“一个提示词控制四个背景”的思路成立。

失败原因不是构图，而是当前通道输出像素不足：

- 默认结果总图约 `1254x1254`，单格约 `620x620`。
- 请求 `2048x3072` 后，实际只返回 `1024x1536`，单格约 `512x765`。
- 合成到约 `2700x4100` 的目标格时，需要放大 `5.35x-6.76x`。
- 四格背景清晰度比例仅 `0.018-0.077`，锐化和颗粒补偿无法恢复已经不存在的纹理。

OpenAI 官方 `gpt-image-2` 支持自定义尺寸，最长边不超过 `3840px`、总像素不超过 `8,294,400`。因此当前瓶颈是 newapi 通道没有按请求尺寸返回，不是模型官方规格本身。

OpenAI 官方同时说明，`gpt-image-2` 会以高保真方式处理所有输入图，但仍可能在精确构图和结构化布局上出现偏差。高保真输入不等于像素级不变。结合本轮实测，Image 2 更适合生成“没有主体的独立背景”，最终主体仍由本地 RGBA 合成和 QA 保护，而不是让模型直接重绘完整成片。

### 成本判断

“一次四宫格调用”不等于“四分之一成本”。GPT Image 2 的成本取决于请求尺寸、质量和图像 token。若一次四宫格必须使用接近四张独立图总像素量的 4K 画布，费用未必按调用次数线性下降。

推荐先测试官方直连 `2160x3840`：

- 切成四格后每格约 `1080x1920`。
- 像素量接近当前独立背景。
- 可以判断一次 4K 调用是否有真实成本优势。

## 4. PhotoRoom 真实 API

### 当前状态

- `PHOTOROOM_API_KEY` 未配置。
- 没有使用 Mock，也没有伪造对照结果。
- 阻塞证据：`13_photoroom_real_api/blocked.json`。
- 专用脚本：`scripts/run_photoroom_grid_comparison.py`。
- 脚本默认使用 PhotoRoom 当前推荐的高真实感背景模型 `background-studio-beta-2025-03-17`，也可通过 `--background-model` 覆盖。
- RGBA 输入由客户端自动请求 `keepExistingAlphaChannel=auto`。
- 严格保真基准不请求 `lighting.mode`，因为 PhotoRoom 官方明确说明 AI Relight 会改变主体颜色。
- 严格保真基准不额外请求 `shadow.mode`，因为 AI Background 已经生成场景内阴影，避免双重阴影。

脚本拿到 Key 后会真实执行：

- 四格独立调用：4 次。
- 整张四宫格调用：1 次。
- 合计：5 次。
- 每个结果同时保留 PhotoRoom 原始输出和重新覆盖原始 RGBA 的严格保真输出。
- 原始输出和严格保真输出分别执行自动 QA。
- `manifest.json` 会记录尺寸、主体核心变化、背景替换比例、绿边、白边、接触点、接触阴影和前后景清晰度比例。
- `qa_summary` 会自动比较“四格独立调用”和“整张四宫格调用”，给出推荐路线。

同一验收器已在现有四个 Image 2 成片上完成现实校准：

- 四格状态恢复为 `review / review / review / pass`。
- 三个人像格均继承 Cutout 的 `edge_white_fringe`，不会再被误判为通过。
- 四格接触阴影对比值为 `8 / 12 / 14 / 13`。
- 不透明主体核心最大变化为 `3 / 3 / 4 / 4`。

### PhotoRoom 是否支持四格分别生成背景

不能把它当作官方支持能力。

PhotoRoom 官方批处理 FAQ 明确说明 API 每次只处理一张图，并建议批量场景并行发多次请求。其定位、缩放和 AI 背景文档围绕一张输入图的主主体设计，没有承诺把一张四宫格识别为四个独立任务，再给每格生成不同背景。

因此：

- 可以做探索性实验。
- 不能按“四分之一成本”写进生产预算。
- 正式成本模型仍应按四张独立调用计算，除非真实测试和书面 API 契约证明相反。

按 PhotoRoom 当前官方价格，Image Editing API 为 `$0.10/次`。四格独立调用的背景成本是 `$0.40`，整张四宫格是 `$0.10`，但后者目前没有“四主体分别理解和分别生成”的官方能力保证，不能只看调用价格。

PhotoRoom 还提供 beta `despill=true` 选项，专门处理绿幕颜色污染。拿到 Key 后应把它加入 Cutout 的对照矩阵：同一张绿幕原图分别比较“Cutout 1.1 + 本地恢复”和“PhotoRoom 去背 + despill”，但不能在真实调用前预设胜负。

## 5. 四宫格生产流程

当前自动流程：

1. 整张四宫格调用一次 Cutout。
2. 自动识别中线和白色间隙。
3. 清除分隔带 Alpha 污染。
4. 识别空位并保留格序。
5. 为每格执行背景分辨率预检。
6. 根据鞋底接触点生成三层阴影。
7. 匹配景深、色温、亮度和颗粒。
8. 检查主体核心变化、接触点、绿边、白边、背景清晰度和放大倍数。
9. 重新拼回四宫格并输出 JSON 报告。

新增分辨率门禁：

- 放大不超过 `3x`：通过预检。
- `3x-4x`：进入人工复核。
- 超过 `4x`：直接标记背景分辨率不足。

## 6. 外部工具与模型建议

### 背景合成

1. **PhotoRoom**
   - 最适合先做真实商业基准。
   - 背景测试优先使用 `background-studio-beta-2025-03-17`。
   - 严格保真路线使用现有 Alpha + AI Background，不叠加会改变主体的 AI Relight，也不叠加第二层 AI Shadow。
   - beta `despill=true` 可以作为绿幕去色污染的直接对照。
   - 最新 AI Shadows `2026-04-15` 支持方向、强度、柔化和扩散控制，适合“静态背景或检索背景 + 单独加阴影”的路线，不建议与 AI Background 重复叠加。
   - 适合人物和商品，但必须按单图调用做成本测算。

2. **Adobe Firefly Object Composite**
   - 当前官方提供三条不同契约：Generate Object Composite、Precise Composite、Adaptive Composite。
   - `Precise Composite` 的目标就是在现有背景中保持主体像素级保真，最贴近本项目“主体绝对不变”的硬要求。
   - `Adaptive Composite` 会调整或重生成主体来追求融合感，不适合作为严格保真主线，但可作为自然度上限对照。
   - 推荐把“Image 2 生成独立背景 + Adobe Precise Composite”列为 PhotoRoom 之后的第二优先真实测试。
   - 官方示例仍更偏独立商品，完整人物和白衣边缘需要单独验证。

3. **Bria Product Shot**
   - 适合鞋、包和独立商品。
   - 支持商品摆放、背景生成和原始阴影相关能力。
   - 不应直接假设适合完整人物上身图。

4. **Claid**
   - 适合单商品背景生成与 upscale。
   - 可作为鞋履和包类的补充，不是当前人物主线的第一选择。

### 抠图模型

1. **BiRefNet**
   - 当前 Cutout 的基础方向是合理的。
   - 官方仓库采用 MIT License。
   - 下一步价值来自领域训练，而不是简单换另一个通用模型。

2. **BRIA RMBG 系列**
   - 可以做效果对照。
   - 商业使用前必须逐项检查模型权重许可，不建议直接替换上线。

3. **FBA Matting**
   - 适合作为“Alpha + 前景 RGB 恢复”的技术基准，比纯 Alpha refiner 更接近 Cutout 1.2 的目标。
   - 依赖 trimap，且生产使用前需要再次核对代码、权重和数据许可。

4. **BackgroundMattingV2**
   - 适合验证前景 RGB 恢复与半透明边缘质量。
   - 更依赖干净背景或相近背景条件，不适合作为当前任意棚拍图的直接替代品。

## 7. 下一版建议

### Cutout 1.2

不要只训练 Alpha。改为至少两个输出：

- Alpha matte。
- 去污染后的 foreground RGB 或 edge RGB residual。

训练数据建议：

- 真实绿幕。
- 真实白幕，重点覆盖白衣、浅色鞋、透明材质。
- 使用已知干净前景合成随机绿幕、白幕和不同强度环境反光。
- 加入头发、手指缝、纱质衣物、网面鞋和反光材质 hard cases。

### 背景系统

采用“模板检索 + 受控生成”，不要每次从空白提示词开始：

1. 视觉模型输出主体轮廓、脚底点、相机模板、光向和留白。
2. 从真实摄影背景库检索匹配构图。
3. Image 2 只修改材质、颜色、局部道具和光线。
4. 本地重新覆盖原始 RGBA。
5. 使用场景历史避免连续生成相似灰墙、窗影和空架。

建议实际落成三条可对照的生产路线：

1. **当前主线**：Image 2 独立背景 + 本地三层阴影 + 本地 RGBA 覆盖。
2. **商业基准**：PhotoRoom Studio AI Background + 现有 Alpha + 自动 QA。
3. **高保真替代**：Image 2 或真实背景库 + Adobe Precise Composite + 本地 RGBA 最终覆盖。

## 8. 当前验收状态

### Pass

- 绿幕去绿后处理。
- 鞋底接触点定位。
- 接触阴影、投影、环境遮蔽三层系统。
- 主体核心保护。
- 四宫格拆分、空位、间隙和重组。
- 四宫格背景分辨率自动拦截。
- 鞋履格 Image 2 背景合成。
- PhotoRoom raw/protected 双输出自动 QA 契约。

### Review

- 白衣白幕人物抠图。
- 三个人像格独立 Image 2 背景。
- 背景清晰度匹配阈值。

### Fail

- 当前 newapi 通道的一次四宫格生产背景。

### Blocked

- PhotoRoom 真实 API 对照，原因是缺少 `PHOTOROOM_API_KEY`。

## 9. 证据和官方资料

本地产物：

- `01_edge_restore/metrics.json`
- `02_grounding/metrics.json`
- `03_optical_match/metrics.json`
- `08_four_grid_production_v3/cells/summary.json`
- `10_four_grid_single_background_call/summary.json`
- `11_four_grid_single_background_requested_hd/summary.json`
- `12_route_comparison/comparison_three_background_routes.jpg`
- `12_route_comparison/route_comparison.json`
- `13_photoroom_real_api/blocked.json`

官方资料：

- [OpenAI Image generation](https://developers.openai.com/api/docs/guides/image-generation)
- [OpenAI GPT Image prompting guide](https://developers.openai.com/cookbook/examples/multimodal/image-gen-models-prompting-guide)
- [PhotoRoom AI Backgrounds](https://docs.photoroom.com/image-editing-api-plus-plan/ai-backgrounds)
- [PhotoRoom AI Shadows](https://docs.photoroom.com/image-editing-api-plus-plan/ai-shadows)
- [PhotoRoom Quickstart and product fidelity](https://docs.photoroom.com/image-editing-api-plus-plan/quickstart-guide)
- [PhotoRoom Green screen despill](https://docs.photoroom.com/remove-background-api-basic-plan/green-screen-despill)
- [PhotoRoom Positioning and sizing](https://docs.photoroom.com/image-editing-api-plus-plan/product-tools/positioning-and-sizing)
- [PhotoRoom Batch processing FAQ](https://docs.photoroom.com/faq/batch-processing)
- [PhotoRoom Pricing](https://docs.photoroom.com/image-editing-api-plus-plan/pricing)
- [Adobe Firefly Object Composite](https://developer.adobe.com/firefly-services/docs/firefly-api/guides/how-tos/object-composite/)
- [Bria Product Shot](https://docs.bria.ai/image-editing-api/generative-ai/product-shot)
- [Claid Generate Background](https://docs.claid.ai/image-editing-api/image-operations/generative-ai/generate-background)
- [BiRefNet](https://github.com/zhengpeng7/BiRefNet)
- [FBA Matting](https://github.com/MarcoForte/FBA_Matting)
- [BackgroundMattingV2](https://github.com/PeterL1n/BackgroundMattingV2)

调研工具状态：

- AnySearch：本轮先出现 `Connection Error: Unable to reach the API endpoint.`，随后单条和一轮批量查询成功返回 PhotoRoom Studio、PhotoRoom 2026 更新和 Adobe Object Composite 官方资料，当前属于间歇性可用。
- Agent Reach：本机安装损坏，`ModuleNotFoundError: No module named 'agent_reach'`。
- Agent Reach 的 `mcporter` Exa 备用路径也因无法加载工具元数据而失败。
- 外部结论因此以各厂商官方文档为主。
