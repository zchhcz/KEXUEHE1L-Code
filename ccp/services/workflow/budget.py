"""Token 预算。对应原版 packages/workflow-engine/src/budget.ts。

budget.total 为 None 时无硬上限(v1 生产环境即此状态,turn 级预算注入点预留)。
budget.spent() 返回本轮(主循环 + 所有 workflow)已花费的输出 token,池子共享。
"""

from __future__ import annotations

from ccp.services.workflow.types import BudgetExhaustedError


class Budget:
    """共享 token 预算。对应原版 Budget。"""

    def __init__(self, total: int | None = None):
        self._total = total
        self._spent = 0

    @property
    def total(self) -> int | None:
        return self._total

    def spent(self) -> int:
        return self._spent

    def remaining(self) -> int | float:
        if self._total is None:
            # P5-18 修复:原返回 2**63,脚本 `budget.remaining() == float('inf')` 为
            # False;原版返回 Infinity。改 float('inf') 对齐语义。
            return float("inf")
        return max(0, self._total - self._spent)

    def charge(self, amount: int) -> None:
        """记账(不校验上限;agent 运行后回填实际 output token)。"""
        if amount > 0:
            self._spent += amount

    def check(self, amount: int = 0) -> None:
        """临界区内部检查:超出则抛 BudgetExhaustedError。"""
        if self._total is None:
            return
        # P5-18 修复:原用 `>`(严格大于),正好等于上限时不抛;原版用 `>=`
        if self._spent + amount >= self._total:
            raise BudgetExhaustedError(
                f"Token budget exhausted: spent {self._spent} + requested {amount} >= "
                f"total {self._total}"
            )
