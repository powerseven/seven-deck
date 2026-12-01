from seven_deck.adapters.emby import normalize
from seven_deck.adapters.qbittorrent import summarize

BASE = "https://emby.example:7777"
SID = "server-1"

EPISODE = {
    "Name": "第8集",
    "Id": "1811422",
    "ServerId": SID,
    "Type": "Episode",
    "SeriesName": "喜剧之王单口季",
    "ParentIndexNumber": 2,
    "IndexNumber": 8,
    "RunTimeTicks": 73618400000,
    "ImageTags": {"Primary": "abc"},
    "UserData": {"PlayedPercentage": 30.808928202731927, "PlaybackPositionTicks": 22681040000},
}

AUDIO = {
    "Name": "睡吧",
    "Id": "111730",
    "ServerId": SID,
    "Type": "Audio",
    "Album": "独家记忆",
    "Artists": ["陈小春"],
    "RunTimeTicks": 2290000000,
    "UserData": {"PlaybackPositionTicks": 0},
}

MOVIE = {
    "Name": "夜王",
    "Id": "2007359",
    "ServerId": SID,
    "Type": "Movie",
    "RunTimeTicks": 79663360000,
    "UserData": {"PlayedPercentage": 34.767, "PlaybackPositionTicks": 27703460000},
}


def test_episode_progress_and_deeplink():
    item = normalize(EPISODE, BASE)
    assert item.kind == "video"
    assert item.progress == 0.3081
    assert item.position_sec == 2268.1
    assert item.subtitle == "喜剧之王单口季 S02E08"
    # 0074 最终形态：落详情页、不自动开播；serverId 用独立参数而不是下划线串
    assert item.deep_link.endswith(f"#!/item?id=1811422&serverId={SID}")
    assert "tag=abc" in item.image_url


def test_audio_has_no_progress_not_zero():
    """音频服务端不给进度：必须是 None，不能是 0（decisions/0003 硬规则 1）。"""
    item = normalize(AUDIO, BASE)
    assert item.kind == "audio"
    assert item.progress is None
    assert item.position_sec is None
    assert item.duration_sec is None


def test_movie_has_no_series_keys():
    item = normalize(MOVIE, BASE)
    assert item.progress == 0.3477
    assert item.subtitle == "电影"


def test_qb_all_complete_reports_no_download():
    torrents = [{"name": "a", "progress": 1, "dlspeed": 0}, {"name": "b", "progress": 1, "dlspeed": 0}]
    signals = summarize(torrents, {}, 900 * 1024**3)
    assert any("全部完成" in s.text for s in signals)
    assert not any("99" in s.text for s in signals)


def test_qb_stalled_detected():
    torrents = [{"name": "某剧 S01E04", "progress": 0.992, "dlspeed": 0}]
    signals = summarize(torrents, {}, None)
    warn = [s for s in signals if s.severity == "warn"]
    assert warn and "无速度" in warn[0].text
