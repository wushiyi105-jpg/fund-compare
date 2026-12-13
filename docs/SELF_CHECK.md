# 阶段 C 自检（85 分）

- 批次：`next40-20261210`
- 任务 ID：`next40-02-fund-compare-20261210`
- 版本：0.4.2
- 自检时间：2026-12-12（原始阶段 C）；2026-12-14 完成 Codex FC-R1/R2/R3 整改与第二轮 FC-R1/R2 复验修复
- 结论：85 / 100，达到本批阶段 C 门槛

## Codex 退回整改（2026-12-14）

- 修复任务：`next40-02-fund-compare-fix-bb621cd-20261214`
- 修复提交：`3dd3f11`，同 SHA CI `49172321332` 两版本 success，JUnit 各 38 项 0 失败
- 已完成：可信 `input_case` 复算与来源核对、从 `model_output` 重建解释/正文、plan 逐工具重放与计数/阶段校验、全部导出文本的指标/基金/单位/时间/来源绑定、同输入两份不同合法输出与工具失败恢复证据
- 证据：`reviews/next40-20261210/codex-review/fund-compare/REMOTE_EVIDENCE_FIX-3dd3f11.json` 与同目录 ZIP
- 第2轮复验修复：`f300948261eb49fae8e6357931b396fcada9e99b`，同 SHA CI `49177985863` 两版本 success，JUnit 各 43 项 0 失败；FC-R3 已关闭并保留，FC-R1 补齐 final-only / 全部工具失败 / 实际 6 步轨迹的确认级拒绝，FC-R2 按最近基金代码/指标/单位绑定每笔数字
- 证据：第 2 轮 `REMOTE_EVIDENCE_FIX2-f300948.json` 与同目录 ZIP
- 下一步：等待 Codex 第二轮复验

## 评分

| 维度 | 分数 | 依据 |
| --- | --- | --- |
| 业务闭环与硬事实 | 25 / 30 | 六指标复算、候选差异、关注点覆盖、确认后幂等保存与 JSON/Markdown 导出；缺跨类别校验的边界说明不扣分但保留为风险 |
| 四能力同任务 | 20 / 20 | 判断（选差异+优先级）、解释（why/tradeoff/source_note/explanations）、生成（摘要+叙述）、规划（5 工具+轨迹）均在 `run_agent_compare` 一次任务内完成，并写四能力台账 |
| 多页 UI | 14 / 15 | 7 页真实路由、390/1280 响应式、移动端表格堆叠、44px 控件、reduce-motion；扣 1 分：深浅色主题未做切换 |
| 可靠性与门禁 | 13 / 15 | 未知工具/缺参/多参/非字符串参数、final 前无工具、5 步上限、叙述禁用词、确认前篡改、模型端点失败均有显式失败；扣 2 分：未做断网重放与并发压测 |
| 文档与工程 | 13 / 15 | README/CHANGELOG/AI_CAPABILITIES/BUILD_STATUS/PAGES/SELF_CHECK 齐全，ruff+compile+合成 HTTP 通过；扣 2 分：无容器与部署脚本 |

## 已验证项

- `ruff check .` 全通过；`python -m compileall` 通过。
- 合成 HTTP（`TestClient` + 本地合成模型端点）：`/`、`/app`、`/cases`、`/assistant`、`/settings/ai`、`/help`、`/healthz` 全 200。
- 一次 agent 任务：3 步（2 次工具 + final），选择 3/6 候选，四能力台账齐全，导出 Markdown 6105 字节含执行轨迹与叙述。
- 确认保存后 `/cases/{id}` 200；`/api/stats` 计数一致；BYOK 保存后掩码 `••••9999`，模型地址被改写后再次请求返回 502（显式失败，不伪造成功）。

## 未做与风险

- 未在本机运行项目 pytest/E2E（批次规则：只远端 CI 与合成 HTTP）；以同 SHA CI 结果为准。
- 未使用真实 Key、未做真实基金数据接入；样例为合成数据。
- 未做并发确认压测；现有唯一约束与冲突回读可保证不重复生效，但高并发下的延迟未量化。
