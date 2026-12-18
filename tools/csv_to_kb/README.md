# csv_to_kb — 通用 CSV 转知识库键值档案（独立运行，可整体复制）

把 CSV 表格转为 **AgentFlow 知识库 .txt 键值档案**。
纯 Python 标准库实现，无第三方依赖、不需要 Key、不需要网络——把本目录拷给任何人，
`python csv_to_kb.py` 即可运行。部署 AgentFlow 时**不需要**本目录，只需要它的产物。

## 目录结构

```
csv_to_kb/
├── template.csv     # 输入模板：一行一条记录（# 开头为注释行）
└── csv_to_kb.py     # 转换脚本
```

## 用法

```bash
cd tools/csv_to_kb
cp template.csv my_records.csv   # 按模板填，一行一条记录
python csv_to_kb.py --csv my_records.csv --out outputs
# 确认产物后拷入 AgentFlow 仓库 seed/kb/<库名>/，重新执行灌库命令
#   （docker compose --profile seed run --rm seeder）
```

不带参数运行 `python csv_to_kb.py` 则处理模板自身（示例行），适合先看效果。
列名不同时用 `--key-col` / `--name-col` 指定唯一标识列与唯一名称列（默认 `id` / `name`）。

## 输入模板规则

- 必填列：`--key-col`（默认 `id`，全局唯一）、`--name-col`（默认 `name`，同库唯一，用作文件名）
- 其余列全部作为元数据：**表头加列即加元数据**，列名即键
- `#` 开头的行为注释；空行跳过
- 如需块标题，可增加 `title`（或 `标题`）列，AgentFlow 解析 .txt 时会自动识别为标题

## 校验行为（不通过则整表拒绝，不写任何文件）

- 缺必填列 / 必填列为空
- 标识重复、名称重复（重名会生成同名 .txt 互相覆盖）、名称含非法文件名字符
- 报错带 **CSV 物理行号**，可直接对着文件定位

## 产物契约（与 AgentFlow 的唯一耦合点）

一条记录一个 `{名称}.txt`，内容为 `键：值` 行（列名即键，值非空才写入），
与 AgentFlow `app/rag/formats.py` 的 `parse_kv_doc` 解析契约一致。