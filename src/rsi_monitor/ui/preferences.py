from dataclasses import asdict, dataclass
import json
import logging
from pathlib import Path


OVERLAY_FIELDS = frozenset({
    "title", "sort", "speed", "tzero", "name", "code", "trend", "rsi", "price", "change",
    "market", "advancers", "decliners", "flat", "average", "limit_up", "limit_down",
    "turnover", "difference",
})
DEFAULT_OVERLAY_HIDDEN_FIELDS = frozenset({"code"})


@dataclass(frozen=True)
class UiPreferences:
    chart_auto_hide: bool
    chart_indicator: str
    show_call_auction: bool = True
    quote_panel_collapsed: bool = False
    overlay_sort_mode: str = "rsi"
    overlay_hidden_fields: frozenset[str] = DEFAULT_OVERLAY_HIDDEN_FIELDS
    rsi_alerts_enabled: bool = True


class UiPreferencesStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._logger = logging.getLogger(__name__)

    def load(self, defaults: UiPreferences) -> UiPreferences:
        if not self._path.exists():
            return defaults
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("界面设置必须是对象")
            indicator = str(payload.get("chart_indicator", defaults.chart_indicator)).lower()
            if indicator not in {"rsi", "macd", "kdj"}:
                indicator = defaults.chart_indicator
            overlay_sort_mode = str(
                payload.get("overlay_sort_mode", defaults.overlay_sort_mode)
            ).lower()
            if overlay_sort_mode not in {"rsi", "change_percent"}:
                overlay_sort_mode = defaults.overlay_sort_mode
            hidden_fields = payload.get("overlay_hidden_fields")
            overlay_hidden_fields = defaults.overlay_hidden_fields
            if isinstance(hidden_fields, list) and all(
                isinstance(field, str) for field in hidden_fields
            ):
                recognized_fields = OVERLAY_FIELDS.intersection(hidden_fields)
                if not hidden_fields or recognized_fields:
                    overlay_hidden_fields = recognized_fields
            rsi_alerts_enabled = payload.get("rsi_alerts_enabled")
            if not isinstance(rsi_alerts_enabled, bool):
                rsi_alerts_enabled = defaults.rsi_alerts_enabled
            return UiPreferences(
                chart_auto_hide=bool(
                    payload.get("chart_auto_hide", defaults.chart_auto_hide)
                ),
                chart_indicator=indicator,
                show_call_auction=bool(
                    payload.get("show_call_auction", defaults.show_call_auction)
                ),
                quote_panel_collapsed=bool(
                    payload.get(
                        "quote_panel_collapsed", defaults.quote_panel_collapsed
                    )
                ),
                overlay_sort_mode=overlay_sort_mode,
                overlay_hidden_fields=overlay_hidden_fields,
                rsi_alerts_enabled=rsi_alerts_enabled,
            )
        except (OSError, ValueError, TypeError) as error:
            self._logger.warning("无法读取界面设置 %s：%s", self._path, error)
            return defaults

    def save(self, preferences: UiPreferences) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self._path.with_suffix(".tmp")
            payload = asdict(preferences)
            payload["overlay_hidden_fields"] = sorted(preferences.overlay_hidden_fields)
            temporary_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary_path.replace(self._path)
        except OSError as error:
            self._logger.warning("无法保存界面设置 %s：%s", self._path, error)
