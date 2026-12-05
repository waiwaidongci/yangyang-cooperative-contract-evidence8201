# 合作社供应合同条款操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `grant-desk` | desk, revision |
| 2 | `desk-access` | audiences |
| 3 | `publish-source` | version, enabled, source |
| 4 | `publish-source` | version, enabled, source |
| 5 | `publish-source` | HTTP 422 |
| 6 | `compare-clauses` | policy_revision, source_generation |
| 7 | `compose-clause-memo` | version, answer |
| 8 | `read-answer` | version, evidence_at |
| 9 | `queue-delivery` | state, channel |
| 10 | `preview-delivery` | status, answer_version |
| 11 | `explain-compare-clauses` | decision |
| 12 | `publish-source` | version, source |
| 13 | `explain-compare-clauses` | decision |
| 14 | `read-answer` | HTTP 410 |
| 15 | `reconcile-deliveries` | eligible, invalidated |
| 16 | `cancel-delivery` | state |
| 17 | `compose-clause-memo` | version |
| 18 | `answer-diff` | changed |
| 19 | `block-desk` | blocked |
| 20 | `read-answer` | HTTP 403 |
