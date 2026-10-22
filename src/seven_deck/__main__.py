"""入口：`python -m seven_deck` 起服务。

也顺带把命令行小工具挂上：`python -m seven_deck bind calibre --user tinyseven`
"""

import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "bind":
        from .cli import main as cli_main

        raise SystemExit(cli_main(sys.argv[2:]))

    from .main import run

    run()
