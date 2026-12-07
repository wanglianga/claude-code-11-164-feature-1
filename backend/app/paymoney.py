"""虚构工资规则（本题专用，非真实劳动法规）。

- 事假无带薪额度：按**确认实际请假分钟**折算，单价 10 元/小时；
- 金额先换算成整数“分”，再对“分”做四舍五入（半分进一，ROUND_HALF_UP）；
- 所有计算只用整数，避免浮点误差；候选（未核实际）按批准时长同规则计算，标“暂定”。

换算：10 元/小时 = 1000 分 / 60 分钟 = 50/3 分/分钟。
    deduct_fen(minutes) = round_half_up(minutes * 50 / 3)
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

RATE_YUAN_PER_HOUR = 10
FEN_PER_YUAN = 100


def round_half_up_fen(numerator: int, denominator: int) -> int:
    """整数分数 num/den 四舍五入到整数（分），恰为 0.5 时进一。"""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    if numerator < 0:
        # 差额可能为负（更正退回）；对绝对值半入后恢复符号
        return -round_half_up_fen(-numerator, denominator)
    # floor(num/den + 1/2) = floor((2*num + den) / (2*den))
    return (2 * numerator + denominator) // (2 * denominator)


def leave_deduct_fen(minutes: int, rate_yuan_per_hour: int = RATE_YUAN_PER_HOUR) -> int:
    """请假分钟 -> 事假扣薪（分，半分进一）。

    单价 rate 元/小时 => 每分钟 rate*100/60 分 = rate*5/3 分。
    """
    minutes = int(minutes)
    if minutes <= 0:
        return 0
    # num = minutes * rate * 100 ; den = 60  (单位：分)
    return round_half_up_fen(minutes * rate_yuan_per_hour * FEN_PER_YUAN, 60)


def fen_to_yuan(fen: int) -> str:
    """分 -> '50.00' 形式的元文本（负数带 -）。"""
    sign = "-" if fen < 0 else ""
    fen = abs(int(fen))
    return f"{sign}{fen // 100}.{fen % 100:02d}"


def yuan_to_fen_text(fen: int) -> str:
    return f"¥{fen_to_yuan(fen)}"


def half_up_decimal_yuan(minutes: int) -> Decimal:
    """供文档/调试：分钟按 10 元/h 折算并半入到分的 Decimal。"""
    raw = Decimal(minutes) * Decimal(RATE_YUAN_PER_HOUR) / Decimal(60)
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
