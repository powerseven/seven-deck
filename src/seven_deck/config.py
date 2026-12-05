"""兼容入口：配置的唯一实现已迁到 `core/config.py`（decisions/0087）。

保留 `ROOT` / `Settings` / `load_env` / `settings` 四个导入路径，现有代码与
测试的 monkeypatch 都命中同一个对象。
"""

from .core.config import ROOT, Settings, load_env, settings

__all__ = ["ROOT", "Settings", "load_env", "settings"]
