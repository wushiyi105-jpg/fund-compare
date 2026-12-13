"""Shared synthetic OpenAI-compatible endpoint for fund_compare tests."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest


def valid_model_output() -> dict[str, Any]:
    return {
        "summary": (
            "三只基金在综合费率、回撤控制和持有人结构上差异明显，"
            "优先核对低费率与回撤较小的产品。"
        ),
        "items": [
            {
                "difference_id": "DIFF_FEE",
                "priority": 5,
                "why_it_matters": (
                    "用户关注综合费率，较低费率的产品在长期持有中留下的成本空间更大。"
                ),
                "tradeoff": "费率更低不等于未来收益更高，仍需结合风险与投资目标核对。",
                "source_note": "综合费率取自产品资料概要，按管理费、托管费和销售服务费合计。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:total_fee_rate:J002", "E:total_fee_rate:J003"],
            },
            {
                "difference_id": "DIFF_DRAWDOWN",
                "priority": 4,
                "why_it_matters": "用户关注最大回撤，回撤较小的产品在压力情景下的净值波动更可控。",
                "tradeoff": "历史回撤不能保证未来表现，需核对统计区间与市场环境。",
                "source_note": "最大回撤取自产品资料概要，统计区间以案例截止日为准。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:max_drawdown:J002", "E:max_drawdown:J003"],
            },
            {
                "difference_id": "DIFF_HOLDER",
                "priority": 3,
                "why_it_matters": (
                    "用户关注持有人结构，机构占比较高的产品其申赎行为可能与个人主导产品不同。"
                ),
                "tradeoff": "机构占比高也可能带来集中赎回压力，不能单独作为优劣判断。",
                "source_note": "机构与个人占比取自产品资料概要，并在规则侧核对合计接近全部份额。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:institutional_ratio:J003", "E:institutional_ratio:J002"],
            },
        ],
    }


def valid_model_output_b() -> dict[str, Any]:
    return {
        "summary": (
            "三只基金在综合费率与规模上的差异需要分开核对，"
            "低费率与规模稳定性可能对应不同的持有体验。"
        ),
        "items": [
            {
                "difference_id": "DIFF_FEE",
                "priority": 5,
                "why_it_matters": "用户关注综合费率，费率差异会影响长期持有中的成本空间。",
                "tradeoff": "费率更低不等于未来收益更高，仍需结合风险与投资目标核对。",
                "source_note": "综合费率取自产品资料概要，按管理费、托管费和销售服务费合计。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:total_fee_rate:J002", "E:total_fee_rate:J003"],
            },
            {
                "difference_id": "DIFF_SIZE",
                "priority": 4,
                "why_it_matters": "规模差异会影响申赎冲击与流动性管理，需结合持有人结构理解。",
                "tradeoff": "规模大小不能单独判断优劣，需结合策略容量与客户结构核对。",
                "source_note": "规模取自产品资料概要，按案例截止日的份额与净值口径核对。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:size_cny:J003", "E:size_cny:J002"],
            },
        ],
    }


class ModelHandler(BaseHTTPRequestHandler):
    server: SyntheticModelServer

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            self.server.last_request = json.loads(raw)
        except json.JSONDecodeError:
            self.server.last_request = {"raw": raw.decode("utf-8", "replace")}
        if self.server.forced_status != 200:
            body = b'{"error":"synthetic failure"}'
            self.send_response(self.server.forced_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps(
            {
                "choices": [{"message": {"content": self.server.next_content()}}],
                "usage": {"total_tokens": 7},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class SyntheticModelServer(ThreadingHTTPServer):
    contents: list[str]
    forced_status: int
    last_request: dict[str, Any]
    requests: list[dict[str, Any]]
    last_content: str

    def next_content(self) -> str:
        self.requests.append(dict(self.last_request))
        if len(self.contents) > 1:
            self.last_content = self.contents.pop(0)
        elif self.contents:
            self.last_content = self.contents[0]
        return self.last_content

    @property
    def content(self) -> str:
        return self.last_content

    @content.setter
    def content(self, value: str) -> None:
        self.contents = [value]
        self.last_content = value


@pytest.fixture()
def model_endpoint(monkeypatch: pytest.MonkeyPatch) -> SyntheticModelServer:
    output = json.dumps(valid_model_output(), ensure_ascii=False)
    server = SyntheticModelServer(("127.0.0.1", 0), ModelHandler)
    server.contents = [output]
    server.forced_status = 200
    server.last_request = {}
    server.requests = []
    server.last_content = output
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("LLM_MODEL", "synthetic-model")
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key")
    monkeypatch.setenv("LLM_TIMEOUT", "5")
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
