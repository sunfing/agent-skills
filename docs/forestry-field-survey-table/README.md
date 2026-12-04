# Forestry field survey table

[Skills index](../../README.md) | [简体中文](README.zh-CN.md)

Land-use types follow the confirmed forest-purpose mapping, including energy forest land (when downstream reporting confirms all such parcels belong to fuelwood forestland, map `能源林林地` to `薪炭林林地` in the summary skill configuration). Shrub categories use the general shrub label; existing public-benefit classifications are retained without additional authority splits. Unknown codes remain unchanged with an empty derived type. Source stock density is reference only. Post-survey summaries and fees are outside scope. Update through the original installer and preserve project workbooks.

Prepare independent 35-column source and 24-column field-observation sheets from `.xls` or `.xlsx`. The clean template is bundled. This skill covers pre-survey preparation only; post-survey A.1, B.1–B.7, and C.1 status sheets are outside scope.

## Requirements and installation

Windows, licensed desktop Microsoft Excel, and Python 3.10+. No pip dependencies. Finish Excel first-run setup. Install `forestry-field-survey-table` from this repository with CC Switch, or copy the complete skill folder into your agent client’s skill directory, including assets and scripts.

```powershell
python "<skill-root>/scripts/forestry_field_survey_table.py" "D:/project/使用林地小班因子调查表_初表.xls" --use-nature 临时
```

Use `--sheet` for multi-sheet inputs; `--id-field` and `--area-field` select confirmed parcel identifiers and occupied area in hectares. Defaults are `序号` and `面积`. Set the required `--use-nature` to the confirmed value 临时 or 永久. Optional confirmed location names: `--city`, `--county`, `--township`. `--check-only` uses Excel and temporary files without creating a deliverable.

The default output is next to the source, replacing trailing `_初表` with `_外调.xlsx`. Existing output is never overwritten; select another `--output`. Source data stays unchanged. Preserve source identifiers, real zeroes, template row heights and formatting. Column widths and row heights follow the latest bundled master. Paired observation columns stay blank; neither sheet writes back to the other. No project-only old identifier is included. Automatic pagination is deferred. Slopes remain numeric degrees. Unmapped codes remain unchanged. Missing survey/design inputs stay blank. Numeric display precision follows the template without rounding stored values.

Read the [field mapping](../../skills/forestry-field-survey-table/references/field-mapping.md) before processing: bundled mappings are limited working conventions, not a universal official dictionary.

## Validation and upgrades

```shell
python -m unittest discover -s tests -p test_forestry_field_survey_table.py -v
```

Portable tests check transformation boundaries and the clean template. CI does not provide desktop Excel. Runtime verification saves and reopens in Excel and compares values and key styles before publishing; CI alone cannot prove Excel compatibility. Test an actual input to a temporary output after installation or template changes. Do not replace native verification with raw XML construction. Update using the original installation tool; preserve user outputs and custom mapping changes.

The script reads the bundled `references/code-dictionary.json`. It retains unknown source codes and records mappings by source version. Use `--soil-dictionary revision-reference` for confirmed soil mappings and `--forest-dictionary monitoring-2022` for confirmed energy forest subtype codes. Pending confirmation, codes `241` and `242` remain in the forest-kind column and group under energy forest land. `dictionary_coverage` identifies recognized, confirmation-required and unknown values.
