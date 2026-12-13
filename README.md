# 基金对照

做「同类型横向对照」而非选基。本仓从「金融/投资」场景的独立任务出发，不做通用聊天壳。

## 当前阶段

阶段 C 已完成：在阶段 B 的单轮链路之上，本仓把「判断 → 解释 → 生成 → 规划」放进同一个运行时模型任务。模型先调用受控只读工具（案例档案、单只基金档案、指标排序、差异明细、证据原文），再选择差异、写逐项解释与不确定性、生成叙述段落，最后收敛为待确认对照卡。每次工具调用、参数、观察摘要与步数都写入执行轨迹；`final` 之前必须至少成功查过一次业务工具，最多 5 步。多页 UI（落地、工作台、列表、详情、模型对照、模型设置、帮助）与 BYOK 本机 Key 封存已完成。CLI 与 Web 都能独立接任务、执行并返回结果；未配置模型、超时、非法输出、未知工具或未知引用时显式失败，不伪造成功。

## 核心模型任务

> 结合用户关注点选择同类基金差异并解释来源

正式产物：同类基金差异对照卡（JSON/Markdown）。

模型负责差异选择、结合关注点解释、取舍说明和来源解释；费率、回撤、夏普、占比、规模、排名和差异值由程序先算，模型不得改写。模型只能从规则生成的候选差异中选择，`source_refs`/`evidence_refs` 必须能回溯到真实来源和证据。

## 硬事实与来源

- 综合费率 = 管理费 + 托管费 + 销售服务费；同时给出 bp。
- 最大回撤、三年夏普、机构/个人持有人占比、基金规模、三年年化收益按输入事实复算。
- 同类排名：费率与回撤越低越靠前，夏普、机构占比、规模、年化收益越高越靠前。
- 样例为合成数据，只用于契约与流程测试，不代表实时数据库；正式使用须标注地区、截止日期、版本和来源。

## 快速开始

```bash
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m fund_compare intake --input examples/fund-compare-case.json --out facts.json
python -m fund_compare compare --input examples/fund-compare-case.json --out comparison.json
python -m fund_compare agent --input examples/fund-compare-case.json --out agent.json
python -m fund_compare confirm --review agent.json --out-dir artifacts
python -m fund_compare show --case-id fund-compare-synthetic-001
uvicorn fund_compare.iface.web:app --reload
```

运行模型前按 `.env.example` 配置 `LLM_BASE_URL`、`LLM_MODEL`，可选 `LLM_API_KEY`、`LLM_TIMEOUT`；也可在 `/settings/ai` 保存本机配置，Key 以本机密钥流加密封装，页面只回掩码。模型接口须兼容 OpenAI `POST /chat/completions`。`FUND_COMPARE_DB`、`FUND_COMPARE_ARTIFACT_DIR`、`FUND_COMPARE_KEY_FILE` 可覆盖默认存储位置。

- CLI：`intake` 只算硬事实；`compare` 调模型单轮并写草稿；`agent` 走工具+规划四能力链路；`confirm` 显式确认并幂等保存/导出；`show` 回读已确认对照卡。
- Web：`/` 落地、`/app` 工作台、`/cases` 列表、`/cases/{id}` 详情、`/assistant` 模型对照、`/settings/ai` BYOK、`/help` 边界说明；`POST /api/intake`、`/api/compare`、`/api/agent`、`/api/confirm`、`/api/settings`；`GET /api/cards/{case_id}`、`/api/stats`、`/download/{id}.json|md`、`/healthz`。
- 退出码：输入错误 2；模型未配置/端点失败/输出非法 3；确认失败 4。

## 输入样例

`examples/fund-compare-case.json` 为合成契约样例。核心字段：

- `user_focus`：`fee`/`drawdown`/`sharpe`/`holder_structure`/`size`/`return` 或对应中文；
- `facts.category`：同类基金类别；所有基金 `category` 必须一致；
- `facts.funds[]`：代码、名称、`source_id`、费率三段、回撤/夏普、持有人占比、规模、三年年化；
- `sources[]`：唯一 `id`、名称、版本，供证据回溯。

## 失败语义

- 无模型配置：CLI 退出 3，Web 返回 503；不写正式对象。
- 模型端点非 2xx/不可达：显式失败，不重试伪造；保留输入与硬事实草稿。
- 模型输出非法 JSON、未知差异、未知来源/证据、非整数优先级、未覆盖用户关注点、文本含未经硬事实支持的数字：拒绝，不保存。
- 确认前模型输出或硬事实被修改：拒绝保存；同一 `(case_id, input_sha256)` 重复确认只生效一次。

## 目录

```text
fund_compare/
  domain/       硬事实、模型调用与门禁、SQLite、Markdown 导出、业务编排
  iface/        Typer CLI / FastAPI Web
  templates/    可操作 Web 工作台
examples/       合成输入
docs/           商用标准、AI 能力边界、构建状态
tests/          契约、模型门禁、CLI/Web 流程测试
```

## 开发边界

- Python 3.10+；依赖用途与运行/开发区分见 `pyproject.toml`，锁文件 `uv.lock`。
- 不在仓库内提交真实 Key；`.env.example` 仅列变量名。
- CI 使用合成 OpenAI 兼容 HTTP 端点，不使用真实 Key；真实模型效果另行记录。
- 商用标准全文见 `docs/PRODUCT_STANDARD.md`，能力边界见 `docs/AI_CAPABILITIES.md`。

## 作者

Arabella Windsor · GitHub @wuArabella Windsor105-jpg · BeatrizHeinbach@outlook.com
