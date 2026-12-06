# files_rename：按 Excel 内嵌截图自动重命名图片

读取 Excel 里的内嵌截图，在指定文件夹（含子文件夹）中找到每张截图对应的照片，人工核对确认后，按 Excel 里写好的目标文件名批量重命名。

- 用 OpenCV 的 SIFT 特征匹配：截图被缩放、裁剪过也认得出来，每条结果附带 0～100 的置信度。
- 完全在本地运行，不联网，不调用任何在线服务。
- Windows、macOS 通用，自带图形界面。
- **确认之前不会改动任何文件**；每次改名都有记录，可以撤销。

> **视频匹配尚未实现。** 按需求先完成了图片的匹配和重命名；视频文件目前只扫描、计数并提示跳过，扩展所需的接口已经预留（见文末「后续计划」）。

## 功能一览

| 功能 | 状态 |
|---|---|
| 读取 Excel 内嵌截图：普通浮动图片、Excel 365「置于单元格内」、WPS「嵌入单元格」 | ✅ |
| 自动识别目标文件名所在的列，也可以手动指定 | ✅ |
| 递归扫描文件夹中的图片（含子文件夹） | ✅ |
| SIFT 特征匹配，支持缩放、裁剪后的截图 | ✅ |
| 输出置信度；置信度低、多个候选、未找到的记录不会自动勾选 | ✅ |
| 人工核对：截图与文件并排预览、勾选、改名、手动指定文件、切换候选 | ✅ |
| 确认后重命名；保留原扩展名；处理重名 | ✅ |
| 运行日志、改名记录、撤销上一次重命名、导出 CSV | ✅ |
| 打包成单个可执行文件（Windows 的 exe、macOS 的 app），不需要安装 Python | ✅ |
| 视频抽帧匹配 | ⏳ 未实现 |

## 安装

### 环境要求

- Python 3.10 或更高版本，并且**带有 tkinter**（界面依赖）。本项目在 Python 3.12 上开发和测试。
- 不需要显卡，不需要联网。

检查 tkinter 是否可用：运行 `python -m tkinter`，弹出一个空白小窗口即可。

| 系统 | 获取带 tkinter 的 Python |
|---|---|
| Windows | 用 [python.org](https://www.python.org/downloads/windows/) 的安装包，安装时保持勾选 **tcl/tk and IDLE**（默认勾选）。 |
| macOS | 系统自带的 `python3` 不一定带 tkinter（系统版本之间有差异），建议安装独立的 Python，以下三种方式本程序都支持：① [python.org](https://www.python.org/downloads/macos/) 安装包；② Homebrew：`brew install python python-tk`；③ [uv](https://docs.astral.sh/uv/)：`uv python install 3.12`。 |

### 安装步骤

```bash
cd files_rename                  # 进入项目目录
python -m venv .venv             # 建议使用独立环境
source .venv/bin/activate        # Windows 用：.venv\Scripts\activate

pip install -e .                 # 安装程序和依赖
```

运行依赖共四个：`numpy`、`opencv-python`、`openpyxl`、`pillow`。可选扩展：

| 命令 | 作用 |
|---|---|
| `pip install -e ".[heic]"` | 额外安装 `pillow-heif`，用于匹配 iPhone 的 HEIC / HEIF 照片 |
| `pip install -e ".[dev]"` | 额外安装 `pytest`，用于运行测试 |

也可以不安装程序包、只装依赖：`pip install -r requirements.txt`，之后在项目目录里用 `python -m files_rename` 启动。

### 启动

```bash
python -m files_rename     # 在项目目录下运行
files-rename               # 或者：执行过 pip install -e . 之后生成的启动命令
```

两个附加命令：`files-rename --selfcheck` 检查运行环境（依赖、图片解码、图形界面，并走一遍匹配 → 重命名 → 撤销的完整流程）后退出；`files-rename --version` 显示版本号。

## 五分钟试用

没有现成数据也能先看效果。下面的命令生成一份示例：`名单.xlsx`（9 张截图）和 `照片` 文件夹（10 张照片，含一个子文件夹）。

```bash
python tests/scenario.py 示例     # 在项目目录下运行
python -m files_rename
```

在界面里选择 `示例/名单.xlsx` 和 `示例/照片`，点击「开始匹配」。预期结果：

| 序号 | 目标文件名 | 状态 | 说明 |
|---|---|---|---|
| 1 | 张三 | 已匹配 ✓ | 和第 8 条是同一张截图，文件归第 1 条使用 |
| 2 | 李四 | 已匹配 ✓ | 截图是裁剪过的 |
| 3 | （空） | 已匹配 | 缺少目标文件名，双击补填后才能勾选 |
| 4 | 王五 | 已匹配 ✓ | 照片在子文件夹「旅行」里 |
| 5、6 | 赵六、赵六 | 已匹配 ✓ | 目标文件名重复，执行时自动变成 `赵六.jpg` 和 `赵六 (1).jpg` |
| 7 | 孙七 | 置信度低 | 截图对应的照片不在文件夹里 |
| 8 | 周八 | 已匹配 | 和第 1 条对应同一个文件，已自动取消勾选 |
| 9 | 吴九 | 截图无法识别 | 纯色截图，没有特征 |

✓ 表示自动勾选。日志里还会提示：文件夹里有 1 个视频（暂不支持）、`IMG_9999.jpg` 已损坏无法读取。可以放心点「执行重命名」再点「撤销上次重命名」，体验完整流程。

## 使用步骤

### 准备 Excel

程序按「截图所在的那一行」去找目标文件名，所以 Excel 只需要满足一点：**每张截图和它的目标文件名在同一行**。

| | A | B | C |
|---|---|---|---|
| 1 | 序号 | 截图 | 目标文件名 |
| 2 | 1 | （截图） | 张三 |
| 3 | 2 | （截图） | 李四 |

- 截图在哪一列都行。目标文件名也不限于某一列：程序会自动识别（先看表头里有没有「目标文件名」「新文件名」「姓名」之类的字样，再看哪一列的位置和内容最吻合），识别结果显示在「文件名列」下拉框里，不对可以手动改。
- 截图跨多行时，以**左上角**所在的行（单元格内图片就是图片所在的单元格那一行）为准。
- 目标文件名可以带扩展名（`张三.jpg`）也可以不带，最终一律保留原文件的扩展名和大小写。
- 三种插入方式都支持：普通的「插入图片」、Excel 365 的「置于单元格内」、WPS 的「嵌入单元格」。
- 旧版 `.xls` 请先在 Excel 里另存为 `.xlsx`。

### ① 选择文件

选择 Excel 文件和图片文件夹。默认勾选「包含子文件夹」，递归扫描。

「可信置信度 ≥」默认 60：置信度达到它的匹配才算可信、才会自动勾选。文件夹里有很多相近照片（例如连拍）时可以调高；截图很小或压缩严重、很多记录被判为「置信度低」时可以适当调低，但要更仔细地核对预览。

### ② 开始匹配

点击「▶ 开始匹配」。匹配在后台进行，可以随时「取消」。完成后结果表列出每张截图的情况：

| 状态 | 含义 | 默认 |
|---|---|---|
| 已匹配 | 找到文件，各项指标都达标 | 勾选 |
| 置信度低 | 最接近的文件得分不够，多半不是它 | 不勾选 |
| 多个候选 | 有几个文件得分接近，分不出是哪个 | 不勾选 |
| 未找到 | 文件夹里没有任何文件与之相符 | 不勾选 |
| 截图无法识别 | 截图解码失败，或是纯色图等没有特征的图 | 不勾选 |
| 手动指定 | 人工指定了文件 | 勾选 |

结果表的列：✓、序号、单元格（截图在 Excel 中的位置）、目标文件名、状态、置信度、匹配的文件、将重命名为、说明。**黄色底色的行表示「说明」里有需要看一眼的问题**，例如：

- `缺少目标文件名`
- `同一文件也是第 N 条记录的匹配结果，请核对` / `同一文件已由第 N 条记录使用`：一个文件只能改一次名，两条记录对应同一张图时，只保留置信度高的那条
- `目标文件名与第 N 条记录重复`：执行时按「重名时」的策略处理
- `另有内容相似的文件：xxx（99 分），请核对预览`

### ③ 核对并调整

- **对照预览**：点选一行，预览区左边是 Excel 里的截图，右边是匹配到的文件。
- **勾选 / 取消**：点第一列的 ✓，或选中行后按空格。同一个文件只能给一条记录使用，后勾选的生效。
- **改目标文件名**：双击「目标文件名」。
- **匹配错了或没匹配上**：双击「匹配的文件」（或右键 →「手动指定文件…」）选一个文件；「换一个候选」在得分最高的几个候选之间切换；「清除手动指定」恢复自动结果。
- **筛选**：「显示」下拉框可以只看「已勾选」或「需要处理」的记录。
- **批量调整**：「勾选全部可信项」「全部取消」。

### ④ 执行重命名

点击「执行重命名（N）」，确认框会逐条列出「原文件名 → 新文件名」和说明，点「确认执行」才会真正改名。

重命名规则：

- 只改主文件名，扩展名保持原样（包括大小写）：`IMG_0001.JPG` → `张三.JPG`。
- 文件系统不允许的字符（`\ / : * ? " < > |`）替换为 `_`；Windows 保留名称（CON、NUL、COM1 …）前面加 `_`；去掉首尾的点和空格；主文件名超过 200 字节会截短。这些处理都会写在确认框的说明里。
- 重名（目标文件名已被文件夹里别的文件占用，或本次有多条记录同名）按「重名时」的设置处理：「自动加序号」得到 `张三 (1).jpg`（默认），或「跳过该条」。
- 在原文件夹内改名，不移动、不复制文件。

执行后对应的行变成绿色「已改名」。

### 撤销

「撤销上次重命名」把**最近一次**执行改过名的文件改回原名。撤销是安全的：某个文件在改名后又被移动、改名，或者原名已被别的文件占用时，那一个文件会跳过并在结果里说明，其余照常恢复。

## 匹配是怎么判定的

1. **读取截图**：解析 xlsx（本质是 zip + XML），取出全部内嵌图片及其所在的工作表、行号，再读取该行、文件名列的单元格文本作为目标文件名。
2. **提取特征**：截图和文件夹里的每张图片分别缩放到最长边不超过 1600 / 1024 像素，用 SIFT 提取特征点（每张最多 1500 个）。文件夹图片的特征按文件内容缓存到磁盘，第二次匹配同一个文件夹时很快。
3. **召回候选**：用 FLANN 在全部文件特征里检索，统计每张截图的特征点「最近邻落在哪个文件」，得票最多的几个文件进入下一步。
4. **逐对验证**：对每个候选做 Lowe 比率筛选（0.75），再用 RANSAC 拟合单应矩阵（重投影误差 4 像素）剔除误匹配，剩下的点对叫「内点」。
5. **计算置信度（0～100）**：

   `100 × (1 − e^(−内点数 / 20)) × (1 − e^(−覆盖率 / 0.10))`，覆盖率 = 内点数 ÷ 较少一方的特征点数。

   两项相乘：内点很多但只占很小一块（局部相似），或覆盖率挺高但内点很少（截图太小），都拿不到高分。
6. **判定**：同时满足内点 ≥ 10、覆盖率 ≥ 12%、置信度 ≥ 阈值（默认 60）才算「已匹配」；次优候选的内点数达到最优的一半以上，判为「多个候选」。

实际表现（用 7 张真实照片做的实验，仅供参考）：把它们做成 189 张截图——缩放 15%～70%、裁剪 2%～60% 的面积、JPEG 质量 35 / 60 / 80。其中 172 张的最佳候选是正确的文件，153 张各项指标达标、判为「已匹配」；其余 17 张都是极小的裁剪截图，找不到候选。**没有任何一张的候选指向错误的文件。** 判为「已匹配」的置信度中位数约 98，最低约 61；内容无关的照片之间，置信度不超过 2.5。

## 日志、改名记录与缓存

| 内容 | 位置 |
|---|---|
| 运行日志 `app.log` | macOS：`~/Library/Application Support/files_rename/logs/`<br>Windows：`%LOCALAPPDATA%\files_rename\logs\` |
| 改名记录 `renames.jsonl` | 与 `app.log` 同一目录 |
| 特征缓存 | 同级的 `cache/` 目录 |

界面上的「打开日志文件夹」可以直接打开。

`renames.jsonl` 每行一条 JSON 记录（时间、批次号、原路径、新路径、结果），撤销依据它进行，出问题时也可以据此人工核对。缓存目录可以随时删除，只是下次匹配要重新计算特征。

## 支持的格式

**Excel**：`.xlsx`、`.xlsm`。`.xls` 需先另存为 `.xlsx`。

| 图片的嵌入方式 | 说明 |
|---|---|
| 浮动图片（插入 → 图片） | 最常见。支持单锚点、双锚点、绝对定位，以及组合在一起的图片 |
| Excel 365「放置在单元格中」 | 图片作为「富值」存放在单元格里（单元格显示为 `#VALUE!`），程序按富值的关联结构找到图片 |
| WPS「嵌入单元格」 | 单元格公式 `_xlfn.DISPIMG("ID", 1)`，经 `xl/cellimages.xml` 关联图片 |

Excel 里的 EMF / WMF 矢量图无法匹配，会被跳过并提示。

**图片**（文件夹里的照片和 Excel 里的截图）：

| 格式 | 说明 |
|---|---|
| `.jpg` `.jpeg` `.png` `.bmp` `.tif` `.tiff` `.webp` | 直接支持 |
| `.gif` | 取第一帧；OpenCV 版本不支持时自动改用 Pillow |
| `.heic` `.heif` | 需要安装 `[heic]` 扩展 |

不完整的图片文件（拷贝或下载中断、缺少结尾的 JPEG）在看图软件里通常能打开，本程序也会尽量读出能解的部分参与匹配，并在日志里提示「文件不完整」。

**视频**：`.mp4` `.mov` `.m4v` `.avi` `.mkv` `.wmv` `.flv` `.webm` `.3gp` `.mts` `.m2ts` 目前只扫描、计数并提示，不参与匹配。

## 已知限制

- **截图太小、压缩太厉害或模糊**：特征点不够，会显示「置信度低」「未找到」或「截图无法识别」。不会误勾，但需要手动指定文件。从照片里只截出边长几十像素的一小块时，往往找不到候选。
- **截图里不只有照片**：截图带有大段其他内容（网页、聊天窗口、花边）时，照片的特征只占一小部分，通常判为「置信度低」。尽量用只包含照片本身的截图。
- **原片不在文件夹里，但有同一场景的近似照片**：可能给出中等置信度（60～80）的匹配，并指向那张近似的照片。这是外观匹配本身的局限——对算法来说，同一面墙的两个视角就是「同一幅画经过了透视变换」。请留意预览里两边的取景是否一致，执行前再核对一遍确认框里的列表。
- **同一场景的多张照片同时在文件夹里**（连拍、多角度）：得分接近的会判为「多个候选」，得分也不低的其他文件会写在说明里，请对照预览选择。
- 以 `.` 开头的隐藏文件和文件夹不扫描；不进入符号链接指向的文件夹。
- 撤销只针对最近一次重命名。

## 常见问题

**启动时提示「无法启动图形界面」或 `No module named 'tkinter'`**
当前的 Python 没有带 tkinter。按「安装 → 环境要求」换一个带 tkinter 的 Python，或者按提示安装（Homebrew：`brew install python-tk`）。

**启动时提示 `Can't find a usable init.tcl`**
Tk 找不到自带的脚本库。用 uv 安装的 Python 在虚拟环境里启动时会出现这个问题，本程序已经自动处理；如果仍然出现，检查是否手动设置过 `TCL_LIBRARY` / `TK_LIBRARY` 环境变量，去掉后再试。

**日志提示「Excel 中没有找到内嵌图片」**
图片可能是「链接到文件」的（没有真正嵌入 Excel），或者文件是旧版 `.xls`。在 Excel 里另存为 `.xlsx`，并把图片改为嵌入方式。WPS 里「嵌入单元格」的图片如果读不出来，可以在 WPS 中把图片改回普通图片（浮动在单元格上）后重试。

**WPS 的「嵌入单元格」图片读不出来**
本程序按 WPS 的存储结构（`xl/cellimages.xml` + `DISPIMG` 公式）读取这类图片，但只在按该结构构造的测试文件上验证过。遇到读不出的情况，可以在 WPS 中把图片改为普通图片（浮动在单元格上），或另存后重试。

**日志提示「未能自动识别文件名列，请手动选择」，每一行都是「缺少目标文件名」**
程序在截图所在的那些行里没有读到任何单元格文字。目标文件名需要以文字写在单元格里，并且和截图在同一行；名字只出现在图片里时程序认不出来。也可以在结果表里双击「目标文件名」逐条填写。

**很多记录是「未找到」**
确认选的文件夹是对的、截图确实出自这些照片。阈值不影响「未找到」——它表示文件夹里没有任何文件与截图相符。

**很多记录是「置信度低」**
多为截图太小或压缩太厉害。可以先核对预览，确认匹配是对的，再手动勾选或「手动指定文件…」。

**提示「检测到 HEIC/HEIF 图片，但未安装 HEIC 支持」**
执行 `pip install -e ".[heic]"`（或 `pip install pillow-heif`）后重新启动。

**提示「有 N 个图片文件不完整」**
这些文件被截断了（拷贝或下载中断）。程序已按能读出的部分参与匹配；建议重新拷贝一份完整的文件。

**提示「有 N 个图片文件无法读取或解码，已跳过」**
这些文件彻底损坏，或者不是图片。不影响其余文件的匹配。

**`pip install` 长时间卡在下载**
一般是网络问题（访问 PyPI 很慢，或者代理、IPv6 不通）。可以直接重试，或者换一个镜像源，例如：

```bash
pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## 在代码中调用

核心逻辑不依赖界面，可以直接在 Python 里使用：

```python
from pathlib import Path

from files_rename.core.pipeline import PipelineOptions, run_matching
from files_rename.core.renamer import apply_plan, build_plan, undo_last

run = run_matching("名单.xlsx", "照片", PipelineOptions(cache_dir=Path("cache")))
for item in run.items:
    print(item.shot.index, item.shot.target_name, item.status.value, item.matched_path, item.confidence)

plan = build_plan(run.selected)          # 只处理勾选的条目
result = apply_plan(plan, Path("logs"))  # 执行，并把改名记录写到 logs/renames.jsonl
# undo_last(Path("logs"))                # 需要时撤销
```

## 打包成可执行程序

打包后得到一个不需要安装 Python 的程序，拷到别的电脑上可以直接用。打包工具是 [PyInstaller](https://pyinstaller.org/)，配置在 `packaging/` 目录，Windows 和 macOS 共用同一份配置。

| 系统 | 产物 | 怎么得到 |
|---|---|---|
| Windows | `dist\files-rename.exe`（单个文件） | 在 Windows 电脑上双击 `packaging\build_windows.bat`，或者用 GitHub Actions 云端打包 |
| macOS | `dist/files-rename.app` | 在 macOS 上运行 `bash packaging/build_macos.sh` |

PyInstaller 不能跨平台：在哪个系统上打包，就得到哪个系统的程序。

**用 GitHub 云端打包 Windows 版（手边没有 Windows 电脑时）**：仓库自带工作流 `.github/workflows/build-windows-exe.yml`，会在 GitHub 的 Windows 服务器上先运行全部测试，再打包，最后让新打出来的 exe 做一遍自检。打开仓库页面 → **Actions** → 左侧选 **Build Windows exe** → **Run workflow**，等几分钟后在运行页面底部的 **Artifacts** 里下载。每次把代码推到 `main` 分支也会自动运行一遍。

**Windows**：装好 Python 3.10 或更高版本（带 tkinter，见「安装」），把整个项目文件夹拷到 Windows 上，双击 `packaging\build_windows.bat`。脚本会新建一个独立的虚拟环境 `.venv-build`、安装依赖、打包，最后让新打出来的 exe 做一遍自检，大约 5 分钟。

**macOS**：

```bash
pip install -e ".[build]"      # 或者 pip install -r requirements-build.txt
bash packaging/build_macos.sh
```

打出来的 `.app` 只能用于和打包机器相同芯片的 Mac（Apple 芯片或 Intel）。程序没有经过苹果签名，拷到别的 Mac 上第一次打开需要在图标上右键 →「打开」。

**打包出来的程序有几点和源码运行不同**：

- 已经带上 HEIC 支持，不需要另装 `pillow-heif`。
- 启动要慢几秒：单个文件每次运行都要先解压，杀毒软件的首次扫描也会拖慢速度。
- Windows 第一次运行可能提示「Windows 已保护你的电脑」（程序没有数字签名），点「更多信息」→「仍要运行」。
- 出错时会弹窗说明原因；日志和改名记录仍然写在前面「日志、改名记录与缓存」说的位置。
- 自检：确认程序在某台电脑上一切正常。

  ```bash
  files-rename.exe --selfcheck                               # Windows：会弹出一个窗口显示结果
  ./files-rename.app/Contents/MacOS/files-rename --selfcheck # macOS：结果打印在终端里
  ```

  共 8 项检查，其中一项会在临时目录里走一遍完整的「读取 Excel → 匹配 → 重命名 → 撤销」。结果同时保存在日志目录的 `selfcheck.txt`。

- 想让启动更快：改成「文件夹版」（PyInstaller 的 onedir 模式）。程序会从单个文件变成一个文件夹，启动不用解压，做法见 PyInstaller 文档的 *Converting to One-Folder Utilization*。
- 换图标：替换 `packaging/icon.ico` 和 `packaging/icon.icns`（`python packaging/make_icon.py` 生成的是现在这个图标）。

## 项目结构

```
files_rename/
├── app.py                  程序入口：日志、Windows 高分屏适配、启动窗口
├── core/                   与界面无关的核心逻辑
│   ├── excel.py            解析 xlsx：内嵌截图、所在单元格、目标文件名的识别
│   ├── scanner.py          递归扫描文件夹
│   ├── imaging.py          图片解码（OpenCV → Pillow → 容忍截断）
│   ├── features.py         SIFT 特征提取、多线程、磁盘缓存
│   ├── matcher.py          匹配：FLANN 召回 → 比率筛选 → RANSAC 验证 → 置信度
│   ├── pipeline.py         串起整个流程，生成结果行、标记冲突
│   ├── naming.py           目标文件名的规范化
│   ├── renamer.py          重命名计划、执行、改名记录、撤销、导出 CSV
│   └── paths.py            数据目录与日志
├── gui/                    tkinter 界面
│   ├── main_window.py      主窗口
│   ├── preview.py          截图 / 文件预览
│   ├── dialogs.py          重命名确认框
│   └── worker.py           后台线程与消息队列
└── __main__.py             支持 python -m files_rename

packaging/                  打包成可执行程序的配置
├── files_rename.spec       PyInstaller 配置（Windows 和 macOS 共用）
├── launch.py               打包用的入口脚本
├── build_windows.bat       Windows 一键打包（调用 build_windows.ps1）
├── build_macos.sh          macOS 一键打包
├── make_icon.py            生成程序图标
└── icon.ico / icon.icns    程序图标

tests/                      测试（pytest）
conftest.py                 pytest 公共夹具
pyproject.toml              包信息与依赖
requirements.txt            运行依赖
requirements-dev.txt        开发依赖
requirements-build.txt      打包依赖
```

## 运行测试

```bash
pip install -e ".[dev]"
python -m pytest
```

共 218 个测试，约 40 秒（在 macOS 和 Windows 上都运行过），覆盖 Excel 解析、扫描、解码、特征、匹配、流程、重命名与撤销、程序入口，以及界面（用真实的 Tk 窗口驱动完整流程，期间会短暂弹出一个窗口）。没有图形环境（例如没有显示器的服务器）时界面测试自动跳过；个别只适用于某一个系统的用例，在另一个系统上自动跳过。

## 后续计划：视频匹配

已经预留的部分：

- `MediaKind.VIDEO` 和视频扩展名表已定义，`scan_media()` 会对视频计数并提示。
- `FeatureExtractor.compute(image)` 接受任何解码后的画面，抽出来的帧可以直接复用现有的特征提取、缓存和匹配流程。
- 结果模型（`Candidate`、`MatchItem`）不区分图片和视频。

需要补充的部分：用 OpenCV 的 `VideoCapture` 按时间间隔抽帧 → 每一帧当作一张图片提取特征 → 截图与某一帧匹配上即视为匹配到该视频（置信度取各帧的最大值）→ 结果表标注命中的帧号或时间点。界面、置信度、确认、重命名、撤销都可以原样复用。

## 参考资料

解析 xlsx 内嵌图片时参考了以下资料：

- [docling issue #5014](https://github.com/docling-project/docling/issues/5014) 与 [PR #5015](https://github.com/docling-project/docling/pull/5015)：Excel 365「置于单元格内」图片的富值（rich value）存储结构。
- [exceljs issue #2786](https://github.com/exceljs/exceljs/issues/2786)、[pandas issue #61888](https://github.com/pandas-dev/pandas/issues/61888)：WPS `DISPIMG` 嵌入单元格图片的存储方式（`xl/cellimages.xml`）。
- [Stack Overflow 78502815](https://stackoverflow.com/questions/78502815)。
- Microsoft 的 Office Open XML 规范（`[MS-XLSX]`、`[MS-OI29500]`）中关于 drawings、metadata 与 rich data 部件的定义。
