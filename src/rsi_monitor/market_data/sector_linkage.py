from dataclasses import dataclass

from rsi_monitor.market_data.base import MarketDataError


_SOURCE_LABEL = "来源：同花顺 F10（概念表原顺序，最多 5 个）"


@dataclass(frozen=True)
class SectorOverview:
    symbol: str
    industry: str | None
    concepts: tuple[str, ...]
    tooltip: str


class SectorLinkageProvider:
    """展示同花顺 F10 行业及概念表前五项，不计算本地联动排名。"""

    def __init__(self, timeout_seconds: float = 3.0, *, source=None) -> None:
        if source is None:
            from rsi_monitor.market_data.sector_concepts import SectorConceptProvider
            source = SectorConceptProvider(timeout_seconds)
        self._source = source

    def fetch(self, symbol: str) -> SectorOverview:
        try:
            snapshot = self._source.fetch(symbol)
        except (MarketDataError, OSError, ValueError):
            return SectorOverview(symbol, None, (), f"{_SOURCE_LABEL}\n行业及概念暂不可用")
        industry = snapshot.industry.strip() or None
        concepts = tuple(dict.fromkeys(
            name.strip() for name in snapshot.concepts if name.strip()
        ))[:5]
        tooltip = "\n".join((
            _SOURCE_LABEL,
            f"所属行业：{industry or '暂无'}",
            f"同花顺概念：{'、'.join(concepts) or '暂无'}",
        ))
        return SectorOverview(symbol, industry, concepts, tooltip)
