# DataMind-Harness AI Agent Eval 评测目录

本目录预留用于存放 AI Agent 离线评测集与自动化跑批脚本：

- `dataset.jsonl`：黄金评测集（常规多表取数、孤岛表异名外键、归因图表、SQL 安全对抗用例）
- `run_eval.py`：批量评测脚本（统计 Table Recall@K、NL2SQL Execution Accuracy (EX)、Token 节省率与消融实验对比）
