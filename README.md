# ComfyUI-PicRand-Sync

自动将 ComfyUI 跑图时的正向提示词同步写入本地素材图库 [PicRand](https://github.com/SANS41478/Picrand) 对应图片的「描述（`description`）」字段，免去每次出图后手动复制粘贴的麻烦，方便图库检索与 LoRA 训练集打标管理。

![category](https://img.shields.io/badge/ComfyUI-custom--node-blue) ![license](https://img.shields.io/badge/license-MIT-green) ![deps](https://img.shields.io/badge/dependencies-none-brightgreen)

---

## 核心特性

| 特性 | 说明 |
|---|---|
| **零侵入后台自动同步** | 旧工作流无需修改任何节点。只要出图保存在 PicRand 已索引的任意文件夹（含子文件夹或自定义其他盘目录）内，跑图完成后自动写入提示词描述 |
| **动态运行时提示词抓取** | 顺着保存节点 → 采样器 `positive` 分支回溯并抓取运行时实际拼接/清洗后的正向提示词，自动排除负面提示词；兼容 `CLIPTextEncode`、`PCLazyTextEncode`、`TextEncodeQwenImage21`、MOSS / Anima 拼接节点及子图 |
| **离线直写 + 本地 API 双模式** | 默认采用 SQLite WAL 安全直写 `picrand.db`，**PicRand 没打开也能写入**；也支持配对 PicRand 网页采集 8 位连接码，通过官方本地 API 实时推送并热刷新界面 |
| **专用保存节点 & 来源标记节点** | 提供 `Save Image to PicRand`（支持选图库目录、自定义描述、标签、星级评分）与 `PicRand Prompt Source`（旁挂或串联指定精确描述来源） |
| **零额外依赖** | 纯 Python 标准库 + ComfyUI 内置依赖实现，安装即用，且对 `127.0.0.1` 自动绕过系统代理，不影响其他插件网络环境 |

---

## 安装

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/wdmxkxj/ComfyUI-PicRand-Sync
```

也可以通过 **ComfyUI-Manager** 的 `Install via Git URL` 填入上述仓库地址安装与更新。

重启 ComfyUI 后：
- 控制台出现 `[ComfyUI-PicRand-Sync] Execution hooks installed (auto-sync ready).` 即表示后台自动同步已就绪。
- 专用节点位于 **PicRand** 分类下。

---

## 两种使用方式

### 方式一：后台自动同步（推荐，旧工作流免改节点）

1. 在 PicRand 中添加你的 ComfyUI 输出目录（例如 `ComfyUI\output\moss`，或你在 `--output-directory` / `Image Saver` 中自定义的其他盘目录）。
2. 正常在 ComfyUI 中跑图即可。
3. 跑图完成后，插件自动将本次正向提示词写入 `picrand.db` 对应图片的 `description` 字段（不会覆盖已手动编辑过的描述，可在设置中调整）。

> **兼容多种保存节点**：支持原生 `SaveImage`、`SaveImageAdvanced`、`ComfyUI-Image-Saver` 等；即使第三方保存节点输出到其他盘绝对路径、关闭预览（`show_preview=False`）或仅返回 `temp` 预览图，也会自动兜底识别。

### 方式二：使用专用节点（精细控制目录 / 标签 / 评分 / 实时刷新）

#### 1. Save Image to PicRand (保存到 PicRand)

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `images` | `IMAGE` | 必填 | 待保存的图片 |
| `description` | `STRING` | `""` | 写入 PicRand「描述」的文本；**留空**时自动抓取当前工作流的正向提示词 |
| `save_mode` | 下拉 | `Auto (API优先，离线写库)` | `Auto`：已配对且 PicRand 运行时走官方本地 API 秒刷新，否则自动回退为本地落盘 + 直写 `picrand.db`；也支持强制 `Direct DB` 或 `PicRand API` |
| `picrand_folder` | 下拉 | `[ComfyUI Output Subfolder]` | 自动读取 PicRand 已索引的图库目录，也支持 `[Current PicRand Folder]`（PicRand 当前打开目录）与 ComfyUI 输出子目录 |
| `filename_prefix` | `STRING` | `ComfyUI` | 保存文件名前缀 |
| `subfolder` | `STRING` | `""` | 可选子文件夹名 |
| `tags` | `STRING` | `""` | 可选 PicRand 自定义标签，多个标签用逗号分隔（中英文逗号均可） |
| `rating` | `INT` | `0` | 可选星级评分（`0` 不设置，`1–5` 写入 PicRand 评分） |
| `image_format` | 下拉 | `png` | 支持 `png` / `webp` / `jpg` |
| `embed_workflow` | `BOOLEAN` | `True` | PNG 格式下是否嵌入 ComfyUI 工作流元数据 |
| `description_prefix` | `STRING` | `""` | 可选前缀，会拼接在最终描述最前面 |

- **输出**：`saved_paths`（保存路径）、`description`（最终写入的描述文本）。
- 节点自带 **🔄 刷新 PicRand 文件夹 / 状态面板** 按钮，在 PicRand 新增图库文件夹后无需重启 ComfyUI 即可刷新下拉列表。

#### 2. PicRand Prompt Source (指定 PicRand 描述来源)

- **输入**：`text`（`STRING`）
- **输出**：`text`（`STRING`，原样透传）
- **用途**：当工作流存在多路文本、或你不希望自动同步包含模板末尾额外拼接的画风触发词时，用该节点显式指定要写入 PicRand 的文本。
- **两种接法均支持**（已设为 `OUTPUT_NODE = True`）：
  - **直接旁挂**：从目标提示词节点拉一根线接到左侧 `text`，右侧输出留空不接即可。
  - **串联透传**：串在原连线中间，文本原样传给下游节点。

---

## 设置与状态 / 配对面板

- **ComfyUI 设置** → **PicRand Sync**：
  - 开关后台自动同步（默认开启）
  - 自动同步时是否覆盖已有描述（默认关闭）
  - 专用节点是否优先走 PicRand 本地 API（默认开启）
  - 自定义 `picrand.db` 路径（留空自动识别 `%APPDATA%\PicRand\picrand.db`）
- **状态与配对面板**：在 ComfyUI 画布空白处右键 → **PicRand Sync: 状态与配对面板**，可查看数据库连接状态、已识别的图库目录、最近同步记录，以及输入 PicRand 设置 → 网页采集插件 中的 **8 位连接码** 完成配对（不配对也完全不影响直写数据库使用）。

---

## 工作原理与数据安全

- **数据库写入**：针对 PicRand 的 SQLite WAL 数据库采用 `busy_timeout` + 事务重试，严格遵循 PicRand 自身的路径规范化、递归目录/排除路径规则与自定义标签表结构，由 PicRand 原生触发器自动维护文件夹统计和搜索索引版本；仅同步归属于 PicRand 已索引目录的图片，不会产生孤立记录。
- **本地 API 推送**：对接 PicRand 2.x 内置的本地采集服务（`http://127.0.0.1:45831–45835/v1/uploads`），仅限本模块绕过系统代理，不影响任何其他 ComfyUI 插件。
- **隐私保护**：配对令牌与本地设置保存在插件目录下的 `config.json`（已加入 `.gitignore`），不会暴露到前端或仓库中。

---

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
