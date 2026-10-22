"""入口：`python -m seven_deck` 起服务。

也顺带把命令行小工具挂上：`python -m seven_deck bind calibre --user tinyseven`
"""

import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "bind":
        from .cli import main as cli_main

        # 整段传过去（argparse 要看到 "bind" 这个子命令）
        raise SystemExit(cli_main(sys.argv[1:]))

    from .main import run

    run()
