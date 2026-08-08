"""成本追踪。对应原版 src/cost-tracker.ts。

从 token usage 按模型单价累加成本。维护:
- 累计 usage(input/output/cache read/cache write)
- 累计成本(USD)
- 每模型明细
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ccp.session.messages import Usage, EMPTY_USAGE
from ccp.utils.model import get_model_info, is_known_model


@dataclass
class ModelUsage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class CostTracker:
    """对应原版 cost counter。"""

    total_usage: Usage = field(default_factory=Usage)
    total_cost_usd: float = 0.0
    by_model: dict[str, ModelUsage] = field(default_factory=dict)
    total_api_duration_ms: float = 0.0

    def add_usage(self, model: str, usage: Usage, duration_ms: float = 0.0) -> None:
        """累加一次 API 调用的 usage。对应原版 accumulateUsage + addToTotalSessionCost。

        C9 修复:新增 duration_ms 参数累加 API 耗时(原 total_api_duration_ms 永不增,
        format_total_cost 恒显 0.0s)。"""
        self.total_usage = self.total_usage.add(usage)
        self.total_api_duration_ms += duration_ms
        info = get_model_info(model)
        cost = (
            usage.input_tokens * info.input_cost_per_m / 1_000_000
            + usage.output_tokens * info.output_cost_per_m / 1_000_000
            + usage.cache_read_input_tokens * info.cache_read_cost_per_m / 1_000_000
            + usage.cache_creation_input_tokens * info.cache_creation_cost_per_m / 1_000_000
        )
        self.total_cost_usd += cost

        mu = self.by_model.setdefault(model, ModelUsage(model=model))
        mu.input_tokens += usage.input_tokens
        mu.output_tokens += usage.output_tokens
        mu.cache_read_input_tokens += usage.cache_read_input_tokens
        mu.cache_creation_input_tokens += usage.cache_creation_input_tokens
        mu.cost_usd += cost

    def format_total_cost(self) -> str:
        """对应原版 formatTotalCost。"""
        u = self.total_usage
        cache_read = u.cache_read_input_tokens
        cache_write = u.cache_creation_input_tokens
        out = (
            f"Total cost: ${self.total_cost_usd:.4f}\n"
            f"Total duration: {self.total_api_duration_ms / 1000:.1f}s\n"
            f"Total duration (API): {self.total_api_duration_ms / 1000:.1f}s\n"
            f"Total lines: 0 | 0.0 lines/s\n"
            f"Input tokens: {u.input_tokens} | Output tokens: {u.output_tokens} | "
            f"{cache_read} cache read, {cache_write} cache write"
        )
        # C6 修复:未知模型回退 sonnet 定价,成本可能不准 -> 追加警告
        unknown = [m for m in self.by_model if not is_known_model(m)]
        if unknown:
            out += (
                f"\nNote: cost may be inaccurate for unknown model(s) "
                f"{', '.join(unknown)} (priced as sonnet default)."
            )
        return out

    def format_per_model(self) -> str:
        if not self.by_model:
            return "(no usage yet)"
        lines = []
        for model, mu in self.by_model.items():
            lines.append(
                f"{model}: ${mu.cost_usd:.4f} "
                f"(in {mu.input_tokens}, out {mu.output_tokens}, "
                f"cache read {mu.cache_read_input_tokens}, cache write {mu.cache_creation_input_tokens})"
            )
        return "\n".join(lines)
