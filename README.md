# 跨语言金句拼图 Skill

把任意语言的视频取帧、配上**翻译后的字幕**，拼成社交平台 3:4 长图。

适用于外挂字幕或没有字幕的视频——也就是 [`native-subtitle-quote-image`](https://github.com/chengyi-ai/native-subtitle-quote-image) 明确不做的那一半：它保留画面里已经烧录好的原生字幕、不翻译不重绘；这个把字幕当数据取出来，交给 Agent 翻成任意语言，再重新绘制到画面上。

两者互补，按素材选：

| 素材 | 用哪个 |
|---|---|
| 字幕已烧录在画面里，语言就是目标语言 | `native-subtitle-quote-image` |
| 字幕是外挂轨（YouTube CC 等），或需要换语言 | **本项目** |

## 它解决什么

外语访谈里最值钱的往往是几句话，但：

- YouTube 的字幕是外挂 CC，不在画面里，截图截不到；
- 就算截到了也是外语，发中文平台没人看；
- 手动翻译 + 找帧 + 排版，一张图要磨很久。

这套流程把机械的部分（下载、解析、去滚动、取帧、排版）全部自动化，**只把"挑哪句、怎么翻、加一句什么"留给人**。

## 设计上的一个立场

模板里每张图的**最后一格留给使用者自己的判断**，不是译文。

只做翻译搬运的内容没有护城河——同一个视频谁都能翻。真正抄不走的是"这句话放到我的场景里意味着什么"。工具帮你省掉机械劳动，不替你产出判断。

## 安装

```bash
git clone <REPO_URL>
cp -R <REPO>/skills/video-quote-image-i18n ~/.claude/skills/     # Claude Code
# 或 ~/.agents/skills/ （Codex 等其他 Agent，以目标 Agent 说明为准）
```

## 依赖

- Python 3.10+
- Pillow
- FFmpeg（或提供 ffmpeg 的 `imageio-ffmpeg`）
- yt-dlp（仅 `fetch` 子命令需要）

```bash
python3 -m pip install -r skills/video-quote-image-i18n/requirements.txt
```

> yt-dlp 请保持较新版本。YouTube 变动频繁，旧版本常见 `HTTP Error 403: Forbidden`，升级即可解决。

## 用法

### 1. 取素材

```bash
python3 skills/video-quote-image-i18n/scripts/quote_frame.py fetch \
  "https://www.youtube.com/watch?v=VIDEO_ID" --out-dir work/
```

产出 `work/source.*`（视频）、`work/source.en.vtt`（字幕）、`work/segments.json`（已去滚动的时间轴文本）。

本地已有视频和字幕时：

```bash
python3 .../quote_frame.py segments local.vtt --out work/segments.json
```

### 2. 挑句、翻译、写 manifest

读 `segments.json`，挑出能独立成立的判断，翻成目标语言，**最后一句写你自己的落地判断**：

```json
{
  "lang": "zh-CN",
  "images": [
    {
      "title": "不是你讲了什么是你容忍了什么",
      "frames": [
        { "time": 148, "text": "不是你天天讲什么，是你容忍了什么" },
        { "time": 157, "text": "你想要一支拼防守、每个球都去抢的队" },
        { "time": 168, "text": "但主力每场砍 30 分，防守端你就让他过去了" },
        { "time": 178, "text": "那就是你在容忍" },
        { "time": 190, "text": "对照你上周那堂课：嘴上强调的和实际放过的，是同一件事吗" }
      ]
    }
  ]
}
```

同一张图内 `time` 必须严格递增。兼容 `"times": [...]` 旧写法（此时不绘制文字）。

### 3. 试排与渲染

```bash
# 单帧试排，确认字体和可读性
python3 .../quote_frame.py probe work/source.webm -t 60 --text "试排一句" --out probe.jpg

# 渲染整套
python3 .../quote_frame.py render work/source.webm \
  --manifest work/manifest.json --out-dir work/out
```

产出逐张 3:4 JPG、`manifest.json` 副本和 `final_contact_sheet.jpg` 总览图。

### 输出长什么样

单张 1440×1920，纵向切成 5 块：

```
┌───────────────────────────┐
│                           │
│   主画面（占高 42%）        │  ← 第 1 个时间点，底部可选一句钩子
│         钩子文案            │
├───────────────────────────┤
│   画面 + 译文第一句          │  ← 第 2 个时间点
├───────────────────────────┤
│   画面 + 译文第二句          │  ← 第 3 个时间点
├───────────────────────────┤
│   画面 + 译文第三句          │  ← 第 4 个时间点
├───────────────────────────┤
│   画面 + 你自己的落地判断     │  ← 第 5 个时间点，这一格是重点
└───────────────────────────┘
```

每格底部渐变压暗、文字描边，保证任何画面上都可读。

## 常用参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--aspect` | `3:4` | 输出比例 |
| `--width` | `1440` | 输出宽度 |
| `--hero-fraction` | `0.42` | 主画面占整图高度的比例（0.25–0.75） |
| `--hero-text` | `auto` | 主画面是否绘制文字，`none` 为不绘制 |
| `--font` | 自动 | 指定字体文件；字体必须支持目标语言字符集 |
| `--sub-langs` | `en,en-US` | `fetch` 拉取的字幕语言。**不要在这里要翻译轨** |

## 实现说明

- **取帧**采用「先快速跳转到前 3 秒，再精确解码」的两段式 seek，避免长 GOP 视频错帧。此逻辑与 3:4 拼版布局派生自上游项目。
- **去滚动**：YouTube 自动字幕是滚动式的，每条都重复上一条的尾部。解析时按**词**比对相邻两条的重叠前缀并剔除，避免在单词中间误切。
- **文字绘制**：底部渐变压暗 + 描边，字号自适应收缩；中文逐字断行，含空格的语言优先在靠后的空格处断行。

## 权利边界

- 输入视频与生成画面的权利由使用者自行确认。
- 本工具会在他人画面上叠加新文字并再发布，比单纯引用更进一步，请自行判断合规性。
- 建议在成品或文案中保留可追溯的出处（作者、平台、链接）。
- 本仓库不附带成品示例图片，因为示例必然包含第三方视频画面。请用自己有权处理的素材跑一遍 `probe` 查看效果。

## 致谢与许可

取帧与 3:4 拼版逻辑派生自 [chengyi-ai/native-subtitle-quote-image](https://github.com/chengyi-ai/native-subtitle-quote-image)（MIT，Copyright (c) 2026 程意）。感谢原作者把这套视觉样式做出来并开源。

本项目同样以 MIT 发布，详见 [LICENSE](LICENSE)（保留上游版权声明）；派生范围的逐项说明见 [NOTICE](NOTICE)。
