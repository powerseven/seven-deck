"""NBA 今日赛程（decisions/0028）：m3u 解析 + 规则层文案。

样本取自 nba-live 的真实输出（表头 + 逐行 EXTINF），不联网。
"""

from __future__ import annotations

from seven_deck.adapters.nba import parse_channels, summarize

SAMPLE = """#EXTM3U url-tvg="http://192.168.31.231:8800/nba.xmltv"
#EXTINF:-1 tvg-id="nba-22739" tvg-name="NBA 雄鹿 vs 公牛 [04:00 开赛]" tvg-chno="501",NBA 雄鹿 vs 公牛 [04:00 开赛]
http://192.168.31.231:8800/nba/22739.m3u8
#EXTINF:-1 tvg-id="nba-22748" tvg-name="NBA 凯尔特人 vs 尼克斯 [直播中]" tvg-chno="502",NBA 凯尔特人 vs 尼克斯 [直播中]
http://192.168.31.231:8800/nba/22748.m3u8
#EXTINF:-1 tvg-id="nba-22749" tvg-name="NBA 黄蜂 vs 老鹰 [07:00 开赛]" tvg-chno="503",NBA 黄蜂 vs 老鹰 [07:00 开赛]
http://192.168.31.231:8800/nba/22749.m3u8
"""


def test_parse_channels():
    rows = parse_channels(SAMPLE)
    assert len(rows) == 3
    assert rows[0] == {"name": "雄鹿 vs 公牛", "tag": "04:00 开赛", "live": False}
    assert rows[1]["live"] is True
    assert rows[2]["tag"] == "07:00 开赛"


def test_live_wins_over_upcoming():
    sig = summarize(parse_channels(SAMPLE))
    assert len(sig) == 1
    assert sig[0].severity == "info"
    assert "正在直播" in sig[0].text
    assert "凯尔特人 vs 尼克斯" in sig[0].text
    assert "2 场待开赛" in sig[0].text


def test_upcoming_reports_earliest():
    text = SAMPLE.replace(' tvg-name="NBA 凯尔特人 vs 尼克斯 [直播中]"', ' tvg-name="NBA 凯尔特人 vs 尼克斯 [10:30 开赛]"')
    sig = summarize(parse_channels(text))
    assert len(sig) == 1
    assert "04:00开赛" in sig[0].text
    assert "共 3 场" in sig[0].text


def test_empty_schedule_says_nothing():
    assert summarize(parse_channels("#EXTM3U\n")) == []


def test_nba_adapter_registered():
    from seven_deck.adapters.nba import NbaAdapter
    from seven_deck.snapshot import ADAPTERS

    assert NbaAdapter in ADAPTERS
