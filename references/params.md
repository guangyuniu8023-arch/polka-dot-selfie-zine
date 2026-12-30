# 参数与配置说明 · polka-dot-selfie-zine

## 1. JSON 输入字段（`--config-json`）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `photos` | `string[]` | 是 | 无 | 工作区相对路径数组，支持 `1..N` 张照片（兼容 `photo` / `source` 单图字段）；不足 9 张时自动循环并变换取景焦点与微缩放填充 9 页画册。 |
| `text` | `string[]` | 否 | 7 组默认杂志短词 | 最多 7 组可定制文案（兼容 `texts`），依次映射至第 4 页 `[0,1]`、第 7 页 `[2,3]`、第 8 页 `[4,5]` 与第 9 页 `[6]`，自动执行背景明度对比保护。 |
| `duration` | `number` | 否 | `18.0` | 可选成片总时长（秒，范围 `4.5~36.0`），如设为 `9.0` 对应 9 秒快节奏翻页版；未设置时默认 18.0 秒（540 帧）。 |
| `speed` | `number` | 否 | `1.0` | 可选节奏倍率（范围 `0.5~3.0`，未传 `duration` 时生效），如 `2.0` 对应 9.0 秒双倍速版。 |
| `palette` | `object` | 否 | 杂志原色组 | 可选覆写 `navy`（`#111d3c`）、`pink`（`#ff2b85`）、`sky`（`#4ec3f7`）、`cream`（`#f7f5f0`）、`cobalt`（`#10378a`）。 |
| `focus` | `[number, number][]` | 否 | 自动聚焦 | 可选各页取景焦点 `[fx, fy]`（`0.0~1.0`）。 |
| `audio_mode` | `string` | 否 | `"reference"` | 音频策略：`"reference"` 优先使用 `bgm_path` 或随包 `assets/reference.m4a`，无配乐时输出干净无声 MP4（`-an`）；设为 `"mute"` 强制无声。 |
| `bgm_path` | `string` | 否 | `null` | 可选本地音频相对路径（兼容 `bgm`）。 |

## 2. 九页画册版式与 7 组文案映射

| 页码 | 视觉版式 | 文案槽位 |
| :--- | :--- | :--- |
| 第 1 页 | 全幅主图 + 颊侧天蓝光泽小珠串 | 无 |
| 第 2 页 | 黑边横幅画框 + 透白等宽杂志字符阵列（自动避让画面中心） | 无 |
| 第 3 页 | 全幅主图 + 边缘墨蓝大波点与光泽珠点 | 无 |
| 第 4 页 | 黑边画框 + 纵向拉长荧光粉超大展示字 + 右下角等宽微标 | `text[0]`（主展示词）、`text[1]`（角标） |
| 第 5 页 | 黑边分栏卡：左侧奶白纸墨蓝波点 + 右侧竖幅照片 | 无 |
| 第 6 页 | 黑边画框 + 3× 超采样天蓝几何 `ok` 图形徽章 | 无 |
| 第 7 页 | 全幅主图 + 纵向拉长荧光粉标题 + 墨蓝圆角微标胶囊 | `text[2]`（主标题）、`text[3]`（胶囊词） |
| 第 8 页 | 奶白纸画框 + 墨蓝角标波点 + 等宽字体双行杂志文案 | `text[4]`（主等宽行）、`text[5]`（副行） |
| 第 9 页 | 全幅封底 + 左上角窄粗深蓝叠行大标题（暗图自动切亮白保可读） | `text[6]`（封底标题） |

## 3. 输出规范与 stdout 状态机

- **成品视频**：`<out>/outputs/final.mp4`（`736×984`，30fps，默认 540 帧 / 18.0 秒，每页末 12 帧五次平滑横滑，H.264 `yuv420p`，`+faststart`）。
- **内部质检图**：`<out>/work/qa_keyframes.png`（3×3 九页完整关键帧联系表，仅限内部查看，严禁发布）。
- **stdout JSON**：成功返回 `status: "success"`、`artifact.relative_path`、`qa.keyframes_relative_path`、`checks.glyph_coverage`、`checks.external_network_urls: 0`、`visual_review: "not_performed"`；失败返回 `status: "failed"` 及 `error.{code, message, remedy, details}`。

## 4. 随包字体与离线许可

- `assets/fonts/Oswald-Bold.ttf`（SIL OFL 1.1，窄高拉长标题与封底大字）
- `assets/fonts/JetBrainsMono-Bold.ttf`（SIL OFL 1.1，第 2/4/7/8 页等宽杂志体）
- `assets/fonts/NotoSansSC-Bold.ttf`（SIL OFL 1.1，中文粗体字库）
- `assets/fonts/OFL.txt`（SIL Open Font License 1.1 许可全文）
