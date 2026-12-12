# 公共会议速记主题的旁听入口候选的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`suggest-caption-topic` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-caption-topic-edition` | `edition`、`accepted` |
| 2 | `publish-caption-topic-edition` | `edition`、`epoch` |
| 3 | `bind-minutes-exporter` | `generation` |
| 4 | `ingest-topic-minute-stats` | `recorded` |
| 5 | `bind-minutes-exporter` | `generation` |
| 6 | `ingest-topic-minute-stats` | `recorded` |
| 7 | `suggest-caption-topic` | `selected`、`epoch` |
| 8 | `record-topic-result` | `recorded`、`item` |
| 9 | `ingest-topic-minute-stats` | `recorded` |
| 10 | `diagnose-current-inputs` | `violations`、`findings` |
| 11 | `suggest-caption-topic` | `selected` |
| 12 | `compare-receipt-inputs` | `repeatable_inputs` |
| 13 | `ingest-topic-minute-stats` | `recorded` |
| 14 | `diagnose-current-inputs` | `violations`、`findings` |
| 15 | `suggest-caption-topic` | `selected` |
| 16 | `ingest-topic-minute-stats` | HTTP 409 |
| 17 | `sample-outcomes` | 业务成功 |
| 18 | `open-attendance-session` | `opened`、`generation` |
| 19–22 | `ingest-attendance-signback` | `recorded`、`generation` |
| 23 | `take-arrival-board` | `version`、`conclusion`、`publishable`、`created` |
| 24 | `ingest-attendance-signback` | `recorded` |
| 25 | `take-arrival-board` | 同截止时刻命中冻结牌，`created` 为 false |
| 26 | `take-arrival-board` | 新截止时刻产生 `version` 2，晚到回签进入此牌 |
| 27 | `rotate-attendance-terminal` | `generation` 2 |
| 28 | `read-arrival-board` | 旧牌版本 1 仍显示当时数字与来源代际 1 |
