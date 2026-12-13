# RAD Debugger 简体中文版

在 Windows x64 上使用 Python 3.10+、MSVC 和 Windows SDK。

```powershell
.\build_zh.bat
```

脚本默认从本地 `relsola` 分支的最新提交创建临时 Git 工作树，应用译文，再运行上游的 `metagen` 和 `build.bat raddbg release`。同步远程更新后，先将所需改动合入本地 `relsola` 再构建。成品在 `build/zh-CN/raddbg.exe`。分发时请保留同目录的 RAD Debugger 和字体许可证。

## 补译和同步上游

编辑 [`zh-CN.json`](zh-CN.json)。词条按菜单、调试命令、其他命令、面板、字段名和设置分组。一般只改每组 `[英文原文, 中文译文]` 的第二项。命令的英文原名会作为搜索别名保留。内联词条用 `anchor` 定位显示文字，需要校对 `%S` 等格式占位符。

同步上游后，可以先检查词条再构建。

```powershell
.\build_zh.bat --check
.\build_zh.bat
```

也可以用 `--ref` 指定任意已存在的 Git 提交、分支或标签。首次出现的上游文案沿用英文。已有词条如果缺失、原文变化或无法唯一定位，会列出供复核。结构性补丁无法定位时，构建会停止并指出位置。

## 查看替换后的源码

默认构建在系统临时目录的 `radzh-*/source` 工作树里执行，结束后会清理。需要保留可查看的副本时运行：

```powershell
.\build_zh.bat --export-source
```

脚本会在输出目录打印一个新的 `source-<提交号>-<后缀>` 路径。里面按上游目录结构保留应用汉化后的 C、头文件、`.mdesk` 和内嵌字体。文案生成仍由 `metagen` 使用这些文件完成。只想看源码副本时，可同时传 `--check --export-source`。

## 界面字体

界面使用从 Sarasa UI SC Regular 1.0.42 制作的简体中文子集。源码视图的默认字体使用同版本的等宽 Sarasa Mono SC Regular 子集，覆盖 GBK 字符表中的汉字及常用代码符号，源码文件使用 UTF-8 编码。用户设置里自定义的 `UI Font` 和 `Code Font` 会优先使用。要恢复中文版的默认源码字体，清空「代码字体」。

字体的来源、原始 SHA-256 和许可证见 [`font/OFL.txt`](font/OFL.txt)。
