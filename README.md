# AirTOp-MCP

**用自然语言搭建 AirTOp 研究模型，逐条核对航线，再用试飞结果检验模型。**

A local Windows MCP server for AirTOp modeling, route review, traffic experiments and simulation evaluation. Contributions and reproducible bug reports are welcome in English or Chinese.

[快速部署](DEPLOYMENT.md) · [航图纠错](https://github.com/Fujimototree/AirTOp-MCP/issues/new?template=chart.yml) · [反馈问题](https://github.com/Fujimototree/AirTOp-MCP/issues/new?template=bug.yml) · [参与共创](CONTRIBUTING.md) · [MIT + NO CLAUDE](LICENSE)

## 先试一个分支

两条进场在 SPLIT 分流，到 IF 汇合。画图时容易把两条路径接成一条，或漏掉一侧。这个例子把航段内部的点序和航段间的接续分别表达，再将每条路径和独立的预期点序逐项比较。

```mermaid
flowchart LR
  GATE --> SPLIT
  SPLIT -.-> L1 --> L2
  SPLIT -.-> R1 --> R2
  L2 -.-> IFX[IF]
  R2 -.-> IFX
  IFX --> FAF
  FAF ==>|ToRunway| RWY[SYN 09]
```

实线表示同一条 Approach Leg 内的航段，虚线表示 ToLeg 接续。用 Python 3.12 在干净环境中运行 [合成示例](examples/audit_routes.py)，无需 AirTOp、Java、真实航图或 API 密钥。

```powershell
git clone https://github.com/Fujimototree/AirTOp-MCP.git
Set-Location AirTOp-MCP
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe examples/audit_routes.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

示例应列出 LEFT-A、RIGHT-A 两条路径，4 段实线和 4 个接续。试着从预期清单删掉一条路径，检查结果会在 `unexpected` 中列出多出的分支。

## 接入本地 MCP 客户端

按 [Windows 部署说明](DEPLOYMENT.md) 配置自有 AirTOp 安装目录、独立运行副本和 64 位 Java 8，加载生成的 stdio 配置。可以从这句请求开始。

> 先检查我的 AirTOp 版本，在副本中核对这份进场网络。列出每条从入口到 Final 的路径、断点、缺失分支和高度限制来源。给出修改计划，等我核对后再写入。

服务提供 39 个工具。建议先读契约、生成修改计划、复核原始资料，再应用计划并检查实际输出。[对话工作流](skills/airtop-automation/SKILL.md) 包含更多用例。

| 工作 | 主要入口 |
| --- | --- |
| 环境诊断、工程副本和表结构 | `diagnose_environment` · `clone_project` · `get_object_schema` |
| 机场、跑道、扇区和进近 | `plan_airport_model` · `plan_airspace_model` · `plan_approach_network` |
| 航图与点序复核 | `prepare_procedure_source` · `read_zsfz_chart_tables` · `audit_approach_paths` |
| 流量计划与仿真 | `generate_traffic_schedule` · `plan_traffic_import` · `start_run` |
| 实际起降事件与多场景比较 | `read_results` · `evaluate_run` · `compare_experiment` |

## 支持范围

- **2.3.29B5** 已验证部分建模、写入、流量和仿真流程。**2.3.29B54** 限离线字段检查和部分编辑，运行关闭。请使用独立工作副本，避免与图形界面同时保存同一工程。
- **读图** 当前专用解析器只适配福州长乐 ZSFZ 2024 年使用的矢量表版式。PDF 准备还需要 Poppler。其他机场的航图、扫描件、特殊转弯、复飞、等待和管制指令需要人工核对。分支检查通过只说明结构一致，实际选择、速度与高度须结合轨迹核实。
- **使用范围** 仅供教学和仿真研究，禁止将输出直接用于实际飞行、导航或管制。本项目由社区独立维护。使用者须自行准备合法可用的 AirTOp 环境。仓库不附仿真软件、授权文件、原始航图或机场工程。

## 欢迎共创

最需要的贡献是**能复现的错例**。即使没有写代码，只要给出一段脱敏的点序、期望接法和当前输出，也能帮助改进。欢迎认领航图解析、旁切点轨迹核对、版本兼容和文档工作。

[提交一个案例或想法](https://github.com/Fujimototree/AirTOp-MCP/issues/new/choose) · [贡献指南](CONTRIBUTING.md) · [查看 Pull Requests](https://github.com/Fujimototree/AirTOp-MCP/pulls)

## 许可证

本项目按 [MIT + NO CLAUDE 1.0](LICENSE) 公开源码（`LicenseRef-MITNC-1.0`）。许可含针对 Anthropic 及相关主体的获取、使用和模型训练限制，允许独立用户按条款为自己的非 Anthropic 目的选择工具。再分发时须保留声明和排除条款。此许可属于 [source-available](https://github.com/the-shop/mitnc)，不符合 OSI 的开源定义。具体以 LICENSE 英文原文为准。
