# RAW 与 Formal NL 总目录盘点

配置存放在 `work/path_sources.json`，仓库提供 [配置样例](../examples/path_sources.example.json)。RAW 按 `<root>/<vendor>/<library>/<version>/` 组织，每个根可以包含不同库，也可以包含同一库的历史版本。

```bash
PYTHONPATH=src python3 -m ai_lib_qor refresh \
  --work /path/to/work \
  --raw-root /path/to/RAW_A \
  --raw-root /path/to/RAW_B \
  --nl-root /path/to/lib_NL2.5_3 \
  --nl-version NL2.5.3
```

CLI 可重复指定 `--raw-root`。保存配置时使用 `raw_roots` 数组，兼容旧的 `raw_root` 单路径。工作台的 RAW 根目录输入每行一个。指定 `--vendor` 和 `--library` 后，RAW 只盘点对应库。未提供 `--nl-version` 时可从符合命名规则的正式目录推断阶段。

## RAW 交付与软链

- 同一供应商、库和版本对应多个不同物理目录时，记录冲突并跳过该版本。
- 有日期的版本按名称中的日期排序，同日带日期的记录可用用户登记时间或目录修改时间区分。无日期时优先使用登记时间，其次用归档目录修改时间，最后用自然版本顺序。没有时间依据的交付排在有时间依据的交付之前。
- 文件链接和目录链接允许指向已配置的 RAW 根。额外可信目录可列在 `raw_link_roots` 中。所有来源目录须与工作目录分离。系统会报告越界、断链和回环，受影响的交付留待处理。
- Delivery 保留 RAW 的逻辑相对路径与目录修改时间 `directory_mtime`。`raw_observations.tsv` 为软链成员保存首次观察的真实目标。FileFacts 和检查读取时核验目标与文件元数据。普通已归档版本可增量复用，含软链的版本会重查链接，盘点只读取路径和元数据。

## Formal NL 快照与独立条目

- `nl_root` 填 NL 阶段总目录，例如 `/path/to/lib_NL2.5_6`。存在 `IP/` 时仅盘点其中按 View 展平的目录，例如 `IP/LEF/`、`IP/LIB/`、`IP/DB/`。没有 `IP/` 的旧目录仍从阶段根盘点。
- `IP/DB/db`、`IP/LIB/lib` 一类指向已配置 RAW 库的目录软链会递归展开。每个文件按已登记的 RAW 交付及 View 归属。`path` 仍是相对阶段根的正式路径，包含 `IP/` 前缀。`target` 保存文件软链原文，目录软链展开的成员则记录对应的 RAW 逻辑文件路径。`resolved` 保存真实目标。RAW 逻辑路径与真实目标不同时另外保存 `raw_path`。
- NL 普通文件以及独立于 RAW 的有效文件链接或目录链接，分别记为 `NL_ONLY:FILE`、`NL_ONLY:LINK`、`NL_ONLY:DIRECTORY_LINK`，可在 `work/formal_observations.tsv` 查看。独立目录链接记录目标目录。已匹配的库可照常生成快照。
- 断链、目录回环、读取失败、归属歧义或归档链接改指向均记入观察日志，阶段标为 `PARTIAL`。能够定位受影响库时，相关库保留原快照，其他库可继续发布。影响范围无法确定时，保留这个阶段的已有快照。只盘点独立 NL 时，可关闭 RAW 同步并设置空的 `raw_roots`。

Delivery 在库目录的 `delivery/` 内归档，名称为 `delivery_<library>__<version>.json`。Formal 快照在 `formal/` 内按 NL 阶段和观察时间归档，同秒使用序号区分。

## Formal 来源治理

从工作台进入「正式库 (NL) → 来源治理」。按原因和供应商／库筛选，进入待办组查看 RAW 版本、实际链接和核对依据。汇总计数覆盖全组，明细分页读取。一次成功的单库重扫可更新该库已明确归属的待办，归属不明或涉及多个库的记录由全阶段重扫核对。

| 观察结果 | 处理方式 |
| --- | --- |
| RAW 版本盘点失败，例如 `workspace` 软链失效 | 先核对失败路径。确认是交付辅助文件后，可用 `libraries.<vendor>.<library>.raw_ignore_patterns` 排除，仅作用于该库版本目录内的文件或子目录。技术文件断链或不可读时，修复来源再重扫。 |
| RAW 软链实际指向未配置目录 | 核实实际路径及读取权限。同一 RAW 库引用的可信外部目标可加入 `raw_link_roots`。需要独立纳管的交付根放在 `raw_roots`，按 Vendor／库／版本登记。 |
| RAW 库根散文件 | 核对实际供应商版本，由库管理员把文件纳入对应交付后重扫。系统保留待办及路径证据。 |
| NDM 综合或备份条目 | 经确认排除的条目在 `formal_excluded_paths` 填阶段相对路径，例如 `IP/NDM/DTCO_RO.ndm/reflib.ndm`。目录项会同时排除其子树。被排除的条目列在来源治理中，保留观察记录。 |

配置写在 `work/path_sources.json`。以下为增量配置示例，请将想启用的字段合并到现有配置。

```json
{
  "raw_link_roots": ["/verified/external/technology"],
  "formal_excluded_paths": ["IP/NDM/DTCO_RO.ndm/reflib.ndm"],
  "libraries": {
    "Metax": {
      "dfll": {
        "raw_ignore_patterns": ["workspace"]
      }
    }
  }
}
```

```bash
PYTHONPATH=src python3 -m ai_lib_qor refresh --work /path/to/work --vendor Metax --library dfll --verify-raw
PYTHONPATH=src python3 -m ai_lib_qor formal-health --work /path/to/work --nl-version NL2.5.6
PYTHONPATH=src python3 -m ai_lib_qor formal-health --work /path/to/work --nl-version NL2.5.6 --issue 'NL2.5.6|RAW_VERSION_INCOMPLETE|Metax/dfll/actual_release' --page 1
```

`formal_observations.tsv` 保留旧九列，新的异常行附带一列 JSON，记录候选 Vendor／库／RAW 版本和现场错误。旧行仍可读，缺少归属证据的旧记录会显示在「待确认范围」。按配置排除的条目记录为 `NL_ONLY:EXCLUDED`。Delivery、Effective 和 Formal 快照的 JSON 契约沿用原样。
