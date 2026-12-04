# 使用林地小班因子外调表整理

[Skills 总目录](../../README.zh-CN.md) | [English](README.md)

将 `.xls`、`.xlsx` 初表整理为独立的35列原始因子表与24列外业调查表。内置干净模板，不需要额外指定模板。仅整理外业前底表，外业后 A.1、B.1—B.7 及 C.1（现状调查表）由汇总 Skill 处理。

林地类型按已确认林种归并（水源涵养林、水土保持林归入防护林林地，能源林及历史薪炭林归入能源林林地；若下游汇总确认相关地块均属薪炭林，在汇总 Skill 配置中按整类映射到薪炭林林地）。灌木类统一一般灌木林地。未知林种保留原码，林地类型留空。源库蓄积仅作参考。通过原安装工具升级并保留项目成果。

## 环境与安装

Windows + 桌面版 Microsoft Excel + Python 3.10 或更新版本，无需 pip 安装依赖。Excel 必须已完成首次运行和许可激活。通过 CC Switch 从本仓库安装 `forestry-field-survey-table`，或将 `skills/forestry-field-survey-table` 完整复制到客户端技能目录。保持 assets、scripts、references 一同安装。

## 使用

```powershell
python "<skill-root>/scripts/forestry_field_survey_table.py" "D:/项目/使用林地小班因子调查表_初表.xls" --use-nature 临时
```

自然语言：“使用 $forestry-field-survey-table 将这份小班初表整理成外调表。”

默认源表列为“序号”和“面积”。必须确认面积是以公顷计的占用面积。多工作表用 `--sheet` 指定。不同列名用 `--id-field`、`--area-field`；确认后的地名可用 `--city`、`--county`、`--township`。`--check-only` 会启动 Excel、使用临时文件，但不生成成果。

默认同目录 `_初表.xls` → `_外调.xlsx`。已有输出拒绝覆盖，可明确指定另一个 `--output`。源文件不改动。输出两张独立静态表，同名成对栏后列留空实测，不含项目旧编号，不自动回写内业表。必须通过 `--use-nature` 指定已确认的“临时”或“永久”。

列宽沿用最新模板，保留模板行高、字体、边框和合并方式。坡度显示角度。模板显示精度可能比原数值少，底层数值不舍入。

有限工作代码映射见 [字段对应](../../skills/forestry-field-survey-table/references/field-mapping.md)，使用前核对版本，不将其当作通用官方字典。

## 验证

```powershell
python -m unittest discover -s tests -p test_forestry_field_survey_table.py -v
```

自动测试覆盖字段对应、数据边界和模板净化；跨平台 CI 不具备桌面 Excel。实际生成必须在 Windows Excel 中保存并重新打开，通过数据和样式检查才发布。不得把 CI 通过等同于原生 Excel 验证。

首次安装和模板更新后，用临时输出跑一份实际初表并检查。没有 Excel 时报告环境不满足，不自动降级拼接工作簿 XML。升级时使用原安装工具，保留用户成果，勿覆盖本地自定义代码映射。

脚本直接读取内置的 `references/code-dictionary.json`。确认源库适用后，可用 `--soil-dictionary revision-reference` 启用土壤解码，或用 `--forest-dictionary monitoring-2022` 将 `241` 和 `242` 细分为油料能源林和木质能源林。能源林亚类待核时保留原码，林地类型填能源林林地。`dictionary_coverage` 区分已识别、待确认适用和未知值。
