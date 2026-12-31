# 参数与配置说明 · polka-dot-selfie-zine

## 1. JSON 输入字段（`--config-json`）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `photos` | `string[]` | 是 | 无 | 工作区相对路径数组，**支持任意 `1..N` 条照片与/或视频片段混传**（兼容别名 `media` / `items` / `clips` / `photo` / `source`）；6 套标志性杂志版式按页号 `idx % 6` 自动循环，推荐 6～9 条素材体验全套版式。 |
| `text` | `string[] \| object` | 否 | 5 组中性默认英文词 | 5 组可定制文案槽位（默认纯英文，仅用户明确要求时支持中文兜底，兼容 `texts` / `captions`）：数组顺序 `[matrix, pink_word, split_caption, cover_title, cover_sub]`；超过 5 条时供后续循环页轮用；也可传对象形式。 |
| `archetypes` | `number[]` | 否 | `[0,1,2,3,4,5,...]` | 可选手动指定每页使用的版式编号（`0..5`）。 |
| `duration` | `number` | 否 | `2.0 * N` 秒 | 可选成片总时长（秒，范围 `2.0~120.0`），单条素材默认 `3.0` 秒。 |
| `speed` | `number` | 否 | `1.0` | 可选翻页倍率（范围 `0.5~3.0`，未传 `duration` 时生效）。 |
| `palette` | `object` | 否 | 原版杂志配色 | 可选覆写 `navy`（`#121d42`）、`pink`（`#ff2a85`）、`sky`（`#4bc3ff`）、`pearl`（`#4dd2ff`）、`royal`（`#142a8c`）。 |
| `focus` | `[number, number][]` | 否 | 自动聚焦 | 可选各页取景焦点 `[fx, fy]`（`0.0~1.0`）。 |
| `audio_mode` | `string` | 否 | `"reference"` | 音频策略：`"reference"` 优先使用 `bgm_path` 或随包 `assets/reference.m4a`，无配乐时输出干净无声 MP4（`-an`）；`"mute"` 强制无声。 |
| `bgm_path` | `string` | 否 | `null` | 可选本地音频相对路径（兼容 `bgm`）。 |

## 2. 六套标志性杂志版式与文案槽位映射

| 编号 | 视觉版式（严格还原原片 6 款海报） | 文案槽位 |
| :--- | :--- | :--- |
| `0` | **全幅光泽珠串人像**：无黑边全幅 `736×984`，两条纤细弧形天蓝 3D 光泽珠串沿颊侧/锁骨垂落（支持可选人脸检测自动锚定） | 无 |
| `1` | **黑边透白微字矩阵**：上下各 `170px` 黑边 + 中间 `736×644` 画窗，全窗舒朗细等宽透白大写字母阵列 + 下三分之一处一条细白横线 | `text[0]`（`matrix`） |
| `2` | **黑边超高荧光粉展示词**：上下各 `152px` 黑边 + 中间 `736×680` 画窗，一枚约 `2.35×` 纵向拉长荧光粉窄粗词居左微偏叠图，无多余角标 | `text[1]`（`pink_word`） |
| `3` | **黑边超大天蓝几何 `ok`**：上下各 `152px` 黑边 + 中间 `736×680` 画窗，4× 超采样纯几何矢量天蓝小写 `ok` 居中偏下醒目叠图 | 无 |
| `4` | **黑边白栏深蓝波点分栏**：上下各 `192px` 黑边 + 中间 `736×600` 画窗，左 33% 纯白栏 + 右 67% 画面，8 枚深墨蓝大波点跨过分栏线 + 白栏居中单行细等宽微注 | `text[2]`（`split_caption`） |
| `5` | **全幅皇家蓝封面终章**：无黑边全幅 `736×984`，左上三行紧排超窄粗深皇家蓝大字（左上暗部亮度 `< 85` 自动切亮霜白保可读）+ 右上极细等宽小注 | `text[3]`（`cover_title`）、`text[4]`（`cover_sub`） |

## 3. 输出规范与 stdout 状态机

- **成品视频**：`<out>/outputs/final.mp4`（`736×984`，30fps，每页默认 60 帧、末 12 帧五次平滑横滑，H.264 `yuv420p`，`+faststart`）。
- **内部质检图**：`<out>/work/qa_keyframes.png`（2×3 或 3×3 关键帧联系表，仅限内部查看，严禁发布）。
- **stdout JSON**：成功返回 `status: "success"`、`artifact`、`qa.keyframes_relative_path`、`metadata.{input_count, photo_count, video_count, pages, archetypes}`、`checks.{glyph_coverage, external_network_urls: 0}`、`visual_review: "not_performed"`；失败返回 `status: "failed"` 及 `error.{code, message, remedy, details}`。

## 4. 随包字体与离线许可

- `assets/fonts/Oswald-Bold.ttf`（SIL OFL 1.1，荧光粉超高拉长展示词与封面三行窄粗大字）
- `assets/fonts/CourierPrime-Regular.ttf`（SIL OFL 1.1，纤细等宽字符矩阵、白栏单行微注与封面右上细注）
- `assets/fonts/NotoSansSC-Bold.ttf`（SIL OFL 1.1，仅在用户明确指定中文文案时的字形兜底）
- `assets/fonts/OFL.txt`（SIL Open Font License 1.1 许可全文）
