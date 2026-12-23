# AirTOp MCP 跨电脑部署

本包提供本地 stdio MCP。另一台 Windows 电脑需要自己的可正常使用的 AirTOp 安装、相应模块与授权环境、64 位 Java 8，以及 Python 3.12 或兼容运行环境。包中不包含 AirTOp、授权文件、Java、Python 或历史实验。B5 适配的精确版本为 2.3.29B5；B54 为 2.3.29B54，目前只做离线支持。

## 在另一台电脑安装

把源文件包解压到工作盘，例如 `E:\AirTOp-MCP`。以下命令中的软件和 Java 路径应替换为那台电脑的真实路径；不要复制本机 `config.local.json`。

```powershell
# 在克隆或解压后的 AirTOp-MCP 目录运行；Python 必须已经安装。
.\setup.ps1 -PythonExecutable 'E:\Python312\python.exe'

# --prepare-runtime 只在新的任务运行目录复制现有安装；不修改原软件。
# --enable-b5-runtime 只启用已支持的 B5 子集，并不验证授权或全部建模功能。
.\.venv\Scripts\python.exe .\bootstrap.py configure `
  --root 'E:\AirTOp_MCP' `
  --source-b5 'E:\Applications\AirTOp_Release_V2.3.29B5_MAP' `
  --java-b5 'E:\Java8\bin\java.exe' `
  --prepare-runtime --enable-b5-runtime

.\.venv\Scripts\python.exe .\bootstrap.py doctor --config 'E:\AirTOp_MCP\config\config.local.json'
```

`setup.ps1` 在包内创建 `.venv`、临时目录及 pip 缓存，拒绝以 C 盘为任务目录。不安装或升级 Java、AirTOp 等无关软件。已有环境会复用，依赖按 requirements 安装。配置写入是幂等的；内容改变时保留 `.before-<sha256前缀>` 备份，不改全局 MCP 配置。

支持 stdio 和 JSON 配置的客户端使用生成的 `E:\AirTOp_MCP\config\mcp.local.json`。Codex 可将 `config\codex-mcp.local.toml` 的 MCP 段合入受信工作区的 `.codex\config.toml`，保留已有配置。打开该工作区后调用 `diagnose_environment` 检查连接。客户端与授权要求见 [Codex MCP 文档](https://developers.openai.com/codex/mcp)。

两种配置均使用本机的 Python、`server.py`、AirTOp 配置和临时目录路径。只支持远端 HTTP 的客户端需要另行部署它支持的接入方式。此交付提供本地 stdio。

## 航图输入

PDF 准备需要 Poppler 的 pdfinfo、pdftotext 和 pdftoppm。将其加入 PATH 或在 configure 时追加 --poppler-bin 指向工具目录。默认从工作目录的 inputs 或 docs/charts/source 读取用户提供的文件。用 prepare_procedure_source 逐个登记，按 4Y01、4Z01 至 4Z06、3C、3D、4C、4D 组成图号到 source_id 的映射，再调用 read_zsfz_chart_tables。该工具只读表，写入前请复核生效日期、坐标、注记和分支。

## 路径与配置

- 相对路径以配置文件所在目录为基准。
- `${PROJECT_ROOT}` 由配置的 `project_root` 确定；`${CONFIG_DIR}` 是配置目录；`${PLUGIN_ROOT}` 是 MCP 源码包目录。
- `${ENV:变量名}` 可引用明确的环境变量；变量未定义时拒绝启动，不静默指向别处。
- `AIRTOP_JOBS_ROOT` 可覆盖任务目录；`AIRTOP_B5_SOURCE_ROOT`、`AIRTOP_B5_RUNTIME_ROOT`、`AIRTOP_B5_JAVA_EXECUTABLE` 可覆盖 B5 的路径，B54 类似。这些变量不会打开运行开关。
- 每个安装配置有独立 `java_executable`，保留顶层 Java 路径作为旧配置兼容回退。
- `state_root`、`temp_root`、`cache_root` 默认位于项目 `.local`。工作进程的 TEMP/TMP、Java 临时文件、user.home、用户偏好目录也写入任务盘。

本机 `src/airtop-mcp/config.local.json` 是兼容旧实验脚本的生成配置副本，其中使用本机绝对路径。便携包会排除它；每台电脑应重新运行 bootstrap。

## 诊断与兼容边界

doctor 只读取精确 release、默认表头和 Java `-version`，检查隔离运行副本。它不启动 AirTOp，不检查授权内容，也不能证明机型、程序或流量场景正确。未知版本只允许诊断；已识别版本的字段检测也不等于全部对象兼容。B54 即使配置写了 runtime_enabled=true，仍阻止运行。

新电脑首先完成工具发现、独立样本项目创建、受支持的建模／流量写入、真实仿真和结果核对，再确认可用范围。不能拿本机的通过记录代替第二台电脑验收。

## 发布源文件包

```powershell
.\.venv\Scripts\python.exe .\bootstrap.py package --output 'E:\AirTOp_MCP\dist\airtop-mcp-source.zip'
```

包保留源码、LICENSE、示例、测试和部署说明。软件、授权、机器配置和运行目录不随包分发。包应在被打包目录之外生成。

每次运行都有 run_id、模型 revision、预运行输入摘要和输出 SHA-256。修改模型或发起新运行后，旧结果仍保留作证据，读取时会标为 stale，不能继续当作当前模型结果。
