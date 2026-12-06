# 在 Windows 上打包成单个 exe。双击同目录下的 build_windows.bat 即可运行。
#
# 需要先装好 Python 3.10 或更高版本，并且带有 tkinter（python.org 的安装包默认带有）。
# 打包过程会新建一个独立的虚拟环境 .venv-build，不影响电脑上已经装好的 Python 包。

Set-Location (Join-Path $PSScriptRoot "..")
Write-Host ""
Write-Host "==== 图片自动重命名：打包 Windows 版 ====" -ForegroundColor Cyan
Write-Host ""

# 1. 找到带 tkinter 的 Python
$pythonExe = $null
$pythonArgs = @()
foreach ($candidate in @("py", "python")) {
    $command = Get-Command $candidate -ErrorAction SilentlyContinue
    if (-not $command) { continue }
    if ($candidate -eq "py") { $pythonArgs = @("-3") } else { $pythonArgs = @() }
    & $command.Source @pythonArgs -c "import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonExe = $command.Source
        break
    }
}
if (-not $pythonExe) {
    Write-Host "没有找到可用的 Python（需要 3.10 或更高版本，并且带有 tkinter）。" -ForegroundColor Red
    Write-Host "请到 https://www.python.org/downloads/ 下载安装：安装时勾选 tcl/tk and IDLE 和 Add python.exe to PATH。" -ForegroundColor Red
    exit 1
}
Write-Host "使用 Python：" (& $pythonExe @pythonArgs -c "import sys, platform; print(sys.version.split()[0], platform.architecture()[0])")

# 2. 准备一个干净的打包环境
$venvPython = Join-Path (Get-Location) ".venv-build\Scripts\python.exe"
& $pythonExe @pythonArgs -m venv .venv-build
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet -e ".[build]"
if ($LASTEXITCODE -ne 0) {
    Write-Host "安装打包依赖失败。多半是网络问题，可以换一个镜像源后重新运行：" -ForegroundColor Red
    Write-Host '  .venv-build\Scripts\python -m pip install -e ".[build]" -i https://pypi.tuna.tsinghua.edu.cn/simple' -ForegroundColor Yellow
    exit 1
}

# 3. 打包
& $venvPython -m PyInstaller --clean --noconfirm packaging\files_rename.spec
if ($LASTEXITCODE -ne 0) {
    Write-Host "打包失败，请把上面的输出发给开发者。" -ForegroundColor Red
    exit 1
}

# 4. 自检：新打出来的程序会弹出一个窗口，逐项确认依赖、解码、界面都正常，看完关闭它
$exe = Join-Path (Get-Location) "dist\files-rename.exe"
Write-Host ""
Write-Host "打包完成：" $exe -ForegroundColor Green
Write-Host "正在对新程序做自检（会弹出一个窗口，请看完后关闭）……"
$check = Start-Process -FilePath $exe -ArgumentList "--selfcheck" -Wait -PassThru
if ($check.ExitCode -eq 0) {
    Write-Host "自检全部通过。把这个 exe 文件拷到任何 Windows 电脑上都可以直接使用。" -ForegroundColor Green
} else {
    Write-Host "自检有没有通过的项，请把自检窗口的内容发给开发者。" -ForegroundColor Red
}
