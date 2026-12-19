from datetime import datetime
import json
from pathlib import Path

import pandas as pd
import pytest

from src.models import DailyReport, HeatmapDataset, HeatmapTile
from src.renderer import build_static_site, save_report_json
from src.us_dashboard import analyze, close_cutoff, history


def sample():
    days = pd.bdate_range(end="2026-01-05", periods=252).strftime("%Y-%m-%d")
    bars = {"SPY": {d: [100, 10] for d in days},
            "QQQ": {d: [100 + i, 25 if i == 251 else 10] for i, d in enumerate(days)},
            "BRK-B": {days[-2]: [30, 0], days[-1]: [29, 1]}}
    a = HeatmapTile("QQQ", "test", "科技", 5, 352, 1)
    b = HeatmapTile("BRK.B", "test", "金融", 1)
    c = HeatmapTile("MISS", "test", "其他", 1)
    maps = [HeatmapDataset("SPY", "SPY", tiles=[a, b, c]), HeatmapDataset("QQQ", "QQQ", tiles=[a])]
    return maps, analyze(bars, maps)


def test_close_sample():
    _, us = sample()
    b = us["breadth"][0]
    assert (b["up"], b["down"], b["valid"], b["total"]) == (1, 1, 2, 3)
    assert b["metrics"]["MA200"] == b["metrics"]["high"] == [1, 1]
    assert us["breadth"][1]["valid"] == 1
    assert len(us["movers"]) == 1
    assert us["movers"][0]["rvol"] == 2.5
    assert us["movers"][0]["breakout"]
    assert us["stocks"]["QQQ"]["changes"]["YTD"] == pytest.approx(100*3/348, abs=.0001)
    assert us["styles"][0]["quarter"] == pytest.approx(100*63/288, abs=.0001)
    assert us["sectors"][0]["edge"] is None
    assert analyze({}, []) == {}


def test_session_and_cache(monkeypatch, tmp_path):
    import yfinance as yf
    assert close_cutoff(datetime.fromisoformat("2026-01-05T21:14+00:00")) == "2026-01-02"
    assert close_cutoff(datetime.fromisoformat("2026-07-07T20:15+00:00")) == "2026-07-07"
    frame = pd.DataFrame({("SPY", "Close"): [100, 101], ("SPY", "Volume"): [1000, 10]},
                         index=pd.to_datetime(["2026-01-02", "2026-01-05"]))
    calls = []
    def download(*args, **kwargs):
        calls.append(args)
        return frame
    monkeypatch.setattr(yf, "download", download)
    for _ in range(2):
        bars = history({"SPY"}, "2026-01-02", tmp_path / "cache.json")
        assert bars == {"SPY": {"2026-01-02": [100, 1000]}}
    assert len(calls) == 1


def test_new_and_legacy_pages(tmp_path):
    maps, us = sample()
    report = DailyReport("2026-01-06", "2026-01-06 09:00", "US", "UTC", "cn",
                         heatmaps=maps, us_dashboard=us)
    data = tmp_path / "data"
    save_report_json(report, data)
    legacy = report.to_dict()
    legacy.pop("us_dashboard")
    legacy["report_date"] = "2026-01-04"
    (data / "2026-01-04.json").write_text(json.dumps(legacy))
    site = build_static_site(report, data, Path(__file__).parents[1] / "templates", tmp_path / "site")
    for path in (site["index"], site["latest_dated"]):
        html = path.read_text()
        assert "美股收盘 · 2026-01-05" in html and "2.50×" in html
        assert 'data-map-setting="period"' in html
        assert html.count('<option value="1D" selected>') == 2
        assert "页面不会自动刷新" in html
        assert "setInterval(" not in html and "fetch(" not in html
    assert 'id="us-close"' not in (tmp_path / "site/reports/2026-01-04.html").read_text()


def test_only_missing_symbols_retried(tmp_path, monkeypatch):
    import yfinance as yf
    cache = tmp_path / "cache.json"
    day = "2026-01-05"
    cache.write_text(json.dumps({"cutoff": day, "bars": {"SPY": {day: [100, 10]}}}))
    def download(batch, **kwargs):
        assert batch == ["QQQ"]
        return pd.DataFrame({("QQQ", "Close"): [200], ("QQQ", "Volume"): [5]},
                            index=pd.to_datetime([day]))
    monkeypatch.setattr(yf, "download", download)
    assert history({"SPY", "QQQ"}, day, cache) == {
        "SPY": {day: [100, 10]}, "QQQ": {day: [200, 5]}}
