"""音乐库契约（decisions/0075/0077/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import RequestModel, ResponseModel


class MusicFavoriteUpdate(RequestModel):
    ref: str = ""
    on: bool = False
    image: str = ""
    title: str = ""
    sub: str = ""
    dur: float = 0.0
    is_album: bool = False


class MusicTrackModel(ResponseModel):
    id: str = ""
    ref: str = ""
    no: int | None = None
    disc: int | None = None
    path: str = ""
    src: str = "emby"
    title: str = ""
    name: str = ""
    sub: str = ""
    album: str = ""
    dur: float = 0.0
    is_album: bool = False
    image: str = ""
    image_url: str = ""
    year: int | None = None
    count: int = 0
    artist: str = ""


class MusicAlbumModel(ResponseModel):
    id: str = ""
    ref: str = ""
    count: int | None = None
    title: str = ""
    sub: str = ""
    image: str = ""
    year: int | None = None
    tracks: list[MusicTrackModel] = Field(default_factory=list)


class MusicArtistModel(ResponseModel):
    """`/api/music/artists` 的艺人行；不复用曲目模型。"""

    ref: str = ""
    title: str = ""
    sub: str = ""
    image: str = ""


class MusicPlaylistModel(ResponseModel):
    """本地 m3u 歌单行：名字 + 磁盘路径 + 条目数。"""

    name: str = ""
    path: str = ""
    count: int = 0


class MusicItemsResponse(ResponseModel):
    ok: bool = True
    items: list[MusicTrackModel] = Field(default_factory=list)
    total: int = 0
    source: str = ""
    filter: str = ""
    default_used: bool = False
    error: str = ""
    retry: bool = False


class MusicAlbumResponse(ResponseModel):
    ok: bool = True
    album: MusicAlbumModel = Field(default_factory=MusicAlbumModel)
    error: str = ""
    retry: bool = False


class MusicPlaylistResponse(ResponseModel):
    ok: bool = True
    name: str = ""
    total: int = 0
    missing: int = 0
    tracks: list[MusicTrackModel] = Field(default_factory=list)
    error: str = ""
    retry: bool = False


class EmbyUserModel(ResponseModel):
    id: str = ""
    name: str = ""
    image: str = ""


class MusicContextResponse(ResponseModel):
    ok: bool = True
    bound: bool = False
    configured: bool = False
    default_used: bool = False
    emby: EmbyUserModel | None = None
    error: str = ""
    retry: bool = False


class MusicFavoriteResponse(ResponseModel):
    ok: bool = True
    on: bool = False
    count: int = 0


class MusicAlbumListResponse(MusicItemsResponse):
    """R4.3 具名模型：专辑列表。"""

    items: list[MusicAlbumModel] = Field(default_factory=list)


class MusicArtistListResponse(MusicItemsResponse):
    """R4.3 具名模型：歌手列表。"""

    items: list[MusicArtistModel] = Field(default_factory=list)


class MusicPlaylistListResponse(MusicItemsResponse):
    """R4.3 具名模型：歌单列表。"""

    items: list[MusicPlaylistModel] = Field(default_factory=list)


class MusicSearchResponse(MusicItemsResponse):
    """R4.3 具名模型：音乐搜索。"""


class MusicFavoritesResponse(MusicItemsResponse):
    """R4.3 具名模型：音乐收藏列表。"""
